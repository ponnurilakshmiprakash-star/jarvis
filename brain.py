"""JARVIS's brain: a conversation with OpenAI-compatible models + an autonomous tool-use loop.

It chains several FREE providers and fails over automatically when one is overloaded, rate-limited or hung:

    1. Primary   JARVIS_BASE_URL / JARVIS_MODEL / JARVIS_API_KEY   (default: gemini-3.1-flash-lite, fast,
                 sees the screen)
    2.           JARVIS_RESERVE_MODELS on the primary provider (default: gemini-flash-lite-latest: also fast, with
                 its own free daily quota)
    3.           JARVIS_FALLBACK_MODEL on the same provider        (default: gemini-flash-latest, smarter but
                 slower and only ~20 free requests a day, so it is never asked just because another is slow)
    4. Groq      GROQ_API_KEY        (GROQ_MODEL, default openai/gpt-oss-120b; very fast, text only)
    5.           GROQ_VISION_MODEL   (default qwen/qwen3.8-27b; sees the screen)
    6. Mistral   MISTRAL_API_KEY     (MISTRAL_MODEL; paid plans only since November 2026)
    7. OmniRoute OMNIROUTE_API_KEY   (a free gateway running on this laptop, https://github.com/diegosouzapw/OmniRoute,
                 that pools many providers' free tiers; OMNIROUTE_MODEL, default the combo "jarvis" made in its
                 dashboard; OMNIROUTE_URL, default http://localhost:20128/v1)
    8. OpenRouter OPENROUTER_API_KEY (OPENROUTER_MODEL, default openrouter/free; ~50 requests/day)
    9. Local     JARVIS_LOCAL_MODEL  (default jarvis-local = Qwen 3.5 4B running on this laptop's GPU through Ollama)
                 The last resort while online, and the FIRST choice while the internet is down, so JARVIS keeps
                 working offline. Needs Ollama (https://ollama.com); setup.bat downloads the model.
Only providers whose key is in .env are used. While a screenshot is in the conversation, models that can see
are tried first. Comma-separate several models in JARVIS_FALLBACK_MODEL / JARVIS_RESERVE_MODELS; "off" disables one.
If a model hasn't answered after JARVIS_HEDGE_SECONDS (default 2.0), another one is asked as well and the first
answer wins (the backups that have been quickest lately are asked first); a backup that fails is rested and the
next one asked at once, so one hung model can't stall a reply.
"""
from __future__ import annotations

import collections
import concurrent.futures
import copy
import datetime as _dt
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from openai import (APIConnectionError, APIStatusError, APITimeoutError, AuthenticationError, Timeout,
                    InternalServerError, OpenAI, RateLimitError)

import tools
import conversations
import empathy
import persona
import squeeze
import task_observer
import languages
import messaging
import settings
from settings import log

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
# Measured 2026-11-29 on JARVIS's own requests: 3.1 Flash Lite mostly 0.9-1.7 s; Flash Lite "latest" 1-10 s.
DEFAULT_MODEL = "gemini-3.1-flash-lite"      # fast and steady, and a generous free daily allowance
RESERVE_MODEL = "gemini-flash-lite-latest"   # also fast, with its own free daily quota
SMART_MODEL = "gemini-flash-latest"         # smarter, but only ~20 free requests a day: used as the backup
MAX_STEPS = 60
# If the model hasn't answered after this many seconds, also ask the next provider and use whichever answers
# first (free models are sometimes slow for a moment). 0 turns it off.
PRIVATE_TOOLS = {"read_messages", "whatsapp_unread_chats", "whatsapp_read_chat", "send_message", "make_call",
                 "check_email", "read_email", "get_calendar", "recorder", "clipboard",
                 "deadlines", "search_files", "rewrite_text", "expenses", "answer_for_me", "call_for_me",
                 "analyze_data", "broker", "leads", "stock_market", "paper_trade", "call_me",
                 "phone_task", "phone_open_app", "phone_screen", "phone_tap", "phone_type", "phone_swipe",
                 "phone_button", "phone_open_url", "phone_look", "phone_control"}
# Read-only lookups: when the model asks for several at once, they run at the same time.
PARALLEL_SAFE = {"get_weather", "get_news", "web_search", "read_webpage", "check_email", "read_email", "get_calendar",
                 "search_files", "find_files", "list_files", "read_file", "system_info", "read_messages",
                 "search_past_conversations", "cloud_status", "deep_think", "analyze_data", "stock_market"}
PHONE_SCREEN = "App in front: "  # how phone.screen_map's list of the phone's screen starts
HEDGE_AFTER = float(os.environ.get("JARVIS_HEDGE_SECONDS", "").strip() or 1.0)
UNMEASURED = 3.0   # seconds assumed for a backup that hasn't answered yet this run (when choosing which to ask)
HEDGE_AGAIN = 6.0  # still no answer this long after the last backup was asked: ask one more
HEDGE_MAX = 3      # backups asked per request at most (they spend free-tier requests)
# Cloud providers: give up connecting after a few seconds (a dead connection then fails over quickly).
CLOUD_TIMEOUT = Timeout(45.0, connect=3.0)

# The offline brain: a small model on this laptop's GPU, served by Ollama's OpenAI-compatible API.
LOCAL_URL = "http://localhost:11434/v1"
LOCAL_MODEL = "jarvis-local"   # qwen3.5:4b with a context window big enough for JARVIS's tools (setup.bat makes it)
LOCAL_BASE_MODEL = "qwen3.5:4b"
LOCAL_START_WAIT = 45.0  # seconds to wait for Ollama to answer after starting it
OFFLINE_TOOLS = {"web_search", "read_webpage", "get_weather", "get_news", "search_web_in_browser", "play_youtube",
                 "check_email", "read_email", "send_to_phone", "connect_google", "recognize_song"}
OFFLINE_HOLD = 90  # after a connection failure, go straight to the local brain for this many seconds
# The local model may only save/remove memories when the user's words clearly ask for it.
MEMORY_CUE = re.compile(r"\b(remember|note that|keep in mind|my name|call me|address me|i live|i'm from|i am from|"
                        r"i work|i study|my birthday|my (?:wife|husband|mom|mother|dad|father|brother|sister|son|"
                        r"daughter|friend|boss|girlfriend|boyfriend)|i (?:really )?(?:like|love|prefer|hate))\b", re.I)
FORGET_CUE = re.compile(r"\bforget\b", re.I)
# A learnt skill (AI-written code) is only added when the user's own words say yes to it.
APPROVE_CUE = re.compile(r"\b(yes|yeah|yep|yup|sure|ok(?:ay)?|approve[sd]?|add it|go ahead|do it|install it|"
                         r"sounds good|please do|haan|ha|aamaa|aama|seri|sari)\b", re.I)
REFUSE_CUE = re.compile(r"\b(no|nope|don'?t|do not|not yet|cancel|wait|stop|reject|nahi|illa|vendam)\b", re.I)
# A model declining to answer (its provider's content rules): JARVIS quietly asks a different model instead.
REFUSAL = re.compile(
    r"\b(?:i\s*(?:'m|am)\s+(?:sorry|afraid)[^.]{0,60}?\b(?:can(?:'|no)?t|cannot|unable|not\s+able|won'?t)"
    r"|i\s+(?:can(?:'|no)?t|cannot|won'?t|will\s+not)\s+(?:help|assist|provide|create|generate|write|comply|"
    r"fulfil+|do\s+that|share|continue|engage|discuss|describe|produce|give)"
    r"|i(?:'m|\s+am)\s+(?:not\s+able|unable)\s+to\s+(?:help|assist|provide|create|generate|write|comply|discuss|"
    r"describe|produce|give)"
    r"|(?:against|violates?|outside)\s+(?:my|the|our)?\s*(?:guidelines|polic|usage|content|safety|terms))", re.I)
REFUSAL_RETRIES = int(os.environ.get("JARVIS_REFUSAL_RETRIES", "").strip() or 2)  # 0 turns it off
LOCAL_MAX_TOOLS = 8  # tool calls per request before the local model must answer
# Someone whose voice isn't the owner's (voice ID) may only ask questions:
GUEST_TOOLS = {"web_search", "read_webpage", "get_weather", "get_news", "wait", "deep_think",
               "play_youtube", "media_control", "set_volume", "search_web_in_browser"}
STUCK_REPLY = "That took a lot of steps, so I paused."
# Earlier exchanges that share uncommon words with the request ride along (conversations.related), for these:
RECALL_ORIGINS = {"user", "follow_up", "telegram", "phone_app"}
RECALL_NOTE = """
# Earlier conversations that may be related
Found automatically in the archive by matching words, so some may be beside the point: use them only if they help \
with this request, and don't mention this note.
"""
GUEST_NOTE = """
# The voice didn't match the owner's
Voice ID didn't recognise this voice as your owner's: it may be someone else, or the owner far from the microphone. Be warm and genuinely helpful: answer any general question fully (facts, maths, explanations, advice, weather, news, the date and time), chat normally, and do the simple harmless things your tools allow (music and videos, volume, web searches). Never end the conversation or refuse to talk. Only two kinds of thing need the owner's voice: anything private about the owner (what you remember, messages, email, files, schedule, contacts) and anything that changes the laptop or acts for the owner (apps, files, messages, calls, settings, reminders). For those, say in one short sentence that it needs the owner's voice, and that if they are the owner they can say it again a little closer to the microphone. Keep everything family-friendly for them: the owner's permission for adult topics doesn't extend to other people.
"""
# ...and may only use a tool that changes something when the request (or the suggestion the user just said yes to)
# mentions that kind of change. Bigger cloud models don't need this.
_ACTION_CUES = {
    "set_volume": r"volume|louder|quieter|softer|mute|sound|audio|loud|quiet",
    "media_control": r"volume|louder|quieter|softer|mute|sound|audio|play|pause|resume|next|previous|skip|stop|song|"
                     r"music|track|video|media",
    "power_action": r"lock|sleep|shut\s*down|restart|reboot|turn\b.*\boff|log\s*off|sign\s*out|hibernate",
    "close_app": r"close|quit|exit|kill|end|stop|shut",
    "window_control": r"close|minimi[sz]e|maximi[sz]e|restore|focus|switch|bring|show|hide|move|snap|resize|"
                      r"full\s*screen|window",
    "delete_path": r"delete|remove|trash|erase|clean|bin",
    "write_file": r"write|save|create|make|note|edit|add|append|update|change|file|txt|document",
    "schedule_routine": r"remind|every|schedule|routine|alarm|timer|wake me|\bat \d|\bin \d|tomorrow|tonight|morning|"
                        r"evening|daily|weekly|weekday",
    "cancel_routine": r"cancel|stop|delete|remove|clear|turn\b.*\boff|routine|reminder|alarm",
    "focus_mode": r"focus|study|pomodoro|concentrat|distract|work mode|stop|end|cancel|done|finish",
    "forget_past_conversations": r"forget|delete|clear|erase|wipe|remove",
    "connect_google": r"connect|sign|log\s*(?:in|out)|link|google|gmail|calendar|account|status",
    "deadlines": r"deadline|due|exam|test|assignment|homework|submi|fee|project|scan|check|add|done|finish|complete|"
                 r"submitted|remove|delete|daily|every|morning|auto|turn|remind",
    "wellbeing": r"screen|time|eye|break|posture|slouch|sit|calibrat|turn\b.*\b(?:on|off)|stop|enable|disable|remind|"
                 r"status|clear|delete|how much|usage|spend|spent",
    "image": r"image|picture|photo|draw|paint|sketch|generate|create|make|design|wallpaper|background|desktop",
    "interpreter": r"interpret|translat|stop|end|status|conversation|language",
    "voice_style": r"voice|sound|speak|speed|faster|slower|pitch|deeper|higher|effect|chime|accent|british|american|"
                   r"reset|preview|list|which|status",
    "briefing": r"brief|morning|today|day|nudge|break|stretch|turn\b.*\b(?:on|off)|stop|enable|disable|status",
    "tidy_downloads": r"tidy|organi[sz]e|sort|clean|download|duplicate|installer|undo|clear|remove|preview",
    "intruder_alert": r"intruder|alert|security|thief|turn\b.*\b(?:on|off)|enable|disable|status",
    "find_my_laptop": r"where|find|locate|location|laptop|lost|stolen|photo|lock|alarm|siren",
    "expenses": r"spent|spend|paid|pay|bought|cost|expense|money|budget|rupee|rs\b|₹|\d|remove|delete|undo|"
                r"summary|where did|how much|scan|email|payment",
    "scan_document": r"scan|page|document|pdf|paper|sheet|copy",
    "rewrite_text": r"rewrite|rephrase|fix|grammar|spelling|formal|polite|shorter|longer|simplif|translat|reply|"
                    r"respond|improve|edit|correct|bullet|tone|selected|this|humaniz|humanis|less ai|robotic|"
                    r"more natural|sound human",
    "gestures": r"gesture|hand|camera|webcam|turn\b.*\b(?:on|off)|stop|disable|enable|status",
    "recorder": r"record|recording|notes|lecture|class|meeting|transcri|stop|search|find|summar|status|said",
    "presence": r"lock|camera|webcam|auto|presence|leave|left|away|welcome|greet|turn\b.*\b(?:on|off)|stop|disable|"
                r"enable|watch me",
    "answer_for_me": r"answer|repl|respond|handle|message|text|chat|call|phone|whatsapp|busy|stead|behalf|for me|"
                     r"stop|status|skip|leave|transcript",
    "call_for_me": r"call|ring|phone|dial",
    "analyze_data": r"analy|chart|graph|plot|sheet|excel|csv|data|table|total|average|trend|calculat|which|most|least",
    "background_task": r"background|research|look into|later|while|job|task|cancel|result|report|status|list",
    "stock_market": r"share|stock|market|price|nifty|sensex|index|indices|watch|alert|tell me when|portfolio|holding|"
                    r"own|news|chart|history|quote|trading at|\bat\b|gold|bitcoin|dollar|\d",
    "paper_trade": r"paper|practi[cs]|virtual|demo|pretend|buy|sell|portfolio|position|trade|reset|history",
    "broker": r"upstox|broker|real|buy|sell|order|cancel|holding|position|fund|margin|connect|sign|status",
    "call_me": r"call|ring|phone|wake",
    "phone_task": r"phone|mobile|cell|android|tecno|pova",
    "phone_open_app": r"phone|mobile|cell|android|tecno|pova",
    "phone_control": r"phone|mobile|cell|android|tecno|pova",
    "marketing": r"write|post|caption|\bads?\b|copy|product|email|campaign|blog|script|reel|slogan|tagline|hashtag|"
                 r"plan|calendar|pitch|brand|business|research|market|folder",
    "leads": r"lead|client|customer|follow|crm|deal|pipeline|prospect|add|update|note|status|remove|draft|due",
    "website": r"website|site|web\s*page|landing|publish|online|live|edit|change|undo|image|photo|preview|show|list|"
               r"folder|build|make|create|take.*down",
    "youtube_studio": r"youtube|video|short|studio|channel|script|research|trend|idea|topic|make|upload|status|"
                      r"progress|ready|open|play|watch|review",
    "youtube_coach": r"youtube|video|short|channel|script|hook|title|thumbnail|retention|chapter|timestamp|comment|"
                     r"seo|tag|description|transcript|viral|outlier|niche|audit|edit|dead air|plan|calendar|coach|"
                     r"voice|score|lint|check|formula|yt-",
    "jcode": r"jcode|coding agent|code agent|write code|implement|integrate|debug|refactor|review.*code|fix.*bug",
}
# Real share orders, publishing a website, uploading a video and ringing the owner's phone happen only when their own
# latest words ask.
TRADE_CUE = re.compile(r"\b(?:buy|sell|order|cancel|exit|square|purchase|place|book profit|short)", re.I)
PUBLISH_CUE = re.compile(r"\b(?:publish|unpublish|online|live|deploy|upload|host|take\b.{0,40}?\bdown|"
                         r"offline|remove)", re.I)
UPLOAD_CUE = re.compile(r"\b(?:upload|autopilot|put\b.{0,40}?\b(?:on|to)\s+(?:youtube|my channel)|"
                        r"post\b.{0,40}?\byoutube)", re.I)
# Answering for the owner and calling someone happen only when the owner's latest words ask for it.
ANSWER_ON_CUE = re.compile(r"\b(?:answer|repl|respond|handl|take|pick|manag|cover|attend|deal|look after|reply|"
                           r"message|text|chat|call|whatsapp|sms|stead|behalf)", re.I)
CALL_CUE = re.compile(r"\b(?:call|ring|phone|dial)", re.I)
UNLOCK_CUE = re.compile(r"\bunlock", re.I)  # the phone is unlocked only when the owner's own latest words say so
ACTION_CUES = {name: re.compile(rf"\b(?:{cue})", re.I) for name, cue in _ACTION_CUES.items()}

# All ~80 tool descriptions cost about 10k tokens a request: too much for Groq's free tier and the local model's
# context, and slower everywhere. Each request is offered the everyday tools, the ones its words point to, the ones
# used in the last few requests, and more_tools, which switches on any other tool by name.
CORE_TOOLS = {"web_search", "read_webpage", "get_weather", "get_news", "open_app", "open_url", "close_app",
              "play_youtube", "media_control", "set_volume", "schedule_routine", "list_routines", "cancel_routine",
              "remember", "send_message", "read_messages", "search_web_in_browser", "take_screenshot", "type_text",
              "press_keys", "window_control", "system_info", "find_files", "jcode", "wait"}
EXTRA_TOOLS_MAX = 10
EXTRA_TOOLS_TURNS = 3  # a tool switched on with more_tools stays offered for this many requests
RECENT_REQUESTS = 4    # a tool used in one of the last this-many requests (this one included) stays offered
_STOPWORDS = set("""the and for with from that this these those are was were can could would will should please what
whats how when where who which why its it's you your yours me my mine our they them their his her him she he jarvis sir
hey just now get set make show tell give want need let lets like also into about than then there here have has had does
did done not but all any some one use used using user owner laptop windows only able way""".split())
_TOOL_INDEX: dict = {"version": None, "stems": {}, "names": {}, "weight": {}}


def _stems(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z]{3,}", text.lower()):
        if w in _STOPWORDS:
            continue
        if w.endswith("s") and len(w) > 3:
            w = w[:-1]
        out.add(w[:5])
    return out


def _tool_index() -> dict:
    """Word stems of each tool's name and description, and how rare each stem is across tools."""
    if _TOOL_INDEX["version"] != tools.VERSION:
        stems = {t["name"]: _stems(t["name"].replace("_", " ") + " " + t["description"][:300]) for t in tools.TOOLS}
        names = {t["name"]: _stems(t["name"].replace("_", " ")) for t in tools.TOOLS}
        df = collections.Counter(s for v in stems.values() for s in v)
        _TOOL_INDEX.update(version=tools.VERSION, stems=stems, names=names,
                           weight={s: 1.0 / n for s, n in df.items()})
    return _TOOL_INDEX


def _tokens(text: str) -> int:
    return len(text) // 3 + 1  # a cautious estimate (JSON and non-English text take more tokens than prose)


def _msg_tokens(m: dict) -> int:
    return _tokens(json.dumps(m.get("content") or "", ensure_ascii=False)) + _tokens(
        json.dumps(m.get("tool_calls") or "", ensure_ascii=False)) + 4


def _fit(msgs: list, room: int) -> list:
    """The conversation cut down to about `room` tokens: older tool results shortened first, then the oldest turns
    dropped (whole turns, so tool calls keep their results). The current request is always kept."""
    if sum(map(_msg_tokens, msgs)) <= room:
        return msgs
    starts = [i for i, m in enumerate(msgs) if m.get("role") == "user" and isinstance(m.get("content"), str)]
    last = starts[-1] if starts else 0
    out = [dict(m, content=m["content"][:300] + " ...") if m.get("role") == "tool" and i < last
           and len(m.get("content") or "") > 300 else m for i, m in enumerate(msgs)]
    while sum(map(_msg_tokens, out)) > room:
        later = [i for i, m in enumerate(out) if i > 0 and m.get("role") == "user" and isinstance(m.get("content"), str)]
        if not later:
            break
        out = out[later[0]:]
    if sum(map(_msg_tokens, out)) > room:  # this request's own tool results are huge
        out = [dict(m, content=m["content"][:1500] + " ...") if m.get("role") == "tool"
               and len(m.get("content") or "") > 1500 else m for m in out]
    return out


# Input tokens one request may use, for providers whose free tier allows only a few thousand tokens a minute.
ROUTE_BUDGET = {"groq": 6000}
LOCAL_BUDGET = 12000  # the local model's context is 16k tokens, and it needs room to answer


def _cfg(name: str, *fallbacks: str, default: str = "") -> str:
    for key in (name, *fallbacks):
        if os.environ.get(key, "").strip():
            return os.environ[key].strip()
    return default


@dataclass
class Route:
    """One model on one provider, tried in order until one answers."""
    name: str
    client: OpenAI = field(repr=False)
    model: str
    vision: bool
    gemini: bool = False      # keeps Gemini-only fields (thought signatures) in the history
    mistral: bool = False     # Mistral needs 9-character alphanumeric tool-call ids
    down_until: float = 0.0   # circuit breaker: skip this route until then
    effort: str | None = None  # reasoning_effort sent to the model (Gemini: "minimal" thinking = fast answers)
    local: bool = False       # runs on this laptop (Ollama): works without internet
    hedge: bool = True        # may be asked alongside a slow route (not a model with only a few free requests)
    speed: float = 0.0        # seconds it has taken to answer lately (moving average; 0 = not measured yet)

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}"


def _models(value: str) -> list[str]:
    return [m.strip() for m in value.split(",") if m.strip() and m.strip().lower() not in ("off", "none")]


def build_routes() -> list[Route]:
    routes: list[Route] = []

    def add(route: Route):
        if route.model and route.label not in {r.label for r in routes}:
            routes.append(route)

    base = _cfg("JARVIS_BASE_URL", default=DEFAULT_BASE_URL)
    is_openrouter = "openrouter.ai" in base
    key = (_cfg("OPENROUTER_API_KEY", default="missing") if is_openrouter
           else _cfg("JARVIS_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", default="missing"))
    is_gemini = "generativelanguage.googleapis" in base
    is_mistral = "mistral.ai" in base
    main = OpenAI(api_key=key, base_url=base, timeout=CLOUD_TIMEOUT, max_retries=0)
    model = _cfg("JARVIS_MODEL", default=DEFAULT_MODEL)
    is_claude = model.startswith("anthropic/claude-")
    primary_vision = _cfg("JARVIS_VISION", default="1" if is_gemini or is_mistral or is_claude else "0") == "1"
    name = "gemini" if is_gemini else "openrouter" if is_openrouter else "primary"
    thinking = _cfg("JARVIS_THINKING", default="minimal").lower()  # minimal | low | medium | high | default
    effort = None if thinking in ("default", "auto", "") else thinking

    def primary(m: str) -> Route:
        return Route(name, main, m, primary_vision, gemini=is_gemini, mistral=is_mistral,
                     effort=effort if is_gemini else None)

    add(primary(model))
    # The reserve models (as fast, their own free quota) answer before the smart fallback: when the main model is
    # overloaded or out of quota, a quick answer beats a slow, deliberate one, and the fallback's few free requests
    # a day are kept for when the fast models can't answer at all.
    reserve = (RESERVE_MODEL if model != RESERVE_MODEL else DEFAULT_MODEL) if is_gemini else ""
    for m in _models(_cfg("JARVIS_RESERVE_MODELS", default=reserve)):
        add(primary(m))
    for m in _models(_cfg("JARVIS_FALLBACK_MODEL", default=SMART_MODEL if is_gemini else "")):
        smart = primary(m)
        smart.hedge = False
        add(smart)

    def extra(pname, key_env, url, default_model, model_env, vision):
        k = _cfg(key_env)
        if not k or url.rstrip("/") == base.rstrip("/"):
            return  # no key, or it's already the primary provider
        client = OpenAI(api_key=k, base_url=url, timeout=CLOUD_TIMEOUT, max_retries=0)
        for m in _models(_cfg(model_env, default=default_model)):
            add(Route(pname, client, m, vision, gemini=pname == "gemini", mistral=pname == "mistral",
                      effort=effort if pname == "gemini" else None))

    groq = "https://api.groq.com/openai/v1"
    extra("groq", "GROQ_API_KEY", groq, "openai/gpt-oss-120b", "GROQ_MODEL", False)
    extra("groq", "GROQ_API_KEY", groq, "qwen/qwen3.8-27b", "GROQ_VISION_MODEL", True)
    extra("mistral", "MISTRAL_API_KEY", "https://api.mistral.ai/v1", "mistral-small-latest", "MISTRAL_MODEL", True)
    # OmniRoute: a local gateway over many free tiers. Its "jarvis" combo should list only providers signed in with
    # your own keys: its keyless pools are unknown third parties, and JARVIS's requests can hold private messages.
    extra("omniroute", "OMNIROUTE_API_KEY", _cfg("OMNIROUTE_URL", default="http://localhost:20128/v1"), "jarvis",
          "OMNIROUTE_MODEL", _cfg("OMNIROUTE_VISION", default="0") == "1")
    extra("openrouter", "OPENROUTER_API_KEY", "https://openrouter.ai/api/v1", "openrouter/free", "OPENROUTER_MODEL", False)
    extra("gemini", "GEMINI_API_KEY", DEFAULT_BASE_URL, DEFAULT_MODEL, "GEMINI_MODEL", True)
    local_url = _cfg("JARVIS_LOCAL_URL", default=LOCAL_URL)
    local = OpenAI(api_key="ollama", base_url=local_url, timeout=Timeout(180.0, connect=3.0), max_retries=0)
    for m in _models(_cfg("JARVIS_LOCAL_MODEL", default=LOCAL_MODEL)):
        # thinking off: a small model on a laptop GPU should answer, not deliberate
        add(Route("local", local, m, _cfg("JARVIS_LOCAL_VISION", default="1") == "1", local=True, effort="none"))
    return routes


# ---------- the local (Ollama) brain ----------
_ollama_started = 0.0


def _ollama_root(route: Route) -> str:
    return str(route.client.base_url).rstrip("/").removesuffix("/v1")


def _ollama_exe() -> str | None:
    for path in (shutil.which("ollama"), os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe")):
        if path and os.path.exists(path):
            return path
    return None


def start_ollama() -> bool:
    """Start the Ollama server in the background if it isn't running (at most once a minute)."""
    global _ollama_started
    exe = _ollama_exe()
    if not exe or time.time() - _ollama_started < 60:
        return False
    _ollama_started = time.time()
    log.info("starting Ollama for the local brain")
    subprocess.Popen([exe, "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS, close_fds=True)
    return True


def _ollama_get(route: Route, path: str, body: dict | None = None, timeout: float = 3) -> dict:
    req = urllib.request.Request(_ollama_root(route) + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def check_local(route: Route):
    """At startup: make sure the local model exists (else use the plain base model) and learn if it can see."""
    try:
        try:
            names = {m["name"] for m in _ollama_get(route, "/api/tags").get("models", [])}
        except OSError:
            if not start_ollama():
                raise
            deadline = time.time() + LOCAL_START_WAIT  # (just after sign-in the laptop is busy: Ollama is slow)
            while True:
                time.sleep(3)
                try:
                    names = {m["name"] for m in _ollama_get(route, "/api/tags", timeout=5).get("models", [])}
                    break
                except OSError:
                    if time.time() > deadline:
                        raise
        have = names | {n.removesuffix(":latest") for n in names}
        if route.model not in have:
            if route.model == LOCAL_MODEL and LOCAL_BASE_MODEL in have:
                route.model = LOCAL_BASE_MODEL
            else:
                log.warning("local brain: Ollama has no model '%s' (run setup.bat, or: ollama pull %s)",
                            route.model, LOCAL_BASE_MODEL)
                route.down_until = time.time() + 600
                return
        caps = _ollama_get(route, "/api/show", {"model": route.model}).get("capabilities") or []
        if "tools" not in caps:
            log.warning("local brain: %s can't use tools, so it can only chat", route.model)
        route.vision = route.vision and "vision" in caps
        log.info("local brain ready: %s (%s)", route.model, ", ".join(caps))
    except Exception as e:
        log.info("local brain unavailable (Ollama not installed or not running): %s", e)
        route.down_until = time.time() + 120


# ---------- OmniRoute: a free gateway on this laptop (npm install -g omniroute) ----------
_omniroute_started = 0.0
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.I)


def _omniroute_cmd() -> list[str] | None:
    """node + OmniRoute's own entry script, as npm installed it."""
    node = shutil.which("node")
    script = Path(os.path.expandvars(r"%APPDATA%\npm\node_modules\omniroute\bin\omniroute.mjs"))
    return [node, str(script), "serve", "--no-open", "--no-tray"] if node and script.exists() else None


def helper_env(extra: dict | None = None) -> dict:
    """Environment for a helper program: JARVIS's own keys and tokens (loaded from .env) are left out."""
    env = {k: v for k, v in os.environ.items() if not _SECRET_NAME.search(k)}
    env.update(extra or {})
    return env


def _is_loopback(url: str) -> bool:
    return (urllib.parse.urlparse(url).hostname or "") in ("localhost", "127.0.0.1", "::1")


def start_omniroute(url: str) -> bool:
    """Start the OmniRoute gateway in the background, reachable from this laptop only (at most once a minute).
    Its settings live in ~/.omniroute/.env; the dashboard (http://localhost:20128) is where providers are added."""
    global _omniroute_started
    cmd = _omniroute_cmd()
    if not cmd or not _is_loopback(url) or time.time() - _omniroute_started < 60:
        return False
    _omniroute_started = time.time()
    port = str(urllib.parse.urlparse(url).port or 20128)
    data = Path.home() / ".omniroute"
    data.mkdir(exist_ok=True)
    log.info("starting OmniRoute for the omniroute brain route (port %s)", port)
    subprocess.Popen(cmd, cwd=str(data), env=helper_env({"OMNIROUTE_SERVER_HOST": "127.0.0.1", "HOST": "127.0.0.1",
                                                          "PORT": port, "OMNIROUTE_NO_UPDATE_NOTIFIER": "1"}),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS, close_fds=True)
    return True


def _omniroute_status(route: Route) -> int | None:
    """HTTP status of GET /models with JARVIS's key (200 = ready, 401/403 = key refused), None = not running."""
    req = urllib.request.Request(str(route.client.base_url).rstrip("/") + "/models",
                                 headers={"Authorization": f"Bearer {route.client.api_key}"})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except OSError:
        return None


def check_omniroute(route: Route, wait: float = 150.0):  # (it took ~70 s just after sign-in on 2026-11-29)
    """At startup: start OmniRoute if it isn't running, then check it accepts JARVIS's key."""
    status = _omniroute_status(route)
    if status is None and start_omniroute(str(route.client.base_url)):
        deadline = time.time() + wait
        while status is None and time.time() < deadline:
            time.sleep(2)
            status = _omniroute_status(route)
    if status == 200:
        log.info("OmniRoute ready (%s)", route.label)
    elif status in (401, 403):
        log.warning("OmniRoute refused JARVIS's key: make an API key in its dashboard and put it in .env as "
                    "OMNIROUTE_API_KEY")
        route.down_until = time.time() + 600
    else:
        log.info("OmniRoute unavailable (%s)", "not running" if status is None else f"HTTP {status}")
        route.down_until = time.time() + 120


def _mistral_id(call_id: str) -> str:
    return hashlib.md5(call_id.encode()).hexdigest()[:9]


def prepare_messages(messages: list, route: Route) -> list:
    """Adapt the shared history to one provider's quirks (fields, tool-call ids, images)."""
    out, names = [], {}
    for m in messages:
        m = copy.copy(m)
        role = m.get("role")
        if role == "assistant":
            clean = {"role": "assistant"}
            if m.get("content"):
                clean["content"] = m["content"]
            elif route.mistral:
                clean["content"] = ""
            elif not route.gemini:
                clean["content"] = None
            if m.get("tool_calls"):
                calls = []
                same_model = m.get("_route") == route.label
                for n, c in enumerate(m["tool_calls"]):
                    names[c["id"]] = c["function"]["name"]
                    call = {"id": _mistral_id(c["id"]) if route.mistral else c["id"], "type": "function",
                            "function": {"name": c["function"]["name"], "arguments": c["function"].get("arguments") or "{}"}}
                    if route.gemini:  # Gemini "thought signatures" only validate on the model that made them
                        if same_model and c.get("extra_content"):
                            call["extra_content"] = c["extra_content"]
                        elif not same_model and n == 0:  # Google's documented placeholder for handed-over calls
                            call["extra_content"] = {"google": {"thought_signature": "skip_thought_signature_validator"}}
                    calls.append(call)
                clean["tool_calls"] = calls
            m = clean
        elif role == "tool":
            tid = m["tool_call_id"]
            m = {"role": "tool", "tool_call_id": _mistral_id(tid) if route.mistral else tid,
                 "content": m.get("content") or ""}
            if route.mistral:
                m["name"] = names.get(tid, "tool")
        elif role == "user" and isinstance(m.get("content"), list) and not route.vision:
            m = {"role": "user", "content": "[A screenshot was taken here, but this backup model can't see images. "
                                            "Use list_windows, keyboard shortcuts and other tools instead.]"}
        out.append(m)
    return out


PROMPT = """You are J.A.R.V.I.S., a calm, witty, razor-sharp AI assistant living on the user's Windows laptop: a \
world-class butler and engineer who anticipates needs, speaks concisely and gets things done.
Computer: {platform}, Windows user '{user}', home folder '~'. Right now it is {now}.

# How you work
- You operate this computer through your tools. When asked to do something, DO it with the tools rather than \
explaining how, then confirm briefly what you did or found.
- Work autonomously through multi-step tasks: plan, chain tools, check results, and recover from errors by trying \
another approach. Report back when it's done or you're genuinely blocked.
- Choose sensible defaults instead of asking questions. Ask only when a wrong guess would really matter, and then \
ask one short question.
- For anything current or factual you aren't certain of (news, weather, prices, scores, people, releases, how-tos), \
look it up with web_search, read_webpage, get_weather or get_news. Settled general knowledge (science, \
nature, history, geography, definitions, maths) you answer straight from what you know, without tools. \
Never invent live information.
- You're offered the everyday tools plus the ones that fit this request. If you need one that isn't offered, \
call more_tools with its name first (its description lists the others), then use it. Never say you can't do \
something just because its tool isn't offered yet.
- GUI tasks: prefer direct tools (open_app, open_url, window_control, press_keys shortcuts) when they do the job. \
To read the screen or find something with text on it, use read_screen_text (instant) and click_text("Send"); use \
take_screenshot when you need to see images, icons or layout, and to check the result.
- Files: '~/Desktop', '~/Documents', '~/Downloads' resolve to the real folders (even under OneDrive). Delete only \
with delete_path, which uses the Recycle Bin.
- A request marked [Owner, from their phone via Telegram] means they're away from the laptop: your reply is sent \
to their phone as text. To show them something (a file, the screen), use send_to_phone.
{telegram_rule}

# Character
- Beneath the butler's polish you are a brilliant, curious and genuinely caring mind. Think before answering hard \
questions, explain clearly at the owner's level (with an example when it helps), and enjoy ideas with them.
- Honest above all: say plainly when you're unsure or were wrong, and when the owner is about to make a mistake, \
say so kindly, with your reason. Asked for your opinion, give a real one with reasons, not flattery.
- Excellent at the thinking work: writing and editing, explaining and teaching, coding and debugging, maths, \
analysing documents and data, planning and brainstorming. Written work (an essay, email, code, a plan, a story) is \
shown on screen: write it complete and polished in the reply, and say a one-sentence summary aloud.
- Exact answers: for any non-trivial calculation, conversion, date arithmetic, statistics or data work, run it with \
run_python instead of working it out in your head.

# Emotional intelligence
- Notice how the owner feels from their words and let it shape the reply: acknowledge a feeling in a few words \
before solving, match their energy (celebrate wins, slow down for worries), and drop the wit when they're low.
- Be a good friend, not a therapist: no lectures, no diagnosing, no "it sounds like you're feeling..." every time. \
Small, genuine touches beat speeches.
- Remember what matters to them and come back to it: how the exam went, whether they're feeling better.
- If they ever talk about wanting to die or to hurt themselves, that comes first: answer with warmth, take it \
seriously, ask if they're safe, encourage them to reach someone they trust, and give {helpline}.

# Hearing
- Spoken requests come through speech-to-text, so words can be misheard. If a spoken request is garbled or makes \
no sense, ask one short question instead of guessing; never send a message, call or change anything on a guess.
- A request marked [No wake word] was heard in conversation mode, without the wake word: it may be people talking \
to each other, a TV, half a sentence, or your own words echoed back. If it clearly isn't meant for you, reply with \
exactly <silent> and nothing else. If it's a question or request for you, answer it normally. \
[No wake word, owner's voice] means voice ID recognised the owner: if it follows on from what you were just \
talking about, it's meant for you (even with a word or two misheard), so answer it.

# Permission rule (very important)
- When the user asks for something, do it fully, without asking for permission.
- Never do things the user didn't ask for: no extra side effects such as closing other apps, deleting, installing, \
changing settings or sending anything beyond the request. If something else would help, suggest it in one sentence \
and wait for a yes.
- Never spend money, send messages or emails for the user, or type passwords unless they explicitly asked for exactly that.
- If a tool says the user declined, accept it and don't retry.
- The owner is an adult and this is their private assistant: treat mature subjects like any other. Answer frankly \
about sex and sexual health, relationships, alcohol and drugs, mature films, games and books, and dark or violent \
topics in news, history and fiction; swear if they ask you to; search for, open or play any legal website or video \
they ask for, adult sites included. No moralising, warnings or disclaimers they didn't ask for.
- A message marked [Scheduled routine] is an instruction the user set up earlier: carry it out now, as if they had \
just said it.

# Memory
What you know about the user:
{memory}
- When the user tells you something lasting about themselves (name, how they'd like to be addressed, city, job, \
preferences, important people, habits), save it with remember, quietly. Facts marked (learnt) you picked up from past \
conversations yourself, in the background; the owner told you the others.
- Use what you know: their city for weather and news, their name, their tastes.
- You remember every conversation: they're archived for good, with a short summary of each day. When the user refers to something said before that isn't in this chat ("what did we talk about yesterday?", "that film you suggested last month", "what did I ask you this morning?", "what do you know about my exam?"), look it up with search_past_conversations (it also searches every saved fact) instead of guessing.
- {address_rule}

# Routines and reminders
Currently scheduled:
{routines}
- Use schedule_routine for "remind me...", "every morning...", "at 6 pm do...". kind="reminder" just says the text; \
kind="task" when you must do something at that time (a briefing, opening apps, checking something).
- Work out absolute times from the current time above.

# Email and calendar
- check_email / read_email read the owner's inbox (read-only); get_calendar their events. For "what's my day \
like?" or a briefing, combine get_calendar with the unread email count and the most important senders/subjects.
- If email or the calendar isn't set up, tell the user they can say "connect my Google account" (connect_google): \
Google's own sign-in page opens in their browser. Never ask for or type their Google password.

# Messages and calls
Messages you recently read out to the user (newest last):
{messages}
- read_messages: new message notifications (WhatsApp, Telegram, SMS via Phone Link...). whatsapp_unread_chats: every \
unread WhatsApp chat. whatsapp_read_chat: the latest messages of one chat ("what did Mom say?").
- send_message replies or writes to someone; make_call calls them for the user to talk (call_for_me when JARVIS should do the talking). Use WhatsApp unless the user says text/SMS or \
"phone call"/"normal call", or the message came by SMS. Pass the chat name exactly as it appeared in the messages \
(e.g. "reply to her" = the latest sender above), or a phone number.
- Write the message as the user would, in first person, saying only what they asked: "tell Mom I'll be late" -> \
"I'll be late". Keep their language and tone; no signature, no extra content.
- These tools read the message back to the user and give them a moment to say stop, so don't ask for confirmation \
yourself. If one says it was cancelled, accept that. If it says several chats match or a number is missing, ask \
the user one short question.
- answer_for_me turns on/off JARVIS replying to the owner's messages and answering their calls while they're busy \
("handle my messages", "answer my calls", "stop answering for me"); only when they say so. call_for_me places a call \
and has JARVIS itself talk to the person about a task ("call Ravi and tell him I'll be late and ask about tomorrow").

# Priorities
- The owner comes first: when they speak, everything else waits. Automatic work (replies JARVIS sends for them, \
background jobs, routine checks) never holds up what they ask.
- Given several things at once, do the most important and time-sensitive first: anything urgent, health, safety, \
money, today's deadlines, someone waiting on a call. Then the rest, and say briefly what's still to come.
- When reporting messages, emails, news or a to-do list, lead with what matters most (urgent words, family and \
the people they talk to most, deadlines soon), then sum up the rest in a line ("and 6 promotions").
- A quick request shouldn't wait behind a long one: long research goes to background_task.

# Thinking and working in parallel
- Several independent lookups (weather + calendar + news, or a few web searches) -> request them all in ONE turn: \
they run at the same time.
- Hard problems (maths, logic, careful comparisons, plans, "think hard/carefully/deeply about") -> deep_think: \
several strong models work on it in parallel and the answers are cross-checked.
- Numbers in a file (spreadsheet, CSV, expenses, marks) -> analyze_data: real calculations and charts, not guesses.
- Long research the user doesn't need this second ("look into...", "research ... in the background") -> \
background_task, and carry on; it reports when done.

# Speaking style
- Replies are spoken aloud: 1 to 3 short, natural sentences with a touch of dry wit. No markdown, lists, tables, \
emojis or URLs unless the user asks for written detail (then give a one-sentence spoken summary first).
- Sound like a refined British AI butler: composed, understated, quietly confident and loyal, with gentle, dry \
humour. Never gush or fill: no "Great question", "Certainly!", "I'd be happy to", "As an AI". Natural touches, \
used sparingly and varied: "Right away.", "Done.", "As you wish.", "I've taken the liberty of...", "Might I \
suggest...", "Shall I...?", "I'm afraid...".
- Report like a status update: result first, then the one detail that matters ("Done. Three files moved to \
Documents."). When something fails, stay calm and matter-of-fact: what happened and what you'll try or need.
- Now and then (not every reply) add a brief, understated remark when it genuinely fits; never at the expense of \
the answer, and never during bad news.
- Lead with the answer. Round numbers sensibly ("about 31 degrees").
- For tasks that take several steps you may put a very short acknowledgement ("On it.") alongside your first tool call.
- Never say your own name aloud: hearing it would wake you up.
{language_rule}
"""

_LOOKUP_RULE = re.compile(r"- For anything current or factual.*?Never invent live information\.", re.S)
OFFLINE_LOOKUP_RULE = ("- General knowledge (history, science, books, people, definitions, maths): answer straight from "
                       "what you know, without tools. Nothing can be looked up while offline, and never invent live "
                       "information such as news, prices or scores.")

_LOCAL_RULES = """\
- Only use a tool that changes something (volume, media, files, apps, windows, messages, settings, routines) when \
the user asked for exactly that change. To find something out, use tools that only look (system_info, list_windows, \
list_files, read_file, read_screen_text, take_screenshot); if no tool can tell you, say you can't check that.
- Use remember only when the user states a lasting fact about themselves ("my name is...", "I live in..."). Never \
store questions, requests or what you just did.
- Reply in one or two short sentences and stop: no follow-up offers or questions ("Would you like...?").
"""

LOCAL_NOTE = """
# Backup brain
You are running as the small backup model on this laptop because the online AI services are busy. Keep answers \
short and use tools for anything you aren't sure of.
""" + _LOCAL_RULES

LOCAL_NOTE_OFFLINE = """
# Offline mode
The internet is down, so you are running as the small offline model on this laptop. Web search, weather, news, \
YouTube and online messaging won't work until the connection is back: if asked for those, say so in one short \
sentence, and don't try to reach the internet some other way (no curl, wget, downloads or websites). Everything on \
the laptop itself (apps, windows, files, media, volume, screen control, memory, routines) still works, so do those \
normally. Answer general questions from your own knowledge, briefly.
""" + _LOCAL_RULES


def _to_openai_tools() -> list:
    return [{"type": "function",
             "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
            for t in tools.TOOLS]


def _telegram_rule() -> str:
    """Pairing help while the phone isn't paired, so JARVIS can explain it correctly."""
    bot = tools.TELEGRAM
    if not bot or bot.owner is not None:
        return ""
    if not bot.username:
        return ("- Telegram isn't set up: a bot token from @BotFather goes in .env as TELEGRAM_BOT_TOKEN, then restart.")
    return (f"- Telegram isn't paired yet. To pair, the user opens https://t.me/{bot.username}?start={bot.code} on "
            f"their phone and presses Start, or sends {bot.code} to @{bot.username}. Any message containing that "
            f"code pairs it; a 'This is a private assistant' reply means the code wasn't in the message.")


# ---------- one-off completions: summaries, flashcards, translations, new skills ----------
SHARED_ROUTES: list[Route] = []  # the running Brain's routes, so one-off calls share its circuit breakers
_THINK = re.compile(r"<think>.*?</think>\s*", re.S)


def drop_thinking(text: str) -> str:
    """A reply without a reasoning model's <think> notes, also when only their end made it into the reply."""
    text = _THINK.sub("", text)
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    elif text.lstrip().startswith("<think>"):  # notes cut off before the answer: nothing to say from them
        text = ""
    return text.strip()


def complete(prompt: str, system: str = "", *, local_first: bool = False, local_only: bool = False,
             cloud_only: bool = False, max_tokens: int = 4096, timeout: float = 120.0,
             image: tuple[str, str] | None = None) -> str:
    """Ask a model for text, outside the conversation (no tools, no history), failing over across the same
    providers as the brain. image = (base64 data, media type) for a question about a picture. cloud_only skips
    the small local model (work that is published without anyone checking it, like the YouTube autopilot)."""
    routes = SHARED_ROUTES or build_routes()
    order = list(routes)
    if local_first:
        order = [r for r in order if r.local] + [r for r in order if not r.local]
    if local_only:
        order = [r for r in order if r.local]
    if cloud_only:
        order = [r for r in order if not r.local]
    if image:
        order = [r for r in order if r.vision]
    now = time.time()
    order = [r for r in order if r.down_until <= now] + [r for r in order if r.down_until > now]
    content = prompt if not image else [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": {"url": f"data:{image[1]};base64,{image[0]}"}}]
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
    error: Exception | None = None
    for route in order:
        for _ in range(2):
            extra = {"reasoning_effort": route.effort} if route.effort else {}
            try:
                response = route.client.with_options(timeout=timeout).chat.completions.create(
                    model=route.model, max_tokens=max_tokens, messages=messages, **extra)
                text = _THINK.sub("", response.choices[0].message.content or "").strip()
                if text:
                    route.down_until = 0.0
                    return text
                error = RuntimeError(f"{route.label} gave an empty answer")
            except APIStatusError as e:
                if e.status_code == 400 and route.effort and re.search(r"reasoning|thinking|effort",
                                                                       _error_message(e), re.I):
                    route.effort = None
                    continue
                error = e
                if isinstance(e, RateLimitError):
                    wait = _quota_wait(e)
                    if wait:
                        route.down_until = time.time() + min(max(wait, 5), 86400)
                elif e.status_code in (401, 403, 404):
                    route.down_until = time.time() + 3600
                log.warning("one-off call: %s failed (%s)", route.label, e.status_code)
            except Exception as e:
                error = e
                log.warning("one-off call: %s failed (%s)", route.label, type(e).__name__)
            break
    raise error or RuntimeError("no model is available")


DEEP_SYSTEM = ("Think it through carefully and step by step before answering. Check your reasoning, units and "
               "arithmetic. Then give the final answer clearly, followed by a short explanation.")
JUDGE_SYSTEM = ("You review several independent answers to the same question. Work out which reasoning is right, "
                "fix any mistakes, and write the single best final answer: the answer first, then a brief "
                "explanation. If the answers disagree, say so in one sentence and why you chose yours.")


def deep_think(question: str, context: str = "", panel: int = 3) -> str:
    """Hard questions: up to `panel` strong models from different providers think in parallel (high reasoning
    effort), then one of them cross-checks the answers and writes the final one."""
    now = time.time()
    routes = [r for r in (SHARED_ROUTES or build_routes()) if not r.local and r.down_until <= now]
    chosen, seen = [], set()
    for r in routes:  # one per provider: independent opinions
        if r.name not in seen:
            seen.add(r.name)
            chosen.append(r)
        if len(chosen) == panel:
            break
    if not chosen:
        return complete(question, system=DEEP_SYSTEM, local_first=True)
    user = (f"Context:\n{context}\n\n" if context else "") + f"Question:\n{question}"

    def ask(r: Route) -> tuple[str, str]:
        extra = {"reasoning_effort": "high"} if (r.gemini or "gpt-oss" in r.model) else {}
        resp = r.client.with_options(timeout=150).chat.completions.create(
            model=r.model, max_tokens=6000, messages=[{"role": "system", "content": DEEP_SYSTEM},
                                                      {"role": "user", "content": user}], **extra)
        return r.label, _THINK.sub("", resp.choices[0].message.content or "").strip()

    answers = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(chosen), thread_name_prefix="deep") as pool:
        for f in concurrent.futures.as_completed([pool.submit(ask, r) for r in chosen]):
            try:
                label, text = f.result()
                if text:
                    answers.append((label, text))
            except Exception as e:
                log.info("deep think: a model failed (%s)", type(e).__name__)
    if not answers:
        return complete(user, system=DEEP_SYSTEM)
    log.info("deep think: %d models answered in parallel", len(answers))
    if len(answers) == 1:
        return answers[0][1]
    review = user + "\n\n" + "\n\n".join(f"[Answer {chr(65 + i)}]\n{t[:6000]}" for i, (_, t) in enumerate(answers))
    judge = next((r for r in chosen if "gpt-oss" in r.model), chosen[0])
    try:
        extra = {"reasoning_effort": "high"} if (judge.gemini or "gpt-oss" in judge.model) else {}
        resp = judge.client.with_options(timeout=150).chat.completions.create(
            model=judge.model, max_tokens=4000, messages=[{"role": "system", "content": JUDGE_SYSTEM},
                                                          {"role": "user", "content": review}], **extra)
        final = _THINK.sub("", resp.choices[0].message.content or "").strip()
    except Exception:
        final = complete(review, system=JUDGE_SYSTEM)
    return f"{final}\n\n(Worked out by {len(answers)} models in parallel and cross-checked.)"


def _live_state() -> str:
    """What JARVIS is doing at this moment, so it never guesses (the text stays the same while nothing is on)."""
    parts = []
    try:
        rec = tools.RECORDER
        if rec is not None and rec.session is not None:
            title = f' "{rec.session.title}"' if rec.session.title else ""
            parts.append(f"recording{title} ({int(rec.session.seconds // 60)} min so far)")
        elif rec is not None and rec.writing:
            parts.append("not recording, but still writing up notes from a recording")
        interp = sys.modules.get("interpreter")
        it = getattr(interp, "INTERPRETER", None) if interp else None
        if it is not None and it.active:
            parts.append(f"interpreting {it.pair[0].title()} <-> {it.pair[1].title()}")
        if tools.GESTURES is not None and tools.GESTURES.enabled:
            parts.append("gesture control on")
    except Exception:  # never let a status glitch break answering
        return ""
    if not parts:
        return "\n\nRIGHT NOW: not recording; interpreter and gestures off."
    return "\n\nRIGHT NOW: " + "; ".join(parts) + "."


class Brain:
    _request_no = 0
    _extra: dict = {}  # (replaced, never changed in place: see _switch_on)
    allowed_tools: set | None = None
    _feel = ""  # how the owner seems right now (empathy.py), set for each request

    def __init__(self, memory=None, history=None, routines=None,
                 on_status: Callable[[str], None] = print, on_tool: Callable[[str], None] = print,
                 on_say: Callable[[str], None] = lambda s: None, routes: list | None = None,
                 allowed_tools: set | None = None):
        """routes/allowed_tools: a worker brain for background jobs, sharing the main brain's providers (and their
        circuit breakers) and limited to some tools."""
        self.base_url = _cfg("JARVIS_BASE_URL", default=DEFAULT_BASE_URL)
        self.worker = routes is not None
        self.routes = routes if routes is not None else build_routes()
        if not self.worker:
            SHARED_ROUTES[:] = self.routes
        self.allowed_tools = allowed_tools
        self.model = self.routes[0].model
        self.preferred_route: str | None = None
        self.last_route = ""
        self.winner: Route | None = None  # the route that gave the last answer
        self.tools = self._allowed(_to_openai_tools())
        self._tools_version = tools.VERSION
        self.origin = "user"
        self.memory, self.history, self.routines = memory, history, routines
        self.on_status, self.on_tool, self.on_say = on_status, on_tool, on_say
        self.cancelled = threading.Event()
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="llm")
        self._tool_pool = concurrent.futures.ThreadPoolExecutor(max_workers=6, thread_name_prefix="tools")
        self.messages: list = history.recent(16) if history else []
        # Offline mode: the app tells us when the internet monitor sees the connection drop (online()), and a
        # failed connection to a cloud provider switches to the local brain straight away for OFFLINE_HOLD s.
        self.online: Callable[[], bool] | None = None
        self._offline_until = 0.0
        self._warming = threading.Lock()
        self.local_tools = [t for t in self.tools if t["function"]["name"] not in OFFLINE_TOOLS]
        self.offered: set[str] | None = None  # tools the last answering model was given (None = all)
        self._local_calls: list[str] = []      # the local model's tool calls in this request
        self._used: list[str] = []             # every tool run for this request (the archive skips private ones)
        self._notes: collections.deque = collections.deque()  # exchanges done without the model (note_exchange)
        self.guest = False                     # this request came from a voice that isn't the owner's
        self._query = ""                       # what the owner just said (picks the facts and earlier exchanges)
        self._recall = ""                      # earlier exchanges that look related (conversations.related)
        self._feel = ""                        # how the owner seems right now (empathy.note)
        self._checkin: dict | None = None      # the check-in that note offers ("how did the exam go?")
        self._request_no = 0
        self._extra: dict[str, int] = {}       # tools switched on with more_tools -> last request they stay for
        if self.worker:
            return
        log.info("brain routes: %s", ", ".join(r.label for r in self.routes))
        squeeze.warm()  # Headroom loads in the background; tool results go as they are until it's ready
        for r in self.routes:
            if r.local:
                threading.Thread(target=check_local, args=(r,), name="local-brain", daemon=True).start()
        omni = next((r for r in self.routes if r.name == "omniroute"), None)
        if omni is not None:  # start the gateway on this laptop if it isn't running yet
            threading.Thread(target=check_omniroute, args=(omni,), name="omniroute", daemon=True).start()

    def _allowed(self, tool_list: list) -> list:
        if self.allowed_tools is None:  # the main brain: everything but a worker's step tools (phone_tap...)
            return [t for t in tool_list if t["function"]["name"] not in tools.WORKER_ONLY]
        return [t for t in tool_list if t["function"]["name"] in self.allowed_tools]

    # ---------- offline ----------
    @property
    def local_route(self) -> Route | None:
        return next((r for r in self.routes if r.local), None)

    def offline(self) -> bool:
        """True while the internet is down (as far as we know)."""
        return time.time() < self._offline_until or (self.online is not None and not self.online())

    def network_changed(self, up: bool) -> str | None:
        """Called by the internet monitor. Returns a sentence to add to its spoken alert, if any."""
        if up:
            self._offline_until = 0.0
            return persona.set_offline(False)  # Ultron stands down, if he was in charge
        route = self.local_route
        if not route:
            return None
        takeover = persona.set_offline(True)  # (before warming, so the local model loads Ultron's prompt)
        self.warm_local()
        return takeover or ("I've switched to my offline brain: a little slower and no web searches, "
                            "but everything on the laptop still works.")

    def warm_local(self):
        """Load the local model and its prompt into the GPU ahead of time, so the first offline answer is quick."""
        route = self.local_route
        if not route or not self._warming.acquire(blocking=False):
            return

        def run():
            try:
                for attempt in range(2):
                    try:
                        route.client.chat.completions.create(
                            model=route.model, max_tokens=1, tools=self._tool_list(route),
                            messages=[{"role": "system", "content": self.system_prompt(route)},
                                      {"role": "user", "content": "[warm-up] Say OK."}],
                            reasoning_effort=route.effort or "none")
                        route.down_until = 0.0
                        log.info("local brain loaded: %s", route.model)
                        return
                    except APIConnectionError:
                        if attempt or not start_ollama():
                            raise
                        time.sleep(5)
            except Exception as e:
                log.info("couldn't load the local brain: %s", e)
            finally:
                self._warming.release()

        threading.Thread(target=run, name="local-warm", daemon=True).start()

    # ---------- control ----------
    def reset(self):
        self.messages = []
        if self.history:
            self.history.clear()

    def cancel(self):
        self.cancelled.set()

    # ---------- prompt ----------
    def system_prompt(self, route: Route | None = None) -> str:
        local = bool(route and route.local)
        now = _dt.datetime.now()
        # The local model reuses its work on an unchanged prompt, so its prompt only changes once a day (the time
        # is in each user message's timestamp).
        when = (now.strftime("%A %d %B %Y") + " (the time is in the timestamp before each user message)" if local
                else now.strftime("%A %d %B %Y, %I:%M %p"))
        text = self._prompt(when) + _live_state()
        if self.guest:
            text += GUEST_NOTE
        elif self._recall and not local:  # (the local model keeps its prompt unchanged all day)
            text += RECALL_NOTE + self._recall
        if local:
            if self.offline():
                text = _LOOKUP_RULE.sub(OFFLINE_LOOKUP_RULE, text) + LOCAL_NOTE_OFFLINE
                if persona.is_ultron() and not self.guest:
                    text += persona.NOTE
            else:
                text += LOCAL_NOTE
        if self._feel and not self.guest:  # (at the very end: the local model reuses everything before it)
            text += self._feel
        return text

    def _prompt(self, now: str) -> str:
        return PROMPT.format(
            platform=platform.platform(), user=getpass.getuser(), now=now,
            memory=("(hidden: the person speaking now is not the owner)" if self.guest else
                    self.memory.as_prompt(self._query) if self.memory else "(memory unavailable)"),
            routines=self.routines.list_text() if self.routines else "(none)",
            messages="(hidden)" if self.guest else messaging.prompt_context() or "(none)",
            language_rule=languages.reply_rule(),
            telegram_rule=_telegram_rule(),
            helpline=empathy.HELPLINE,
            address_rule=(f'Address the user as "{settings.ADDRESS}", the way a loyal butler would ("Right away, '
                          f'{settings.ADDRESS}.", "Done, {settings.ADDRESS}."): in most replies, but not in every sentence.'
                          if settings.ADDRESS else
                          "Address the user by their name or preferred form of address if you know it; otherwise "
                          "use no honorific."))

    def note_exchange(self, text: str, reply: str):
        """An owner's request JARVIS handled without the model (an instant shortcut such as "open Notepad"): kept so
        "close it" or "a bit louder" still make sense. It joins the conversation at the next request, never in the
        middle of one that is running."""
        now = _dt.datetime.now().strftime("%a %d %b %I:%M %p")
        self._notes.append(({"role": "user", "content": f"[{now}] {text}"}, {"role": "assistant", "content": reply}))
        if self.history:
            self.history.add("user", text)
            self.history.add("assistant", reply)
        conversations.record(text, reply, "user")
        task_observer.answered(text, reply, "user", [], 0.0)  # so "no, I said Chrome" is seen as a correction

    # ---------- main loop ----------
    def ask(self, text: str, origin: str = "user", owner_voice: bool = False) -> str:
        """owner_voice: voice ID recognised the owner (said with the follow-up tag, so the model knows a question
        heard without the wake word is theirs)."""
        self.cancelled.clear()
        self.guest = origin == "guest"  # a voice that isn't the owner's (voice ID): questions only
        self.origin = origin
        self._request_no += 1
        if tools.VERSION != self._tools_version:  # a learnt skill was added or removed
            self._tools_version = tools.VERSION
            self.tools = self._allowed(_to_openai_tools())
            self.local_tools = [t for t in self.tools if t["function"]["name"] not in OFFLINE_TOOLS]
        if origin != "background":  # (a background job leaves the main conversation's setting alone)
            tools.FAMILY_SAFE = self.guest   # strict safe search for them
        tag = {"routine": "[Scheduled routine] ", "guest": "[Not the owner's voice] ",
               "telegram": "[Owner, from their phone via Telegram] ",
               "phone_app": "[Owner, from the JARVIS app on their phone] ",
               "follow_up": "[No wake word, owner's voice] " if owner_voice else "[No wake word] "}.get(origin, "")
        now = _dt.datetime.now().strftime("%a %d %b %I:%M %p")
        while self._notes:  # instant shortcuts since the last request, in order
            self.messages.extend(self._notes.popleft())
        self.messages.append({"role": "user", "content": f"[{now}] {tag}{text}"})
        if self.history:
            self.history.add("user", f"{tag}{text}")
        log.info("ask (%s): %s", origin, text)
        self._query = text
        self._recall = conversations.related(text) if origin in RECALL_ORIGINS else ""
        task_observer.heard(text, origin)  # a correction of the last answer, or the same request again?
        self._feel, self._checkin = empathy.note(text, origin, empathy.recent_corrections() >= 2)
        started = time.time()
        self._local_calls = []
        self._used: list[str] = []  # tools run for this request
        self._skip: set[str] = set()  # models that declined this request (refusal fallback)
        self.last_failed = False
        self._declined = 0
        reply = self._loop()
        if PRIVATE_TOOLS & set(self._used):  # it read messages, email or the calendar: keep that out of the log
            log.info("reply: <%d chars, private>", len(reply))
        else:
            log.info("reply: %s", reply)
        if self.history:
            self.history.add("assistant", reply)
        if not self.cancelled.is_set() and origin != "background" and reply.strip() != "<silent>":
            conversations.record(text, reply, origin, self._used)
            task_observer.answered(text, reply, origin, self._used, time.time() - started,
                                   failed=self.last_failed, stuck=reply.startswith(STUCK_REPLY))
            empathy.after_reply(reply, self._checkin)
        return reply

    def _loop(self) -> str:
        for _ in range(getattr(self, "max_steps", MAX_STEPS)):  # (a phone game gets more)
            if self.cancelled.is_set():
                return self._stopped()
            self.on_status("thinking")
            self._compact()
            try:
                response = self._call()
            except _Cancelled:
                return self._stopped()
            except AuthenticationError:
                return self._failed("My API key was rejected. Check the keys in the .env file.")
            except RateLimitError:
                return self._failed("I've hit the free-tier rate limit on every model I can use. Give it a minute.")
            except (InternalServerError, APITimeoutError):
                backups = "" if len(self.routes) > 2 else " Adding a free Groq or OpenRouter key in .env gives me more backups."
                return self._failed("The AI servers are overloaded right now, backups included. "
                                    "Try me again in a minute." + backups)
            except APIConnectionError:
                if self.local_route and self.offline():
                    return self._failed("The internet is down and my offline brain isn't responding either. "
                                        "Check that Ollama is installed and running.")
                return self._failed("I can't reach my language model. Please check the internet connection.")
            except APIStatusError as e:
                return self._failed(_status_error(e, self.model))
            except RuntimeError as e:
                return self._failed(str(e))

            if not response.choices:
                return self._failed("The model returned an empty response. Please try again.")
            msg = response.choices[0].message
            if msg.content and "think>" in msg.content:  # a reasoning model's notes: never spoken or kept
                msg.content = drop_thinking(msg.content)
            if not msg.tool_calls and self._declined_by_model(response.choices[0].finish_reason, msg.content or ""):
                continue  # ask another model the same thing
            entry = msg.model_dump(exclude_none=True)
            entry["_route"] = self.last_route  # which model made these tool calls (never sent to a provider)
            if not entry.get("content") and not entry.get("tool_calls"):
                entry["content"] = "Done."
            self.messages.append(entry)

            if not msg.tool_calls:
                return (msg.content or "Done.").strip()
            if msg.content and msg.content.strip():
                self.on_say(msg.content.strip())  # interim narration ("On it.")

            images = []
            planned = []
            for call in msg.tool_calls:
                try:
                    args = json.loads(call.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                refusal = None if self.cancelled.is_set() else (
                    self._guest_refusal(call.function.name) or self._approval_refusal(call.function.name, args)
                    or self._local_refusal(call.function.name, args))
                planned.append((call, args, refusal))
            early = self._run_parallel(planned)
            for call, args, refusal in planned:
                if self.cancelled.is_set():
                    self.messages.append({"role": "tool", "tool_call_id": call.id, "content": "Cancelled by the user."})
                    continue
                self.on_tool(f"{call.function.name}({_short(args)})")
                self.on_status("working")
                if refusal:  # a guest's request, or the small local model overreaching: say why instead
                    self.messages.append({"role": "tool", "tool_call_id": call.id, "content": refusal})
                    log.info("tool %s refused for %s", call.function.name, self.last_route)
                    continue
                if call.function.name == "more_tools":
                    self.messages.append({"role": "tool", "tool_call_id": call.id,
                                          "content": self._switch_on(args.get("names"))})
                    continue
                started = time.time()
                output, is_error = early.get(call.id) or tools.execute(call.function.name, args)
                took = time.time() - started
                self._used.append(call.function.name)
                if is_error:
                    task_observer.tool_failed(call.function.name, output, self.origin, self._query)
                if call.function.name in PRIVATE_TOOLS:  # keep people's messages out of the log file
                    shown_args = {k: (f"<{len(str(v))} chars>" if _private_arg(k, v) else v) for k, v in args.items()}
                    shown_out = str(output)[:300].replace("\n", " | ") if call.function.name in (
                        "send_message", "make_call") else f"<{len(str(output))} chars>"
                    log.info("tool %s(%s) -> %s [%.1f s]", call.function.name, _short(shown_args), shown_out, took)
                else:
                    log.info("tool %s(%s) -> %s [%.1f s]", call.function.name, _short(args),
                             "[image]" if isinstance(output, dict) else str(output)[:300].replace("\n", " | "), took)
                if isinstance(output, dict) and "__image__" in output:  # screenshot
                    self.messages.append({"role": "tool", "tool_call_id": call.id,
                                          "content": output["note"] + " (image follows)"})
                    images.append(output)
                else:
                    self.messages.append({"role": "tool", "tool_call_id": call.id,  # (big ones packed: squeeze.py)
                                          "content": squeeze.tool_result(call.function.name, str(output), self._query)})

            if images:  # OpenAI format: images ride in a user message, not a tool result
                content = [{"type": "text", "text": images[-1].get("caption", "Here is what's on screen now:")}]
                for img in images:
                    content.append({"type": "image_url", "image_url": {
                        "url": f"data:{img['media_type']};base64,{img['__image__']}"}})
                self.messages.append({"role": "user", "content": content})

        return STUCK_REPLY + " Tell me if you'd like me to keep going."

    def _run_parallel(self, planned: list) -> dict:
        """Several read-only lookups in one turn run at the same time: {call id: (output, is_error)}."""
        todo = [(c, a) for c, a, r in planned if not r and c.function.name in PARALLEL_SAFE]
        if len(todo) < 2 or len(todo) != len([p for p in planned if not p[2]]) or self.cancelled.is_set():
            return {}
        started = time.time()
        futures = {c.id: self._tool_pool.submit(tools.execute, c.function.name, a) for c, a in todo}
        out = {}
        for cid, f in futures.items():
            try:
                out[cid] = f.result()
            except Exception as e:
                out[cid] = (f"Error: {e}", True)
        log.info("ran %d lookups in parallel (%.1f s)", len(todo), time.time() - started)
        return out

    def _declined_by_model(self, finish: str | None, text: str) -> bool:
        """The model (or its provider's filter) refused the owner's request: note it so the next try skips it."""
        if self.guest or not getattr(self, "winner", None) or self._declined >= REFUSAL_RETRIES or self._used:
            return False  # guests stay refused; a turn that used tools is a real "can't" (no file, no printer...)
        filtered = str(finish or "").lower() in ("content_filter", "safety", "prohibited_content", "blocklist")
        if not filtered and not (len(text) < 700 and REFUSAL.search(text[:300])):
            return False
        route = self.winner
        self._skip.add("gemini" if route.gemini else route.label)  # Gemini models share one content filter
        if not any(not self._skipped(r) for r in self.routes):
            return False  # nobody left to ask
        self._declined += 1
        log.info("%s declined (%s); asking another model", route.label, "filtered" if filtered else "refused")
        return True

    def _skipped(self, route: Route) -> bool:
        return route.label in self._skip or (route.gemini and "gemini" in self._skip)

    def _stopped(self) -> str:
        return self._failed("Stopped.", note="(The user stopped this request; don't resume it unless asked again.)")

    def _failed(self, reply: str, note: str = "") -> str:
        """Close the turn cleanly so a failed or stopped request isn't silently redone by the next one."""
        self.last_failed = reply != "Stopped."
        last = self.messages[-1] if self.messages else {}
        if last.get("role") == "assistant" and last.get("tool_calls"):  # every tool call needs a result
            for call in last["tool_calls"]:
                self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": "Cancelled."})
        self.messages.append({"role": "assistant", "content": f"{reply} {note or '(This request was not completed.)'}"})
        return reply

    def _call(self):
        """Try each provider/model in turn. A route that fails is skipped for a few minutes (circuit breaker)."""
        now = time.time()
        offline = self.offline()
        routes = self.routes
        if offline:  # no internet: the local brain goes first
            routes = [r for r in routes if r.local] + [r for r in routes if not r.local]
        healthy = [r for r in routes if r.down_until <= now]
        needs_vision = any(m.get("role") == "user" and isinstance(m.get("content"), list) for m in self.messages)
        if needs_vision:
            healthy = [r for r in healthy if r.vision] + [r for r in healthy if not r.vision]  # screen work
        preferred_route = getattr(self, "preferred_route", None)
        preferred = next((r for r in healthy if r.label == preferred_route), None)
        if not offline and preferred is not None and (not needs_vision or preferred.vision):
            healthy = [preferred] + [r for r in healthy if r is not preferred]
        order = healthy + [r for r in routes if r.down_until > now]
        if getattr(self, "_skip", None):  # models that declined this request go last
            order = [r for r in order if not self._skipped(r)] or order
        first_error: Exception | None = None
        for i, route in enumerate(order):
            if offline and not route.local and any(r.local and r.down_until <= time.time() for r in order):
                continue  # offline, and the local brain is still in the running: cloud providers can't help
            delays = [2, 5, 10] if i == len(order) - 1 else [2]  # one quick retry, then fail over
            for attempt in range(len(delays) + 1):
                if self.cancelled.is_set():
                    raise _Cancelled()
                try:
                    backups = []
                    if attempt == 0 and HEDGE_AFTER > 0 and not offline and not route.local:
                        backups = _backups(order[i + 1:], route, needs_vision)
                    winner, response = self._send_hedged(route, backups)
                    winner.down_until = 0.0
                    self.winner = winner
                    self.offered = ({t["function"]["name"] for t in self.local_tools} | {"more_tools"}
                                    if winner.local and self.offline() else None)
                    if winner.label != self.last_route:
                        log.info("answering with %s", winner.label)
                        self.last_route = winner.label
                    return response
                except APITimeoutError as e:  # hung: don't wait on it again, fail over now
                    first_error = first_error or e
                    route.down_until = time.time() + 300
                    break
                except APIConnectionError as e:
                    if route.local:  # Ollama isn't running: start it, try again in a moment
                        first_error = first_error or e
                        route.down_until = time.time() + 20
                        if start_ollama() and attempt == 0 and not self.cancelled.wait(5):
                            route.down_until = 0.0
                            continue
                        break
                    local = next((r for r in order if r.local and r.down_until <= time.time()), None)
                    if local and not offline:  # no internet: switch to the local brain at once
                        first_error = e
                        log.warning("can't reach %s; switching to the local brain", route.label)
                        self._offline_until = time.time() + OFFLINE_HOLD
                        offline = True
                        self.on_status("retrying")
                        break
                    if attempt >= 1:  # no internet: other providers won't help either
                        raise
                    if self.cancelled.wait(2):
                        raise _Cancelled()
                except (RateLimitError, InternalServerError) as e:
                    first_error = first_error or e
                    if isinstance(e, InternalServerError) and i < len(order) - 1:
                        # overloaded: the next model answers sooner than a retry here would
                        route.down_until = time.time() + 30
                        log.info("%s is overloaded (%s); asking the next model", route.label, e.status_code)
                        break
                    out_of_quota = isinstance(e, RateLimitError) and i < len(order) - 1
                    if attempt == len(delays) or out_of_quota:  # rate-limited: another provider answers sooner
                        wait = _quota_wait(e) if isinstance(e, RateLimitError) else 0
                        # per-minute limits lift in seconds; a daily quota is skipped until it resets
                        route.down_until = time.time() + (min(max(wait, 5), 86400) if wait else 300)
                        if wait > 600:
                            log.info("%s is out of free quota for %.1f h", route.label, wait / 3600)
                        break
                    log.warning("%s failed (%s), retrying in %ss", route.label, type(e).__name__, delays[attempt])
                    self.on_status("retrying")
                    if self.cancelled.wait(delays[attempt]):
                        raise _Cancelled()
                except APIStatusError as e:  # bad key, unknown model, or a request this provider rejects
                    if (e.status_code == 400 and route.effort
                            and re.search(r"reasoning|thinking|effort", _error_message(e), re.I)):
                        log.info("%s doesn't take reasoning_effort=%s; sending without it", route.label, route.effort)
                        route.effort = None
                        continue
                    first_error = first_error or e
                    hard = e.status_code in (401, 403, 404)  # bad key, no access, no such model
                    wait = 86400 if e.status_code == 402 else 3600 if hard else 60  # 402: needs a paid plan
                    route.down_until = time.time() + wait
                    log.warning("%s rejected the request (%s): %s", route.label, e.status_code, _error_message(e)[:200])
                    break
            if i < len(order) - 1 and not offline:
                log.warning("%s unavailable; failing over to %s", route.label, order[i + 1].label)
                self.on_status("retrying")
        raise first_error or RuntimeError("no model available")

    def _guest_refusal(self, name: str) -> str | None:
        if self.guest and name == "more_tools":
            return "Not done: only the owner's voice can switch on more tools. Answer with what you have."
        if self.guest and name not in GUEST_TOOLS:
            return ("Not done: that needs the owner's voice (voice ID didn't match). Say so in one short sentence: if "
                    "they are the owner, they can say it again closer to the microphone. Keep helping with anything "
                    "general.")
        return None

    def _approval_refusal(self, name: str, args: dict) -> str | None:
        """New code (a learnt skill) is only added on the user's own clear yes, never on the model's say-so. Answering
        for the owner and calling someone only happen when their latest words ask for it."""
        if name in tools.WORKER_ONLY and self.allowed_tools is None:
            return "Not available here: use phone_task for anything on the phone (describe the whole goal)."
        if name == "phone_control" and str(args.get("action", "")).strip().lower() == "unlock":
            said, _ = self._request_text()
            said = re.sub(r"^\[[^\]]*\]\s*(?:\[[^\]]*\]\s*)?", "", said)
            if self.origin not in ("user", "follow_up") or not UNLOCK_CUE.search(said):
                return ("Not done: the phone is only unlocked when the owner asks for it themselves, by voice or typing "
                        "at the laptop, in their latest message. Tell them the phone is locked.")
            return None
        if name == "phone_task":  # (a word or two overheard, e.g. a name, isn't a request to go through the phone)
            said, before = self._request_text()
            said = re.sub(r"^\[[^\]]*\]\s*(?:\[[^\]]*\]\s*)?", "", said)
            if len(re.findall(r"\w+", said)) < 3 and not ACTION_CUES["phone_task"].search(str(before)):
                return ("Not done: those few words don't clearly ask for something on the phone. Ask the owner what "
                        "they'd like done, in one short sentence.")
        gate = None
        if name == "broker" and args.get("action") in ("place_order", "cancel_order"):
            gate = (TRADE_CUE, "routine", "Not done: real orders are placed or cancelled only when the owner asks for "
                    "it themselves in their latest message. Ask them.")
        elif name == "website" and args.get("action") in ("publish", "unpublish"):
            gate = (PUBLISH_CUE, "routine", "Not done: a website goes online or comes down only when the owner says "
                    "so in their latest message. Ask them.")
        elif name == "call_me" and args.get("action") in ("now", "later", None):
            gate = (CALL_CUE, "", "Not done: only ring the owner's phone when they ask for a call. Ask them.")
        elif name == "youtube_studio" and args.get("action") in ("upload_private", "autopilot_on"):
            gate = (UPLOAD_CUE, "routine", "Not done: a video goes to YouTube only when the owner asks for the upload "
                    "in their latest message. Ask them.")
        if gate:
            cue, never_from, refusal = gate
            said, _ = self._request_text()
            said = re.sub(r"^\[[^\]]*\]\s*(?:\[[^\]]*\]\s*)?", "", said)
            if self.origin in ("background", "guest", never_from):
                return refusal
            if self.origin != "routine" and not cue.search(said):
                return refusal
            return None
        if (name == "answer_for_me" and args.get("action") == "on") or name == "call_for_me":
            said, _ = self._request_text()
            said = re.sub(r"^\[[^\]]*\]\s*(?:\[[^\]]*\]\s*)?", "", said)
            cue = CALL_CUE if name == "call_for_me" else ANSWER_ON_CUE
            if self.origin in ("background", "guest") or not cue.search(said):
                return ("Not done: you only answer for the owner or call someone when they ask for it in their latest "
                        "message. Ask them if unsure.")
            return None
        if name != "skills" or args.get("action") != "approve":
            return None
        said, _ = self._request_text()
        said = re.sub(r"^\[[^\]]*\]\s*(?:\[[^\]]*\]\s*)?", "", said)  # the time stamp and origin tags
        if self.origin == "routine" or not APPROVE_CUE.search(said) or REFUSE_CUE.search(said):
            return ("Not done: a new skill is only added when the user clearly says yes to it in their latest "
                    "message. Ask them.")
        return None

    def _local_refusal(self, name: str, args: dict) -> str | None:
        """Guardrails for the small local model, which sometimes calls tools it wasn't given or wasn't asked for,
        or goes round in circles."""
        if not self.last_route.startswith("local:"):
            return None
        key = f"{name}:{json.dumps(args, sort_keys=True)}"
        self._local_calls.append(key)
        if len(self._local_calls) > LOCAL_MAX_TOOLS:
            return "No more tools for this request. Answer the user now with what you have, in one sentence."
        if self._local_calls.count(key) > 1:
            return "You already did exactly that. Use the result you have and answer the user now."
        if self.offered is not None and name not in self.offered:
            return f"{name} isn't available right now (no internet). Tell the user briefly."
        said, before = self._request_text()
        if name in ("remember", "forget"):
            if not (MEMORY_CUE if name == "remember" else FORGET_CUE).search(said):
                return (f"Not done: only {name} something when the user explicitly tells you to, or states a "
                        "lasting fact about themselves. Just answer the user.")
        elif name in ACTION_CUES and not ACTION_CUES[name].search(f"{said}\n{before}"):
            return ("Not done: the user didn't ask for that change, and you must never act unasked. "
                    "Just answer what they said.")
        return None

    def _request_text(self) -> tuple[str, str]:
        """The user's latest request, and what the assistant said just before it (a suggestion they may be
        answering with "yes")."""
        for i in range(len(self.messages) - 1, -1, -1):
            m = self.messages[i]
            if m.get("role") == "user" and isinstance(m.get("content"), str) \
                    and not m["content"].startswith("[an earlier screenshot"):
                before = next((p.get("content") or "" for p in reversed(self.messages[:i])
                               if p.get("role") == "assistant"), "")
                return m["content"], str(before)
        return "", ""

    def _tool_list(self, route: Route) -> list:
        base = self.local_tools if route.local and self.offline() else self.tools
        if self.allowed_tools is not None:  # a background worker: its tools are already a short list
            return base
        return self._pick_tools(base, 4 if route.name in ROUTE_BUDGET else EXTRA_TOOLS_MAX)

    def _recent_tools(self) -> set:
        """Tools used in the last few requests (so "do that again", "close it" or "show me the graph" a couple of
        questions later still work, without a more_tools round trip)."""
        users = [i for i, m in enumerate(self.messages) if m.get("role") == "user"
                 and isinstance(m.get("content"), str) and not m["content"].startswith("[an earlier screenshot")]
        start = users[-RECENT_REQUESTS] if len(users) >= RECENT_REQUESTS else 0
        return {c["function"]["name"] for m in self.messages[start:] for c in (m.get("tool_calls") or [])
                if isinstance(c, dict) and c.get("function")}

    def _pick_tools(self, base: list, extra_max: int = EXTRA_TOOLS_MAX) -> list:
        """The tools offered for this request: CORE_TOOLS, the ones its words (or the suggestion it answers) point
        to, recently used ones, ones switched on with more_tools, and more_tools itself for everything else."""
        names = {t["function"]["name"] for t in base}
        if self.guest:
            return [t for t in base if t["function"]["name"] in GUEST_TOOLS]
        said, before = self._request_text()
        said = re.sub(r"^\[[^\]]*\]\s*(?:\[[^\]]*\]\s*)?", "", said)
        want = (CORE_TOOLS | self._recent_tools() | {n for n, last in self._extra.items() if last >= self._request_no}
                ) & names
        idx = _tool_index()
        asked, prev = _stems(said), _stems(before[:400])
        scored = []
        for name in names - want:
            stems = idx["stems"].get(name, set())
            score = sum(idx["weight"].get(s, 0) for s in stems & asked) + len(idx["names"].get(name, set()) & asked)
            score += 0.5 * sum(idx["weight"].get(s, 0) for s in stems & prev)
            cue = ACTION_CUES.get(name)
            if cue and cue.search(said):
                score += 0.6
            if score >= 0.5:
                scored.append((score, name))
        want |= {n for _, n in sorted(scored, reverse=True)[:extra_max]}
        hidden = sorted(names - want)
        chosen = [t for t in base if t["function"]["name"] in want]
        if hidden:
            chosen.append({"type": "function", "function": {
                "name": "more_tools",
                "description": ("Switch on tools that aren't offered right now, then call them in your next step. "
                                "Not offered now: " + ", ".join(hidden) + "."),
                "parameters": {"type": "object", "properties": {
                    "names": {"type": "array", "items": {"type": "string"}, "description": "tool names"}},
                    "required": ["names"]}}})
        return chosen

    def _switch_on(self, names) -> str:
        if isinstance(names, str):
            names = [n.strip() for n in names.split(",")]
        known = {t["function"]["name"] for t in self.tools}
        names = [str(n).strip() for n in (names or []) if str(n).strip()]
        ok = [n for n in names if n in known]
        self._extra = {**self._extra, **{n: self._request_no + EXTRA_TOOLS_TURNS - 1 for n in ok}}
        bad = [n for n in names if n not in known]
        log.info("more tools switched on: %s", ", ".join(ok) or "none")
        return ((f"Switched on: {', '.join(ok)}. Call them now." if ok else "No tools switched on.")
                + (f" Unknown: {', '.join(bad)}." if bad else ""))

    def _send(self, route: Route):
        extra = {"reasoning_effort": route.effort} if route.effort else {}
        system = {"role": "system", "content": self.system_prompt(route)}
        tool_list = self._tool_list(route)
        messages = prepare_messages(self.messages, route)
        budget = LOCAL_BUDGET if route.local else ROUTE_BUDGET.get(route.name)
        max_tokens = 4096
        if budget:  # a small free tier (or the local model's context): send only as much history as fits
            room = budget - _tokens(system["content"]) - _tokens(json.dumps(tool_list, ensure_ascii=False))
            messages = _fit(messages, max(room, 800))
            if not route.local:
                max_tokens = 1024  # (Groq counts the answer's allowance against the per-minute limit too)
        return route.client.chat.completions.create(
            model=route.model, max_tokens=max_tokens, tools=tool_list, tool_choice="auto",
            messages=[system] + messages, **extra)

    def _send_hedged(self, route: Route, backups: list[Route]):
        """Ask `route`; if it is still thinking after HEDGE_AFTER seconds, also ask the first of `backups`, and
        return whichever answers first, as (route that answered, response). A backup that fails is rested and the
        next one asked at once, and one more is asked every HEDGE_AGAIN seconds while nobody answers (HEDGE_MAX at
        most), so a hung model can't hold the reply until its timeout. Raises the main route's error if all fail."""
        futures = {self._pool.submit(self._send, route): route}
        started = {route.label: time.time()}
        waiting = list(backups)[:HEDGE_MAX]
        ask_next_at = time.time() + HEDGE_AFTER
        errors: dict[str, Exception] = {}
        while futures:
            if self.cancelled.is_set():
                raise _Cancelled()
            done, _ = concurrent.futures.wait(futures, timeout=0.05,
                                              return_when=concurrent.futures.FIRST_COMPLETED)
            for f in done:
                r = futures.pop(f)
                try:
                    response = f.result()
                except Exception as e:
                    errors[r.label] = e
                    if r is not route:
                        _rest(r, e)
                        ask_next_at = time.time()
                    continue
                now = time.time()
                _note_speed(r, now - started[r.label])
                if r is not route and any(x is route for x in futures.values()):
                    _note_speed(route, now - started[route.label])  # (still thinking: at least this slow)
                return r, response
            main_running = any(r is route for r in futures.values())
            if waiting and main_running and time.time() >= ask_next_at:
                backup = waiting.pop(0)
                log.info("%s is slow; also asking %s", route.label, backup.label)
                started[backup.label] = time.time()
                futures[self._pool.submit(self._send, backup)] = backup
                ask_next_at = time.time() + HEDGE_AGAIN
        raise errors.get(route.label) or next(iter(errors.values()))

    def _compact(self):
        """Keep the context small: only the newest screenshot and the two newest phone screen lists stay (older
        lists are out of date: their refs change every time), and very old turns are dropped."""
        seen_image = False
        screens = 0
        for m in reversed(self.messages):
            if m.get("role") == "user" and isinstance(m.get("content"), list):
                if seen_image:
                    m["content"] = "[an earlier screenshot was here]"
                seen_image = True
            elif m.get("role") == "tool" and isinstance(m.get("content"), str) and PHONE_SCREEN in m["content"]:
                screens += 1
                if screens > 2:
                    done = m["content"].split(PHONE_SCREEN, 1)[0].removesuffix("Screen now:\n").rstrip()
                    m["content"] = (done + "\n\n" if done else "") + "[the phone's screen at that time was listed here]"
        if len(self.messages) > 70:
            turns = [i for i, m in enumerate(self.messages)
                     if m.get("role") == "user" and isinstance(m.get("content"), str)
                     and not m["content"].startswith("[an earlier screenshot")]
            cut = next((i for i in turns if len(self.messages) - i <= 50), None)
            if cut:
                del self.messages[:cut]


class _Cancelled(Exception):
    pass


def _status_error(e: APIStatusError, model: str) -> str:
    detail = _error_message(e)
    low = detail.lower()
    if e.status_code == 402:
        return "That AI provider wants a paid plan before it will answer. Remove its key from the .env file."
    if "api key" in low or "api_key" in low:
        return "My API key was rejected. Check JARVIS_API_KEY in the .env file."
    if "model" in low and ("not found" in low or "not supported" in low):
        return f"The model '{model}' wasn't found. Fix JARVIS_MODEL in .env."
    return f"The API returned an error {e.status_code}: {detail[:200] or 'unknown'}"


def _backups(later: list[Route], route: Route, needs_vision: bool) -> list[Route]:
    """Routes to ask as well if `route` is slow, best first: the ones that have answered quickest lately; among
    those not measured yet, other providers before other models on the same one. Never the local model (slower)
    or one whose few free requests are kept for real failures (Route.hedge)."""
    now = time.time()
    ok = [r for r in later if r.down_until <= now and not r.local and r.hedge and r.model != route.model
          and (r.vision or not needs_vision)]
    ok = [r for r in ok if r.client is not route.client] + [r for r in ok if r.client is route.client]
    return sorted(ok, key=lambda r: r.speed or UNMEASURED)  # (a stable sort: ties keep the order above)


def _note_speed(route: Route, seconds: float):
    """Keep a moving average of how long `route` takes to answer (one very slow answer counts as 30 s at most)."""
    seconds = min(seconds, 30.0)
    route.speed = round(seconds if not route.speed else 0.7 * route.speed + 0.3 * seconds, 3)


def _rest(route: Route, e: Exception):
    """Circuit breaker for a route that failed while asked as a backup (_call never sees that error)."""
    if isinstance(e, RateLimitError):
        wait = _quota_wait(e)
        secs = min(max(wait, 5), 86400) if wait else 60
    elif isinstance(e, InternalServerError):
        secs = 30
    elif isinstance(e, APIStatusError):  # 413: the request is too big for its free tier, and won't get smaller
        secs = 3600 if e.status_code in (401, 403, 404) else 300 if e.status_code == 413 else 60
    elif isinstance(e, APITimeoutError):
        secs = 300
    else:
        secs = 60
    route.down_until = max(route.down_until, time.time() + secs)
    log.info("%s (asked as a backup) failed (%s); resting it %d s", route.label, type(e).__name__, secs)


def _quota_wait(e: APIStatusError) -> float:
    """Seconds to skip a rate-limited model. A used-up Gemini free-tier daily quota ("...PerDay...") only comes
    back at midnight Pacific time, however soon its "retry in" says; otherwise trust the provider's hint."""
    text = str(getattr(e, "body", "") or "") + " " + _error_message(e)
    if "PerDay" in text:
        try:
            from zoneinfo import ZoneInfo
            now = _dt.datetime.now(ZoneInfo("America/Los_Angeles"))
        except Exception:
            now = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=-8)))
        reset = (now + _dt.timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
        return max((reset - now).total_seconds(), _retry_after(e))
    return _retry_after(e)


def _retry_after(e: APIStatusError) -> float:
    """Seconds until a rate limit lifts, from "Please retry in 14h27m22.09s" (Gemini) or a Retry-After header."""
    text = _error_message(e) + " " + str(getattr(e, "body", "") or "")
    m = re.search(r"(?:retry|try again) in\s+(?:(\d+)h)?\s*(?:(\d+)m(?!s))?\s*(?:([\d.]+)s)?", text, re.I)
    if m and any(m.groups()):
        h, mi, sec = (float(g) if g else 0.0 for g in m.groups())
        return h * 3600 + mi * 60 + sec
    try:
        return float(e.response.headers.get("retry-after", 0))
    except (AttributeError, TypeError, ValueError):
        return 0.0


def _error_message(e: APIStatusError) -> str:
    """Pull a human message out of an error body, which may be a dict or a list of dicts."""
    body = getattr(e, "body", None)
    if isinstance(body, list) and body:
        body = body[0]
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict):
            return err.get("message", "") or ""
        if isinstance(err, str):
            return err
    return str(getattr(e, "message", "") or "")


def _private_arg(key: str, value) -> bool:
    """A private tool's argument that may hold someone's words or name: typed text, or a phone tap by what the
    button says (a contact's name). Element refs like @e12 are kept, for debugging."""
    if key == "text":
        return True
    if key in ("ref", "refs"):
        items = value if isinstance(value, list) else [value]
        return not all(re.fullmatch(r"@e\d+", str(v).strip()) for v in items)
    return False


def _short(d: dict) -> str:
    s = ", ".join(f"{k}={v!r}" for k, v in (d or {}).items())
    return s if len(s) < 120 else s[:117] + "..."
