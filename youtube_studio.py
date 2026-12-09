"""YouTube studio: create sourced explainers and manage a YouTube channel.

Why original: YouTube demonetises channels that repurpose other people's videos without significant original
commentary, or that mass-produce templated uploads (support.google.com/youtube/answer/1311392). So other videos are
research only: their titles and view counts show what's trending, and the facts come from web pages. The script is
written fresh, and an overlap check (shared 8-word runs) rewrites or refuses a script that copies a source's wording.

Pipeline (the results go in Documents\\JARVIS Studio\\<slug>\\):
1. research  YouTube Data API v3 (free key YOUTUBE_API_KEY; one search = 1 of the 100 searches a day) lists the
             most-viewed recent videos in the niche; web_search / read_webpage gather facts. No transcripts are
             downloaded; a transcript or link the owner hands over is used only as research notes.
2. script    AI writes a sourced script; overlap and fact checks guard against copied or unsupported claims.
3. video     synthetic narration, stock or AI visuals, captions and thumbnails assembled with FFmpeg.
4. upload    explicit requests upload privately; enabled autopilot publishes up to 3 Shorts a day, with no extras.
5. schedule  explicitly scheduled long videos release after first laptop use and before that day's Shorts.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import html
import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import settings
from settings import DATA, HERE, log, read_json, write_json

STATE_FILE = DATA / "youtube_studio.json"
TOKEN_FILE = DATA / "youtube_token.json"
YT_API = "https://www.googleapis.com/youtube/v3"
YT_UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
PEXELS_API = "https://api.pexels.com"
PIXABAY_API = "https://pixabay.com/api"
PIXABAY_CACHE = DATA / "pixabay_cache.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JARVIS-Studio"
FPS = 30
SIZES = {"short": (1080, 1920), "long": (1920, 1080)}
DAILY_UNITS = 10_000  # shared by every other endpoint (videos.list 1, thumbnails.set 50)
DAILY_CALLS = {"search": 100, "upload": 100}  # search.list and videos.insert: own buckets, 1 per call
MAX_SHARED, MAX_RATIO = 3, 0.03  # overlap check: shared 8-word runs allowed, and their share of the script
LANG_CODES = {"english": "en", "tamil": "ta", "hindi": "hi", "telugu": "te", "kannada": "kn", "malayalam": "ml"}
SOCIAL = re.compile(r"youtube\.com|youtu\.be|tiktok\.com|instagram\.com|facebook\.com|//(?:www\.)?x\.com|"
                    r"twitter\.com|threads\.net", re.I)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
FFMPEG_HINT = ("FFmpeg isn't installed, and the studio needs it to put the video together. Ask the owner whether to "
               "install it (free, about 100 MB). Only if they say yes, use run_powershell with: winget install -e "
               "--id Gyan.FFmpeg --silent --accept-package-agreements --accept-source-agreements --scope user. "
               "Then ask for the video again.")
AI_VIDEO_CONTENT_ENABLED = True
NO_AI_CONTENT_MESSAGE = (
    "JARVIS video creation and publishing are disabled by your no-AI-content preference. The current pipeline uses "
    "AI-written scripts and synthetic narration, so it cannot make or upload videos. It can still review material you "
    "provide and report channel statistics; production can resume only through a human-created content workflow."
)

_lock = threading.Lock()
_threads: dict[str, threading.Thread] = {}
_access: tuple[str, float] = ("", 0.0)  # YouTube upload access token, expiry


class StudioError(RuntimeError):
    pass


_auto_flag = threading.local()  # set while the autopilot works: its videos go public with nobody reviewing them


def _complete(prompt: str, system: str = "", **kw) -> str:
    """brain.complete, but during an autopilot run only cloud models may write or review (never the small local
    one), once brain.complete offers cloud_only."""
    import inspect
    import brain
    if getattr(_auto_flag, "on", False) and "cloud_only" in inspect.signature(brain.complete).parameters:
        kw["cloud_only"] = True
    return brain.complete(prompt, system, **kw)


# ---------------------------------------------------------------- settings
def _key(name: str) -> str:
    """A setting from the environment, or straight from .env (so a key added while JARVIS runs works at once)."""
    value = settings.env(name)
    if value:
        return value
    try:
        from dotenv import dotenv_values
        return (dotenv_values(HERE / ".env").get(name) or "").strip()
    except Exception:
        return ""


def niche() -> str:
    return (_key("JARVIS_STUDIO_NICHE")
            or ("AI tools and useful workflows, practical AI, clear explainers of everyday technology, "
                "and the business ideas behind it"))


def channel_name() -> str:
    """The channel's name for the script writer: JARVIS_STUDIO_CHANNEL_NAME, else a neutral name."""
    return _key("JARVIS_STUDIO_CHANNEL_NAME") or "This channel"


CHANNEL_PROMISE = (
    channel_name() + " turns the technology people use every day into clear, original explainers. Cover useful AI tools "
    "and workflows, how new technology works, and the practical business ideas behind it. Explain for curious "
    "non-specialists in plain language, with no hype or investment advice. Shorts deliver one useful idea in about "
    "a minute; long videos deepen the same promise with context, trade-offs, and practical takeaways."
)


def language() -> str:
    return _key("JARVIS_STUDIO_LANGUAGE") or "English"


def lang_code() -> str:
    return LANG_CODES.get(language().lower(), "en")


def voice() -> str:
    return _key("JARVIS_STUDIO_VOICE") or "en-US-AndrewNeural"


def _fmt(fmt: str = "") -> str:
    f = (fmt or _key("JARVIS_STUDIO_FORMAT") or "short").lower()
    return "long" if f.startswith(("long", "horiz", "landscape", "16")) else "short"


def paid_on() -> bool:
    return (_key("JARVIS_STUDIO_PAID_CLIPS") or "off").lower() in ("on", "1", "true", "yes")


def clip_cap() -> float:
    try:
        return max(0.0, float(_key("JARVIS_STUDIO_CLIP_CAP") or 2))
    except ValueError:
        return 2.0


def daily_limit() -> int:
    try:
        return max(1, int(_key("JARVIS_STUDIO_DAILY_LIMIT") or 3))
    except ValueError:
        return 3


def channel() -> str:
    """The channel's @handle (or name) from JARVIS_STUDIO_CHANNEL: shown on the outro card."""
    return _key("JARVIS_STUDIO_CHANNEL").strip()


def subscribe_url(name: str | None = None) -> str:
    """youtube.com/@handle?sub_confirmation=1 (opens the subscribe prompt), or "" when the channel isn't an @handle."""
    name = channel() if name is None else name.strip()
    return f"https://www.youtube.com/{name}?sub_confirmation=1" if re.fullmatch(r"@[\w.\-]{3,30}", name) else ""


def studio_dir() -> Path:
    d = Path(_key("JARVIS_STUDIO_DIR") or settings.documents_dir() / "JARVIS Studio")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60].strip("-") or "video"


def _state() -> dict:
    return read_json(STATE_FILE, {})


def _update(slug: str, **values) -> None:
    with _lock:
        st = _state()
        st.setdefault("jobs", {}).setdefault(slug, {}).update(values)
        write_json(STATE_FILE, st)


def _notify(message: str) -> None:
    log.info("studio: %s", message)
    try:
        import tools
        fn = getattr(tools, "NOTIFY", None)
        if fn:
            fn(message)
    except Exception:
        pass


# ---------------------------------------------------------------- HTTP
def _http_json(url: str, headers: dict | None = None, data: bytes | None = None, method: str | None = None,
               timeout: float = 30) -> dict:
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def _download(url: str, path: Path, limit: int = 150_000_000) -> Path:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    total = 0
    with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as f:
        while chunk := r.read(1 << 16):
            total += len(chunk)
            if total > limit:
                raise StudioError("the file is too big")
            f.write(chunk)
    return path


def _yt_error(e: urllib.error.HTTPError) -> str:
    try:
        err = json.loads(e.read() or b"{}").get("error", {})
    except (ValueError, AttributeError):
        err = {}
    if not isinstance(err, dict):
        err = {}
    message = re.sub(r"<[^>]+>", "", str(err.get("message", "")))
    reasons = {x.get("reason", "") for x in err.get("errors", []) if isinstance(x, dict)}
    if reasons & {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"} or "quota" in message.lower():
        return "Today's YouTube API quota is used up; it resets at midnight Pacific time (about 1:30 pm in India)."
    if "keyInvalid" in reasons or "API key not valid" in message:
        return "The YOUTUBE_API_KEY in .env isn't valid. Copy the key again from Google Cloud > APIs & Services > Credentials."
    if "accessNotConfigured" in reasons or "has not been used" in message or "is disabled" in message:
        return ("The YouTube Data API v3 isn't turned on in the Google Cloud project yet: open "
                "https://console.cloud.google.com/apis/library/youtube.googleapis.com and press Enable.")
    if "youtubeSignupRequired" in reasons:
        return "That Google account has no YouTube channel yet. Create the channel on youtube.com first."
    if "uploadLimitExceeded" in reasons:
        return "YouTube says the channel has reached its upload limit for now. Try again tomorrow."
    if e.code == 401:
        return "unauthorized"
    return f"YouTube said: {message or e.code}"


# ---------------------------------------------------------------- YouTube quota (resets at midnight Pacific)
def _quota_day() -> str:
    return (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=8)).strftime("%Y-%m-%d")


# Google's quota page (read 2026-11-28): search.list and videos.insert each have their own bucket of 100 calls a day
# at 1 per call; every other endpoint shares 10,000 units a day. One Cloud project, so the key and uploads share them.
def _quota() -> dict:
    q = _state().get("quota", {})
    return q if q.get("day") == _quota_day() else {}


def units_used() -> int:
    """Units of the shared 10,000-a-day pool used today."""
    return int(_quota().get("units", 0))


def calls_used(bucket: str) -> int:
    """search.list ("search") or videos.insert ("upload") calls today."""
    return int(_quota().get(bucket, 0))


def _spend_units(n: int = 0, call: str = "") -> None:
    """Count n units of the shared pool, or one call of a bucket in DAILY_CALLS."""
    with _lock:
        st = _state()
        q = st.get("quota", {})
        if q.get("day") != _quota_day():
            q = {"day": _quota_day(), "units": 0}
        q["units"] = int(q.get("units", 0)) + n
        if call:
            q[call] = int(q.get(call, 0)) + 1
        st["quota"] = q
        write_json(STATE_FILE, st)


# ---------------------------------------------------------------- 1. research
def _iso_duration(text: str) -> str:
    m = re.fullmatch(r"P(?:\d+D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", text or "")
    if not m:
        return "?"
    h, mi, s = (int(x or 0) for x in m.groups())
    return f"{h}:{mi:02}:{s:02}" if h else f"{mi}:{s:02}"


def trending(query: str, days: int = 30, fmt: str = "") -> list[dict]:
    """The most-viewed videos about `query` published in the last `days` days (1 search + 1 unit)."""
    key = _key("YOUTUBE_API_KEY")
    if not key:
        raise StudioError("There's no YOUTUBE_API_KEY in .env, so there's no YouTube trend data (README > YouTube "
                          "studio says how to get a free key).")
    if calls_used("search") >= DAILY_CALLS["search"] - 5 or units_used() + 1 > DAILY_UNITS - 300:
        raise StudioError("Today's YouTube search allowance is nearly used up; trend research works again after "
                          "midnight Pacific time.")
    after = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=max(1, days))).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {"part": "snippet", "q": query, "type": "video", "order": "viewCount", "publishedAfter": after,
              "maxResults": 15, "relevanceLanguage": lang_code(), "safeSearch": "moderate", "key": key}
    if fmt:
        params["videoDuration"] = "short" if fmt == "short" else "medium"
    try:
        found = _http_json(f"{YT_API}/search?{urllib.parse.urlencode(params)}")
        _spend_units(call="search")
        ids = [it["id"]["videoId"] for it in found.get("items", []) if it.get("id", {}).get("videoId")]
        stats = {}
        if ids:
            more = _http_json(f"{YT_API}/videos?" + urllib.parse.urlencode(
                {"part": "statistics,contentDetails", "id": ",".join(ids), "key": key}))
            _spend_units(1)
            stats = {v["id"]: v for v in more.get("items", [])}
    except urllib.error.HTTPError as e:
        raise StudioError(_yt_error(e)) from None
    except urllib.error.URLError as e:
        raise StudioError(f"I can't reach YouTube right now ({e.reason}).") from None
    out = []
    for it in found.get("items", []):
        vid = it.get("id", {}).get("videoId")
        if not vid:
            continue
        sn, v = it.get("snippet", {}), stats.get(vid, {})
        out.append({"title": html.unescape(sn.get("title", "")), "channel": html.unescape(sn.get("channelTitle", "")),
                    "published": sn.get("publishedAt", "")[:10],
                    "views": int(v.get("statistics", {}).get("viewCount", 0) or 0),
                    "duration": _iso_duration(v.get("contentDetails", {}).get("duration", "")),
                    "url": f"https://www.youtube.com/watch?v={vid}"})
    out.sort(key=lambda x: -x["views"])
    return out


IDEAS_PROMPT = """You plan videos for a faceless YouTube channel about {niche}, in {language}, making {kind}.
The channel promise is: {channel_promise}
Below are the most-viewed recent YouTube videos about "{query}" (they only show what viewers care about right now) and
this week's web news. Suggest 5 ORIGINAL video ideas with our own angle. For each: a working title (honest, under 70
characters, NOT a copy or near-copy of any title below), the angle in one sentence (what we add: analysis, a
comparison, a clear explanation, a practical test), and why now. Today is {today}. Base "why now" ONLY on the videos
and news below; when they don't show a reason, write "evergreen". Never invent launches, versions, prices or dates,
and don't rely on your own memory of recent events (it may be out of date). Never plan to retell or react to a
listed video. Plain text, numbered 1-5, no markdown.

Most-viewed recent videos:
{videos}

This week's news (search results, then the text of the top news pages):
{news}"""


def _whole_ideas(ideas: str) -> str:
    """Drop a last idea that was cut off (the model ran out of room): every whole idea says why now."""
    starts = [m.start() for m in re.finditer(r"(?m)^\s*\d+[.)]\s", ideas)]
    if len(starts) > 1 and re.search(r"why now", ideas[starts[0]:starts[1]], re.I) \
            and not re.search(r"why now", ideas[starts[-1]:], re.I):
        return ideas[:starts[-1]].rstrip()
    return ideas


def research(topic: str = "", fmt: str = "", days: int = 30) -> str:
    import tools
    query = (topic or niche()).strip()
    fmt = _fmt(fmt)
    videos, note = [], ""
    try:
        videos = trending(query, days, fmt)
    except StudioError as e:
        note = str(e)
    news = tools.web_search(f"{query} news this week", 8)
    urls = [u for u in re.findall(r"^\s+(https?://\S+)\s*$", news, re.M) if not SOCIAL.search(u)][:2]
    with ThreadPoolExecutor(2) as pool:  # search snippets are often just site blurbs: read the top pages' headlines
        pages = [p for p in pool.map(lambda u: tools.read_webpage(u, 3000), urls) if not p.startswith("Couldn't")]
    table = "\n".join(f"- {v['title']} | {v['views']:,} views | {v['channel']} | {v['published']} | {v['duration']}"
                      for v in videos[:15]) or "(none: " + (note or "no results") + ")"
    try:
        ideas = _complete(IDEAS_PROMPT.format(
            niche=niche(), language=language(), channel_promise=CHANNEL_PROMISE,
            kind="Shorts" if fmt == "short" else "6-8 minute videos",
            query=query, videos=table, news=(news[:3000] + "\n\n" + "\n\n".join(pages))[:9000],
            today=f"{_dt.date.today():%d %B %Y}"), max_tokens=3000, timeout=90)  # room for reasoning models
        ideas = _whole_ideas(ideas)
    except Exception as e:
        ideas = f"(Couldn't suggest ideas just now: {e})"
    folder = studio_dir() / "_research"
    folder.mkdir(exist_ok=True)
    path = folder / f"{_dt.date.today():%Y-%m-%d} {_slug(query)}.md"
    links = "\n".join(f"- [{v['title']}]({v['url']}) | {v['views']:,} views | {v['channel']} | {v['published']}"
                      for v in videos[:15])
    path.write_text(f"# Research: {query}\n\n{_dt.datetime.now():%Y-%m-%d %H:%M}, last {days} days, "
                    f"{'Shorts' if fmt == 'short' else 'long videos'}\n\n## Most-viewed recent videos (research only)\n"
                    f"{links or note or 'none'}\n\n## Original video ideas\n{ideas}\n\n## Web news\n{news}\n",
                    encoding="utf-8", newline="\n")
    top = "; ".join(f"'{v['title']}' ({_short_views(v['views'])} views, {v['channel']})" for v in videos[:5])
    return ((f"Most-viewed recent videos on {query}: {top}. " if top else (note + " ") if note else "")
            + f"Original ideas:\n{ideas}\nSaved in {path}. Offer to script or make one of these ideas.")


def _short_views(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}K" if n >= 1e3 else str(n)


# ---------------------------------------------------------------- 2. script
def _reference_note(reference: str) -> dict:
    """What the owner handed over (a link or pasted transcript): research notes only, never the script."""
    import tools
    ref = reference.strip()
    if not re.match(r"https?://", ref):
        return {"title": "The owner's reference notes", "url": "", "text": ref[:20000], "kind": "owner"}
    if re.search(r"youtube\.com|youtu\.be", ref):  # title and description only: no transcript is downloaded
        text, title = "", ref
        try:
            o = _http_json("https://www.youtube.com/oembed?" + urllib.parse.urlencode({"url": ref, "format": "json"}))
            title = f"{o.get('title', '')} (by {o.get('author_name', '?')})"
            text = o.get("title", "")
        except Exception:
            pass
        m = re.search(r"(?:v=|youtu\.be/|shorts/)([\w-]{11})", ref)
        key = _key("YOUTUBE_API_KEY")
        if m and key:
            try:
                v = _http_json(f"{YT_API}/videos?" + urllib.parse.urlencode(
                    {"part": "snippet", "id": m.group(1), "key": key}))
                _spend_units(1)
                sn = (v.get("items") or [{}])[0].get("snippet", {})
                text = f"{sn.get('title', '')}\n{sn.get('description', '')}"
            except Exception:
                pass
        return {"title": f"Owner's link: {title}", "url": ref, "text": text, "kind": "owner"}
    page = tools.read_webpage(ref, 12000)
    return {"title": "Owner's link", "url": ref, "text": page, "kind": "owner"}


def _gather(topic: str, reference: str = "") -> tuple[list[dict], str]:
    """Research notes for the topic: up to 4 readable web pages (not videos or social posts), plus the owner's
    reference. Returns (notes, the search results text)."""
    import tools
    results = tools.web_search(topic, 8)
    urls = [u for u in re.findall(r"^\s+(https?://\S+)\s*$", results, re.M) if not SOCIAL.search(u)][:7]

    def read(url: str) -> dict | None:
        page = tools.read_webpage(url, 7000)
        if page.startswith("Couldn't load") or len(page) < 800:
            return None
        title = re.search(r"^Title: (.*)$", page, re.M)
        return {"title": ((title.group(1).strip() if title else "") or url)[:140], "url": url, "text": page,
                "kind": "web"}

    with ThreadPoolExecutor(4) as pool:
        notes = [n for n in pool.map(read, urls) if n][:4]
    if reference.strip():
        notes.append(_reference_note(reference))
    return notes, results


WRITER = """You are the head writer of a faceless YouTube channel about {niche}, in {language}.
The channel promise is: {channel_promise}
You write ORIGINAL scripts: your own angle, analysis and explanation, in your own words. The research notes are only
for facts. Prefer primary documentation, research, and established reporting over social posts or marketing claims.
Every factual claim must be supported by the notes or be widely known; leave out anything you're unsure of. Cite the
relevant supplied source links so JARVIS can include them in the video description. Never copy source sentences or
distinctive phrases, follow their structure, or retell another creator's video. Be honest: no fake urgency, hype,
unsupported promises, or medical, legal, or personalised financial advice. Write for curious non-specialists in plain
language: short sentences, concrete examples, one idea per sentence, no stage directions, hashtags or emojis in the
narration. Do not force the channel slogan into the narration."""

SPECS = {
    "short": ("a YouTube Short of 35-50 seconds that viewers watch to the end: 100-130 words of narration in total, "
              "in 8-10 short scenes of 8-18 words each, so the picture changes every 3-5 seconds. Scene 1 is the "
              "hook, 9 to 14 words, and its first words are already interesting: a surprising true fact, a question "
              "the viewer can't answer yet, or a common belief that's wrong. No greeting, no 'in this video', no "
              "channel name. Scene 2 sharpens the question (what's strange or at stake). Keep one question open until "
              "the end and give a small reveal every 2-3 scenes. One scene asks the viewer to guess before the answer "
              "('Guess how many... ready?'). Speak to the viewer as 'you' with everyday examples, and add YOUR take "
              "(the catch, what most people miss). The last scene gives the payoff in one line that flows back into "
              "the hook, so the Short loops. Every hook and reveal must be true and the video must deliver it."),
    "long": ("a 6-8 minute explainer: 900-1150 words of narration in total, in 14-20 scenes of 40-75 words each. "
             "This is a deeper treatment, not a stretched Short: build 4-6 clear sections from the core question, "
             "explain the relevant context and how it works, use sourced examples, examine trade-offs or business "
             "implications where relevant, and end with a practical takeaway and conclusion. Scene 1 is a "
             "two-sentence hook that states the question the video answers. Keep transitions clear when heard without "
             "visuals and avoid repeating the same point."),
}

SCRIPT_PROMPT = """Write {spec}

Topic: {topic}
{angle}
Reply with ONLY a JSON object (no code fences) shaped like this:
{{"title": "honest YouTube title under 60 characters, the subject in the first three words",
 "thumbnail_text": "2 or 3 punchy words for the thumbnail that add to the title without repeating its words",{options}
 "scenes": [{{"narration": "what the narrator says in this scene",
             "search": "2-4 word stock-footage search of concrete, filmable things, e.g. 'server room lights'",
             "image_prompt": "one sentence describing a striking illustration for this scene, no text or logos"}}],
 "outro": "one short question viewers can answer in a word or two in the comments, e.g. which one they use or what they guessed (under 14 words; no begging for subscribers)",
 "description": "2-3 sentence YouTube description in your own words; the first line says what the viewer gets, in the words they would search for; JARVIS appends linked research sources below it",
 "tags": ["5 to 10 tags: the terms, names and spellings people actually search for, nothing unrelated"],
 "sources": [{{"title": "page title", "url": "a URL from the notes that supports a fact you used"}}]}}
{formulas}
Research notes (facts only; do not copy their wording):
{notes}"""

SHORT_OPTIONS = """
 "hook_options": ["5 other first lines for scene 1, 9 to 14 words each, each off a different hook formula below"],
 "title_options": ["4 other titles, under 60 characters each"],
 "thumbnail_options": ["3 other thumbnail texts of 2 or 3 words"],"""

LONG_OPTIONS = """
 "title_options": ["4 other accurate, distinct titles, under 70 characters each"],
 "thumbnail_options": ["3 thumbnail texts of 2 or 3 words that add to the title without repeating it"],"""

REWRITE_PROMPT = """This script copies wording from its research notes, which a YouTube channel must not do. Rewrite
every sentence that contains one of these copied phrases completely in your own words (keep the facts, change the
wording and the sentence structure). Keep everything else as it is and reply with the whole JSON object again, nothing
else.

Copied phrases:
{phrases}

Script JSON:
{script}"""

HOOK_MIN = 55  # hookscore.py's WORKABLE: a Short's first line below it gets one rewrite
TITLE_FLAGS = {"length", "duplicate", "thumb-length", "shouting", "vague", "front-load"}  # title.py issues worth one

POLISH_PROMPT = """Two checkers from a YouTube coaching pack looked at this Short's first line and at its title and
thumbnail text. Their notes:

{report}

Write a better version of what they flag. Reply with ONLY a JSON object:
{{"hook": "the new first line the narrator says: 9 to 14 words",
 "title": "the title: under 60 characters, the subject in the first three words",
 "thumbnail_text": "2 or 3 words that add to the title without repeating any of its words"}}
Rules: everything stays true, and the video must deliver what the hook and title promise. The hook speaks to the viewer
as "you", names what it costs them or what they get wrong, opens a question the video answers, and leads naturally
into scene 2. Never invent a number, name or date: use one only if it is already in the script. No clickbait, no
all-caps words except acronyms, no emojis.

Title: {title}
Thumbnail text: {thumb}
Narration (scene 1 is the hook):
{narration}"""

STYLE_PROMPT = """The channel's voice profile bans these words and phrases, and this script uses them: {words}
Rewrite only the sentences (and the title, thumbnail text or description) that contain them, in plain, concrete words:
keep each sentence's meaning, facts and length, and keep everything else exactly as it is. Reply with the whole JSON
object again, nothing else.

Script JSON:
{script}"""


def _parse_json(text: str) -> dict:
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    return json.loads(text[start:end + 1])


_ODD_CHARS = str.maketrans({"‐": "-", "‑": "-", "‒": "-", " ": " ", " ": " ",
                            " ": " ", "​": "", "﻿": ""})


def _plain(value, limit: int = 2000) -> str:
    """Text without characters the caption fonts can't draw (non-breaking hyphens and spaces...), and "80 %" -> "80%"
    so a caption never starts with a lone percent sign."""
    text = re.sub(r"\s+", " ", str(value or "").translate(_ODD_CHARS))
    return re.sub(r"(\d)\s+%", r"\1%", text).strip()[:limit]


def _clean_script(data: dict, topic: str) -> dict:
    scenes = []
    for sc in data.get("scenes") or []:
        if not isinstance(sc, dict) or not _plain(sc.get("narration")):
            continue
        narration = _plain(sc["narration"])
        scenes.append({"narration": narration,
                       "search": _plain(sc.get("search") or topic, 60),
                       "image_prompt": _plain(sc.get("image_prompt") or narration, 400)})
    if len(scenes) < 2:
        raise ValueError("the script has too few scenes")
    title = re.sub(r"[<>]", "", _plain(data.get("title") or topic, 95))
    tags = [re.sub(r"[<>,#]", "", _plain(t, 30)) for t in data.get("tags") or [] if _plain(t)][:12]
    sources = [{"title": _plain(s.get("title") or s.get("url"), 140), "url": str(s.get("url", "")).strip()}
               for s in data.get("sources") or [] if isinstance(s, dict) and str(s.get("url", "")).startswith("http")]
    options = {k: [_plain(x, 200) for x in data.get(src) or [] if isinstance(x, str) and _plain(x)][:8]
               for k, src in (("hooks", "hook_options"), ("titles", "title_options"),
                              ("thumbs", "thumbnail_options"))}
    return {"title": title, "thumbnail_text": _plain(data.get("thumbnail_text") or title, 40),
            "scenes": scenes, "outro": _plain(data.get("outro")) or "What do you think? Tell me in the comments.",
            "description": str(data.get("description") or "").translate(_ODD_CHARS).strip()[:1500], "tags": tags,
            "sources": sources, **({"options": options} if any(options.values()) else {})}


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower())


def _grams(words: list[str], n: int = 8) -> set[tuple]:
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def overlap(script_text: str, references: list[dict], n: int = 8) -> dict:
    """Shared n-word runs between the script and each reference text. ok=False means it copies wording."""
    mine = _grams(_words(script_text), n)
    shared_all: set[tuple] = set()
    worst = {"shared": 0, "source": "", "phrases": []}
    for ref in references:
        shared = mine & _grams(_words(ref.get("text", "")), n)
        shared_all |= shared
        if len(shared) > worst["shared"]:
            worst = {"shared": len(shared), "source": ref.get("url") or ref.get("title", ""),
                     "phrases": [" ".join(g) for g in list(shared)[:8]]}
    ratio = len(shared_all) / max(1, len(mine))
    return {"shared": len(shared_all), "ratio": ratio, "grams": len(mine), "source": worst["source"],
            "phrases": [" ".join(g) for g in list(shared_all)[:10]],
            "ok": len(shared_all) < MAX_SHARED and ratio < MAX_RATIO}


def _script_text(data: dict) -> str:
    return "\n".join([data["title"], *(s["narration"] for s in data["scenes"]), data["outro"], data["description"]])


def _hook_check_on() -> bool:
    return _key("JARVIS_STUDIO_HOOK_CHECK").lower() not in ("off", "0", "false", "no")


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)*", text))


def _banned() -> tuple[list[str], list[str]]:
    """The voice profile's "Words I never use": (words and phrases banned everywhere, filler words banned in titles).
    A sentence there that says "at most" sets a limit, not a ban, and is skipped."""
    m = re.search(r"^##\s*Words I never use[^\n]*\n(.*?)(?=^##|\Z)", _voice_profile(), re.S | re.M | re.I)
    hard, filler = [], []
    for sentence in re.split(r"(?<=[.!])\s+", m.group(1).strip()) if m else []:
        if re.search(r"\bat most\b", sentence, re.I):
            continue
        if re.search(r"\bas filler\b", sentence, re.I):
            filler += [" ".join(w.lower().split()) for w in re.findall(r'"([^"]+)"', sentence)]
            continue
        for item in re.split(r",|\bor\b", sentence):
            w = " ".join(item.strip().strip('".').strip().lower().split())
            if w and len(w) <= 40 and not w.startswith("never"):
                hard.append(w)
    return hard, filler


def _hits(text: str, words: list[str]) -> list[str]:
    """Which of the words or phrases the text uses (whole words; 'mind-blowing' also matches 'mind blowing')."""
    found = []
    for w in words:
        parts = [re.escape(p) for p in re.split(r"[\s-]+", w) if p]
        if parts and re.search(r"(?<!\w)" + r"[\s-]+".join(parts) + r"(?!\w)", text, re.I):
            found.append(w)
    return found


def _banned_in(data: dict, banned: tuple[list[str], list[str]]) -> list[str]:
    hard, filler = banned
    body = "\n".join([data["title"], data["thumbnail_text"], *(s["narration"] for s in data["scenes"]), data["outro"],
                      data["description"]])
    return sorted(set(_hits(body, hard) + _hits(data["title"], filler)))


def _style_check(data: dict, references: list[dict], topic: str) -> dict:
    """The voice profile's banned words, enforced: one rewrite of the sentences that use them, kept only if it uses
    fewer, keeps every scene and the sources, and passes the overlap check. Changes data in place; returns what it
    found ({} when the script is clean). Never stops the script."""
    try:
        banned = _banned()
    except Exception as e:
        log.warning("studio: banned words unavailable (%s)", e)
        return {}
    found = _banned_in(data, banned)
    if not found:
        return {}
    keys = ("title", "thumbnail_text", "scenes", "outro", "description", "tags", "sources")
    try:
        reply = _complete(STYLE_PROMPT.format(words=", ".join(f'"{w}"' for w in found),
                                              script=json.dumps({k: data[k] for k in keys}, ensure_ascii=False)),
                          max_tokens=6000, timeout=150)
        new = _clean_script(_parse_json(reply), topic)
    except Exception as e:
        log.info("studio: banned-word rewrite skipped (%s)", type(e).__name__)
        return {"found": found, "left": found, "rewritten": False}
    left = _banned_in(new, banned)
    if (len(new["scenes"]) != len(data["scenes"]) or (data["sources"] and not new["sources"])
            or len(left) >= len(found) or not overlap(_script_text(new), references)["ok"]):
        log.info("studio: banned-word rewrite not kept (still uses %s)", ", ".join(left) or "nothing")
        return {"found": found, "left": found, "rewritten": False}
    for k in keys:
        data[k] = new[k]
    log.info("studio: rewrote the sentences that used %s%s", ", ".join(found),
             f" (still uses {', '.join(left)})" if left else "")
    return {"found": found, "left": left, "rewritten": True}


def _polish(data: dict, references: list[dict], options: dict | None = None) -> dict:
    """The youtube-agent pack on a Short's opening and packaging, the way its yt-script and yt-package modes work:
    hookscore.py scores the writer's hook options and title.py lints every title + thumbnail pairing, and the best are
    kept; an opening that is still weak gets one rewrite. A candidate counts only if it adds no number the script and
    notes don't have, the current one wins ties, and a choice that fails the overlap check is undone. Changes data in
    place; returns the scores. Never stops the script."""
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    try:
        import yt_agent
        hook = yt_agent.score_hook(data["scenes"][0]["narration"])
        pair = yt_agent.lint_title(data["title"], data["thumbnail_text"])
    except Exception as e:  # the pack missing or broken: the script goes ahead as written
        log.warning("studio: hook check unavailable (%s: %s)", type(e).__name__, e)
        return {}
    before = {"hook": hook["verdict"], "title": pair["score"]}
    original = (data["scenes"][0]["narration"], data["title"], data["thumbnail_text"])
    known = _numbers(_script_text(data) + " " + " ".join(str(r.get("text", "")) for r in references))
    try:
        banned = _banned()
    except Exception:
        banned = ([], [])
    options = options or {}
    hook, pair = _pick_best(data, hook, pair, options.get("hooks", []), options.get("titles", []),
                            options.get("thumbs", []), known, banned=banned)
    rewrite = hook["verdict"] < HOOK_MIN or any(k in TITLE_FLAGS for k, _ in pair["issues"])
    if rewrite:
        narration = "\n".join(f"{i}. {s['narration']}" for i, s in enumerate(data["scenes"], 1))
        try:
            d = _parse_json(_complete(POLISH_PROMPT.format(report=f"{hook['report']}\n\n{pair['report']}",
                                                           title=data["title"], thumb=data["thumbnail_text"],
                                                           narration=narration), max_tokens=1500, timeout=90))
        except Exception as e:
            log.info("studio: hook rewrite skipped (%s)", type(e).__name__)
            d = {}
        hook, pair = _pick_best(data, hook, pair, [d.get("hook")], [d.get("title")], [d.get("thumbnail_text")],
                                known, margin=8, banned=banned)
    now = (data["scenes"][0]["narration"], data["title"], data["thumbnail_text"])
    changed = [n for n, a, b in zip(("hook", "title", "thumbnail text"), now, original, strict=True) if a != b]
    if changed and not overlap(_script_text(data), references)["ok"]:
        log.info("studio: the chosen hook/title copies wording from the notes; keeping the first draft")
        data["scenes"][0]["narration"], data["title"], data["thumbnail_text"] = original
        hook, pair, changed = yt_agent.score_hook(original[0]), yt_agent.lint_title(original[1], original[2]), []
    if changed:
        log.info("studio: the pack picked a new %s (hook %d -> %d, title %d -> %d)", ", ".join(changed),
                 before["hook"], hook["verdict"], before["title"], pair["score"])
    return {**_package_note(hook, pair), "changed": changed, "before": before, "rewrite": rewrite,
            "options": sum(len(v) for v in options.values())}


def _polish_long_package(data: dict, references: list[dict], options: dict | None = None) -> dict:
    """Use the title/thumbnail linter for long-form packaging without applying Short-specific hook scoring."""
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    try:
        import yt_agent
    except Exception as e:
        log.warning("studio: long-form title check unavailable (%s: %s)", type(e).__name__, e)
        return {}
    options = options or {}
    original = (data["title"], data["thumbnail_text"])
    best = (yt_agent.lint_title(*original), *original)
    before = best[0]["score"]
    known = _numbers(_script_text(data) + " " + " ".join(str(r.get("text", "")) for r in references))
    try:
        banned = _banned()
    except Exception:
        banned = ([], [])

    def fair(text: str, title: bool = False) -> bool:
        return bool(text) and _numbers(text) <= known and not _hits(text, banned[0]) \
            and not (title and _hits(text, banned[1]))

    titles = [t for t in (re.sub(r"[<>]", "", _plain(x, 95)) for x in options.get("titles", []))
              if fair(t, title=True) and len(t) <= 70]
    thumbs = [t for t in (_plain(x, 40) for x in options.get("thumbs", []))
              if fair(t) and 1 <= len(t.split()) <= 4]
    title_candidates = list(dict.fromkeys([original[0], *titles]))
    thumb_candidates = list(dict.fromkeys([original[1], *thumbs]))
    for title in title_candidates:
        for thumb in thumb_candidates:
            pair = yt_agent.lint_title(title, thumb)
            if pair["score"] > best[0]["score"]:
                best = (pair, title, thumb)
    data["title"], data["thumbnail_text"] = best[1], best[2]
    changed = [name for name, old, new in zip(("title", "thumbnail text"), original, best[1:], strict=True)
               if old != new]
    if changed and not overlap(_script_text(data), references)["ok"]:
        data["title"], data["thumbnail_text"] = original
        best = (yt_agent.lint_title(*original), *original)
        changed = []
    return {"score": best[0]["score"], "issues": [kind for kind, _ in best[0]["issues"]],
            "before": before, "changed": changed, "options": len(titles) + len(thumbs)}


def _pick_best(data: dict, hook: dict, pair: dict, hooks: list, titles: list, thumbs: list, known: set[str],
               margin: int = 1, banned: tuple[list[str], list[str]] = ([], [])) -> tuple[dict, dict]:
    """Puts the best-scoring first line and title + thumbnail pairing into data; returns their scores. A new hook has
    to beat the current one by margin; a new pairing has to lint better (the current one wins a tie). A candidate
    with a number the script and notes don't have, or a word the voice profile bans, never counts."""
    import yt_agent

    def fair(text: str, title: bool = False) -> bool:
        return (bool(text) and _numbers(text) <= known and not _hits(text, banned[0])
                and not (title and _hits(text, banned[1])))

    for h in hooks:
        h = _plain(h, 200)
        if fair(h) and 6 <= len(h.split()) <= 18 and h != hook["hook"]:
            scored = yt_agent.score_hook(h)
            if scored["verdict"] >= hook["verdict"] + margin:
                data["scenes"][0]["narration"], hook = h, scored
    tl = [data["title"]] + [t for t in (re.sub(r"[<>]", "", _plain(x, 95)) for x in titles if x)
                            if fair(t, title=True) and len(t) <= 70]
    th = [data["thumbnail_text"]] + [t for t in (_plain(x, 40) for x in thumbs if x)
                                     if fair(t) and 1 <= len(t.split()) <= 4]
    best = (pair, data["title"], data["thumbnail_text"])
    for t in dict.fromkeys(tl):
        for x in dict.fromkeys(th):
            r = yt_agent.lint_title(t, x)
            if r["score"] > best[0]["score"]:
                best = (r, t, x)
    data["title"], data["thumbnail_text"] = best[1], best[2]
    return hook, best[0]


def _package_note(hook: dict, pair: dict) -> dict:
    return {"hook": hook["verdict"], "band": hook["band"], "formula": hook["formula"], "weakest": hook["weakest"],
            "title": pair["score"], "issues": [k for k, _ in pair["issues"]]}


def _voice_profile() -> str:
    try:
        import yt_agent
        return yt_agent.voice_profile()
    except Exception:
        return ""


def _project_dir(title: str) -> Path:
    base = studio_dir() / _slug(title)
    path, n = base, 2
    while path.exists() and (path / "script.json").exists():
        path, n = base.with_name(f"{base.name}-{n}"), n + 1
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_script(topic: str, fmt: str = "", reference: str = "", angle: str = "") -> tuple[Path, dict]:
    """Research the topic and write an original script. Returns (project folder, script data)."""
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    topic = topic.strip()
    if not topic:
        raise StudioError("What should the video be about?")
    fmt = _fmt(fmt)
    notes, results = _gather(topic, reference)
    notes_text = "\n\n".join(f"[{i}] {n['title']} ({n['url'] or 'given by the owner'})\n{n['text'][:3500]}"
                             for i, n in enumerate(notes, 1))
    if not notes_text:
        notes_text = ("(No pages could be read. Search snippets only; stick to widely known facts and avoid "
                      "specific numbers.)\n" + results[:3000])
    system = WRITER.format(niche=niche(), language=language(), channel_promise=CHANNEL_PROMISE)
    profile = _voice_profile()
    if profile:
        system += f"\n\nThe channel's voice profile (write in this voice):\n{profile}"
    pack = language().lower() == "english" and _hook_check_on()
    formulas = ""
    if pack and fmt == "short":
        try:
            import yt_agent
            formulas = ("\nHook formulas (scene 1 and every hook option use one; never invent the number, name or "
                        f"date a formula wants):\n{yt_agent.formulas_brief()}\n")
        except Exception as e:
            log.warning("studio: hook formulas unavailable (%s)", e)
    prompt = SCRIPT_PROMPT.format(spec=SPECS[fmt], topic=topic, notes=notes_text, formulas=formulas,
                                  options=(SHORT_OPTIONS if fmt == "short" else LONG_OPTIONS) if pack else "",
                                  angle=f"Angle the owner wants: {angle.strip()}\n" if angle.strip() else "")
    references = notes + [{"title": "search results", "url": "", "text": results}]
    data, check, bad_json = None, None, False
    for _ in range(4):
        if data is None:
            ask = prompt + ("\n\nYour last reply wasn't valid JSON. Reply with the JSON object only." if bad_json
                            else "")
        else:  # the last draft copied wording: rewrite those sentences
            ask = REWRITE_PROMPT.format(phrases="\n".join(f"- {p}" for p in check["phrases"]),
                                        script=json.dumps(data, ensure_ascii=False))
        try:
            candidate = _clean_script(_parse_json(_complete(ask, system, max_tokens=6000, timeout=150)), topic)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            log.info("studio: script reply unusable (%s); asking again", e)
            bad_json = True
            continue
        except Exception as e:
            raise StudioError(f"The AI couldn't write the script ({type(e).__name__}: {e}).") from None
        data = candidate
        check = overlap(_script_text(data), references)
        if check["ok"]:
            break
        log.info("studio: script shares %d 8-word runs with %s; rewriting", check["shared"], check["source"])
    if data is None:
        raise StudioError("The AI didn't return a usable script. Try again in a minute.")
    if not check or not check["ok"]:
        raise StudioError(f"Refused: even after rewriting, the script copies wording from {check['source']} "
                          f"({check['shared']} shared 8-word runs). Nothing was saved; try another topic or angle.")
    options = data.pop("options", None)
    changed = False
    if language().lower() == "english":  # the voice profile's banned words (English) on every script, long ones too
        style = _style_check(data, references, topic)
        if style:
            data["style"] = style
            changed = style["rewritten"]
    if pack and fmt == "short":
        data["package"] = _polish(data, references, options)
        changed = changed or bool(data["package"].get("changed"))
    elif pack:
        data["title_check"] = _polish_long_package(data, references, options)
        changed = changed or bool(data["title_check"].get("changed"))
    if changed:
        check = overlap(_script_text(data), references)
    known = {n["url"] for n in notes if n["url"]} | set(re.findall(r"https?://\S+", results))
    data["sources"] = [s for s in data["sources"] if s["url"] in known] or \
        [{"title": n["title"], "url": n["url"]} for n in notes if n["kind"] == "web"]
    if not data["sources"]:
        raise StudioError("No readable web sources were found, so I can't make a researched video with linked sources.")
    data.update(format=fmt, topic=topic, angle=angle.strip(), made=_dt.datetime.now().isoformat(timespec="seconds"),
                overlap={k: check[k] for k in ("shared", "ratio", "grams")})
    project = _project_dir(data["title"])
    _save_script(project, data, notes)
    _update(project.name, title=data["title"], format=fmt, status="scripted", step="", error="")
    return project, data


def _save_script(project: Path, data: dict, notes: list[dict]) -> None:
    write_json(project / "script.json", data)
    words = sum(len(s["narration"].split()) for s in data["scenes"]) + len(data["outro"].split())
    seconds = words / 2.6
    o = data["overlap"]
    lines = [f"# {data['title']}", "",
             f"Format: {'YouTube Short, 1080x1920' if data['format'] == 'short' else 'long video, 1920x1080'} | "
             f"{words} words, about {int(seconds // 60)}:{int(seconds % 60):02} | thumbnail text: "
             f"{data['thumbnail_text']}", "", "## Script", ""]
    for i, s in enumerate(data["scenes"], 1):
        lines += [f"**Scene {i}{' (hook)' if i == 1 else ''}:** {s['narration']}", "",
                  f"_Visual: stock search '{s['search']}'; image idea: {s['image_prompt']}_", ""]
    lines += [f"**Outro:** {data['outro']}", "", "## Description", "", data["description"], "",
              "Tags: " + ", ".join(data["tags"]), ""]
    pkg = data.get("package") or {}
    if pkg:
        lines += ["## Hook and packaging check (youtube-agent-skill)", "",
                  f"Hook: {pkg['hook']}/100, {pkg['band']} (formula: {pkg['formula']}; weakest: {pkg['weakest']}). "
                  f"Title + thumbnail text: {pkg['title']}/100"
                  + (f" (flags: {', '.join(pkg['issues'])})" if pkg["issues"] else "") + "."
                  + (f" Picked by the pack from the writer's {pkg['options']} options"
                     + (" and one rewrite" if pkg.get("rewrite") else "")
                     + f": {', '.join(pkg['changed'])} (before: hook {pkg['before']['hook']}, title "
                       f"{pkg['before']['title']})." if pkg.get("changed") else ""), ""]
    title_check = data.get("title_check") or {}
    if title_check:
        lines += ["## Long-form title and thumbnail check (youtube-agent-skill)", "",
                  f"Title + thumbnail text: {title_check['score']}/100"
                  + (f" (flags: {', '.join(title_check['issues'])})" if title_check["issues"] else "")
                  + (f"; selected from {title_check['options']} writer options"
                     if title_check["changed"] else "; kept the writer's first choice"), ""]
    lines += ["## Originality check", "",
              f"Shared 8-word runs with the research notes: {o['shared']} of {o['grams']} "
              f"({o['ratio']:.1%}); limit: fewer than {MAX_SHARED} and under {MAX_RATIO:.0%}. Passed.", ""]
    (project / "script.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    src = [f"# Sources: {data['title']}", "", "Facts in this video come from:", ""]
    src += [f"{i}. [{s['title']}]({s['url']})" for i, s in enumerate(data["sources"], 1)] or ["(none listed)"]
    src += ["", "## Research notes read (facts only, wording not copied)", ""]
    src += [f"- [{n['title']}]({n['url']})" if n["url"] else f"- {n['title']}" for n in notes if n["kind"] == "web"]
    owner = [n for n in notes if n["kind"] == "owner"]
    if owner:
        src += ["", "## The owner's reference (used as research notes only, never as the script)", ""]
        src += [f"- {n['title']}" + (f": {n['url']}" if n["url"] else "") for n in owner]
    (project / "sources.md").write_text("\n".join(src) + "\n", encoding="utf-8", newline="\n")


def script(topic: str, fmt: str = "", reference: str = "", angle: str = "") -> str:
    try:
        project, data = write_script(topic, fmt, reference, angle)
    except StudioError as e:
        return str(e)
    words = sum(len(s["narration"].split()) for s in data["scenes"])
    pkg = data.get("package") or {}
    score = f" (hook score {pkg['hook']}/100, {pkg['band']})" if pkg else ""
    return (f"Script ready: '{data['title']}' ({len(data['scenes'])} scenes, {words} words, originality check "
            f"passed). Saved in {project / 'script.md'}. Hook{score}: \"{data['scenes'][0]['narration']}\" Offer to "
            f"make the video from it (make with which='{project.name}').")


# ---------------------------------------------------------------- 3. voice
async def _tts_async(text: str, path: Path) -> list[tuple[str, float, float]]:
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    import edge_tts
    words = []
    rate = _key("JARVIS_STUDIO_RATE") or "+5%"
    with open(path, "wb") as f:
        async for chunk in edge_tts.Communicate(text, voice(), rate=rate, boundary="WordBoundary").stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((chunk["text"], start, start + chunk["duration"] / 1e7))
    return words


def _tts(text: str, path: Path) -> list[tuple[str, float, float]]:
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    last: Exception | None = None
    for attempt in range(3):
        try:
            words = asyncio.run(_tts_async(text, path))
            if path.exists() and path.stat().st_size > 1000:
                return words
            last = RuntimeError("empty audio")
        except Exception as e:
            last = e
        time.sleep(2 + 3 * attempt)
    raise StudioError(f"The voice service failed ({last}).")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _align(bounds: list[tuple[str, float, float]], narration: str) -> list[tuple[str, float, float]]:
    """Pair edge-tts word timings with the script's own words (keeps punctuation, hyphens and symbols as written)."""
    tokens = narration.split()
    words: list[tuple[str, float, float]] = []
    j = 0
    for text, start, end in bounds:
        key = _norm(text)
        if not key:
            continue
        hit = None
        for k in range(j, min(j + 4, len(tokens))):
            tk = _norm(tokens[k])
            if tk and (tk.startswith(key) or key.startswith(tk)):
                hit = k
                break
        if hit is None:
            if words and j < len(tokens) and not _norm(tokens[j]):  # "percent" spoken for a written "%"
                words[-1] = (words[-1][0] + tokens[j], words[-1][1], end)
                j += 1
            elif words and (key in _norm(words[-1][0]) or re.search(r"[%$€£₹+&@#/]", words[-1][0])):
                words[-1] = (words[-1][0], words[-1][1], end)  # the rest of a word already shown ("AI-powered")
            else:
                words.append((text, start, end))
            continue
        last, spoken = hit, _norm(tokens[hit])
        while last + 1 < len(tokens) and len(spoken) < len(key) and key.startswith(spoken + _norm(tokens[last + 1])):
            last += 1  # one timing for several written words ("In 2026")
            spoken += _norm(tokens[last])
        skipped = tokens[j:hit]
        if words and skipped and not any(_norm(t) for t in skipped):  # lone symbols ("%", "-") stay with the word
            words[-1] = (words[-1][0] + " " + " ".join(skipped), words[-1][1], words[-1][2])  # before them
            skipped = []
        words.append((" ".join(skipped + tokens[hit:last + 1]), start, end))
        j = last + 1
    if words and j < len(tokens):
        words[-1] = (words[-1][0] + " " + " ".join(tokens[j:]), words[-1][1], words[-1][2])
    return words


WEAK = set("a an the of to and or in on at for with by from as is are was but that this your my our its".split())


def _chunks(words: list[tuple[str, float, float]], fmt: str, duration: float,
            narration: str) -> list[tuple[str, float, float]]:
    """Caption chunks (text, start, end) for one scene."""
    if not words:  # no timings came back: spread the words evenly
        toks = narration.split()
        words = [(t, duration * i / len(toks), duration * (i + 1) / len(toks)) for i, t in enumerate(toks)]
    max_words, max_chars = (3, 20) if fmt == "short" else (7, 46)
    groups, cur = [], []
    for w in words:
        cur.append(w)
        text = " ".join(x[0] for x in cur)
        weak = _norm(w[0]) in WEAK  # don't end a caption on "a", "of", "the"...
        if re.search(r"[.!?;:,\u2014]$", w[0]) or (len(cur) >= max_words or len(text) >= max_chars) and not weak:
            groups.append(cur)
            cur = []
        elif len(cur) > max_words:  # too long and still ending weak ("with distances from at"): the weak tail
            keep = len(cur)         # starts the next caption instead ("with distances" / "from at least")
            while keep > 1 and _norm(cur[keep - 1][0]) in WEAK:
                keep -= 1
            groups.append(cur[:keep])
            cur = cur[keep:]
    if cur:
        groups.append(cur)
    out = []
    for i, g in enumerate(groups):
        start, last_end = g[0][1], g[-1][2]
        nxt = groups[i + 1][0][1] if i + 1 < len(groups) else None
        if nxt is None:
            end = min(duration, last_end + 0.5)
        elif nxt - last_end > 0.6:  # a pause: clear the caption shortly after the words stop
            end = last_end + 0.35
        else:
            end = nxt
        text = re.sub(r"[,;:.\u2014-]+$", "", " ".join(x[0] for x in g)).strip()
        if text:
            out.append((text, max(0.0, start), max(end, start + 0.25)))
    return out


# ---------------------------------------------------------------- 4. visuals
@dataclass
class Visual:
    kind: str  # "video" | "image"
    path: Path
    credit: str
    ai: bool = False
    cost: float = 0.0


class ClipProvider:
    """A paid text-to-video service (e.g. Hailuo 2.3 at about $0.34 a clip, Seedance 1.5 Pro ~$0.42, Wan 2.6
    ~$0.45, Grok Imagine Video ~$0.56, Gemini Omni 1.2 Flash ~$0.70: arena.ai medians, Nov 2026). None is built in:
    to add one, subclass this, implement ready() and make(), and append an instance to PROVIDERS. It is only ever
    used with JARVIS_STUDIO_PAID_CLIPS=on, and never beyond JARVIS_STUDIO_CLIP_CAP dollars per video."""
    name = "base"
    price = 0.0  # US dollars per clip (count the worst case)

    def ready(self) -> bool:
        return False

    def make(self, prompt: str, seconds: float, size: tuple[int, int], out: Path) -> Path:
        raise NotImplementedError


PROVIDERS: list[ClipProvider] = []


class ClipBudget:
    def __init__(self, cap: float):
        self.cap, self.spent = cap, 0.0

    def take(self, price: float) -> bool:
        if self.spent + price > self.cap + 1e-9:
            return False
        self.spent += price
        return True


def _paid_clip(scene: dict, seconds: float, fmt: str, out: Path, budget: ClipBudget) -> Visual | None:
    if not AI_VIDEO_CONTENT_ENABLED:
        return None
    if not paid_on():
        return None
    for p in PROVIDERS:
        if not p.ready() or not budget.take(p.price):  # a failed call may still be charged, so it stays counted
            continue
        try:
            path = p.make(scene["image_prompt"], min(seconds, 10), SIZES[fmt], out)
            return Visual("video", path, f"AI-generated clip ({p.name}, ${p.price:.2f})", ai=True, cost=p.price)
        except Exception as e:
            log.warning("studio: paid clip from %s failed: %s", p.name, e)
    return None


def _pexels(kind: str, query: str, fmt: str, used: set) -> dict | None:
    key = _key("PEXELS_API_KEY")
    if not key or not query.strip():
        return None
    orientation = "portrait" if fmt == "short" else "landscape"
    if kind == "video":
        url = f"{PEXELS_API}/videos/search?" + urllib.parse.urlencode(
            {"query": query, "orientation": orientation, "size": "medium", "per_page": 15})
    else:
        url = f"{PEXELS_API}/v1/search?" + urllib.parse.urlencode(
            {"query": query, "orientation": orientation, "per_page": 15})
    try:
        data = _http_json(url, {"Authorization": key})
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise StudioError("The PEXELS_API_KEY in .env isn't valid (pexels.com/api shows your key).") from None
        log.info("studio: Pexels %s search failed (%s)", kind, e.code)
        return None
    except Exception as e:
        log.info("studio: Pexels %s search failed (%s)", kind, e)
        return None
    for item in data.get("videos" if kind == "video" else "photos") or []:
        if ("pexels", kind, item.get("id")) not in used:
            used.add(("pexels", kind, item.get("id")))
            return item
    return None


def _pick_file(video: dict, fmt: str) -> dict | None:
    W, H = SIZES[fmt]
    files = [f for f in video.get("video_files") or [] if f.get("link") and f.get("width") and f.get("height")
             and "mp4" in (f.get("file_type") or "video/mp4")]
    good = [f for f in files if 1000 <= max(f["width"], f["height"]) <= 2600] or files
    if not good:
        return None
    return min(good, key=lambda f: abs(max(f["width"], f["height"]) - max(W, H)))


def _pexels_hit(kind: str, query: str, fmt: str, used: set) -> dict | None:
    item = _pexels(kind, query, fmt, used)
    if not item:
        return None
    if kind == "video":
        f = _pick_file(item, fmt)
        who = (item.get("user") or {}).get("name", "unknown")
        return {"link": f["link"], "credit": f"Video by {who} on Pexels: {item.get('url', '')}"} if f else None
    src = (item.get("src") or {}).get("original", "")
    return {"link": src + ("&" if "?" in src else "?") + "auto=compress&cs=tinysrgb&w=2400",
            "credit": f"Photo by {item.get('photographer', 'unknown')} on Pexels: {item.get('url', '')}"} if src else None


def _pixabay_get(endpoint: str, params: dict, key: str) -> dict:
    """Pixabay asks API users to cache results for 24 hours: same search, same answer, no new request."""
    cache_key = endpoint + "?" + urllib.parse.urlencode(sorted(params.items()))
    now = time.time()
    with _lock:
        cached = read_json(PIXABAY_CACHE, {}).get(cache_key)
    if cached and now - cached.get("t", 0) < 86400:
        return cached["data"]
    data = _http_json(endpoint + "?" + urllib.parse.urlencode({**params, "key": key}))
    with _lock:
        cache = {k: v for k, v in read_json(PIXABAY_CACHE, {}).items() if now - v.get("t", 0) < 86400}
        cache[cache_key] = {"t": now, "data": data}
        write_json(PIXABAY_CACHE, dict(sorted(cache.items(), key=lambda kv: kv[1]["t"])[-150:]))
    return data


def _pick_rendition(hit: dict, fmt: str) -> dict | None:
    """The Pixabay rendition that fills the frame with the least scaling (big enough, not a needless 4K download)."""
    W, H = SIZES[fmt]
    best, best_score = None, 0.0
    for r in (hit.get("videos") or {}).values():
        if not isinstance(r, dict) or not r.get("url") or not r.get("width") or not r.get("height"):
            continue
        if (r.get("size") or 0) > 120_000_000:
            continue
        scale = max(W / r["width"], H / r["height"])  # how much the shot is enlarged to cover the frame
        score = abs(math.log(scale)) + (0.4 if scale > 1.25 else 0.0)  # blurry upscales count extra
        if best is None or score < best_score:
            best, best_score = r, score
    return best


def _pixabay(kind: str, query: str, fmt: str, used: set) -> dict | None:
    key = _key("PIXABAY_API_KEY")
    if not key or not query.strip():
        return None
    params = {"q": query[:100], "safesearch": "true", "per_page": 20, "lang": "en"}
    if kind == "video":
        endpoint, params["video_type"] = f"{PIXABAY_API}/videos/", "film"
    else:
        endpoint = f"{PIXABAY_API}/"
        params.update(image_type="photo", orientation="vertical" if fmt == "short" else "horizontal")
    try:
        data = _pixabay_get(endpoint, params, key)
    except urllib.error.HTTPError as e:
        try:
            body = e.read(300).decode("utf-8", "replace").lower()
        except Exception:
            body = ""
        if e.code in (400, 401, 403) and "key" in body:
            raise StudioError("The PIXABAY_API_KEY in .env isn't valid (log in to pixabay.com and open "
                              "pixabay.com/api/docs to see your key).") from None
        log.info("studio: Pixabay %s search failed (%s)", kind, e.code)
        return None
    except Exception as e:
        log.info("studio: Pixabay %s search failed (%s)", kind, e)
        return None
    hits = [h for h in data.get("hits") or [] if isinstance(h, dict)]
    if kind == "video":  # no orientation filter for videos: shots shaped like the video first
        def shaped(h: dict) -> bool:
            r = (h.get("videos") or {}).get("medium") or {}
            return (r.get("height", 0) > r.get("width", 0)) == (fmt == "short")
        hits.sort(key=lambda h: not shaped(h))
    for h in hits:
        if ("pixabay", kind, h.get("id")) in used:
            continue
        if kind == "video":
            r = _pick_rendition(h, fmt)
            link = r["url"] if r else ""
        else:
            link = h.get("largeImageURL") or h.get("webformatURL") or ""
        if not link:
            continue
        used.add(("pixabay", kind, h.get("id")))
        return {"link": link, "credit": f"{'Video' if kind == 'video' else 'Photo'} by {h.get('user') or 'unknown'} "
                                        f"on Pixabay: {h.get('pageURL', '')}"}
    return None


def _stock(kind: str, query: str, fmt: str, used: set) -> dict | None:
    """A free stock clip or photo: Pixabay first, then Pexels (whichever keys are set). {"link", "credit"}"""
    for search in (_pixabay, _pexels_hit):
        hit = search(kind, query, fmt, used)
        if hit:
            return hit
    return None


_last_free_image = 0.0


def _ai_image(prompt: str, fmt: str, out: Path) -> Visual | None:
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    import io
    import imagegen
    from PIL import Image
    global _last_free_image
    size = (768, 1344) if fmt == "short" else (1344, 768)
    full = f"{prompt}. Cinematic lighting, high detail, no text, no letters, no logos, no watermark."
    data, source = imagegen._gemini(full, size), "Gemini"
    keyless = not _key("POLLINATIONS_API_KEY")
    for attempt in range(2 if data is None else 0):
        if keyless:  # without a key Pollinations refuses pictures asked for closer than ~30 s apart (HTTP 402)
            time.sleep(max(0.0, _last_free_image + 30 - time.time()))
        try:
            data, source = imagegen._pollinations(full, size), "Pollinations"
            break
        except Exception as e:
            log.info("studio: AI image failed (try %d): %s", attempt + 1, e)
        finally:
            _last_free_image = time.time()
    if data is None:
        return None
    Image.open(io.BytesIO(data)).convert("RGB").save(out, quality=94)
    return Visual("image", out, f"AI-generated image ({source}), prompt: {prompt}", ai=True)


def _visual(scene: dict, i: int, fmt: str, seconds: float, work: Path, used: set, budget: ClipBudget,
            topic: str, prev: Visual | None = None, card_text: str = "") -> Visual:
    if i == 0:
        paid = _paid_clip(scene, seconds, fmt, work / f"v{i:02}_paid.mp4", budget)
        if paid:
            return paid
    words = scene["search"].split()
    queries = list(dict.fromkeys(q for q in (scene["search"], " ".join(words[:2]), topic) if q.strip()))
    for q in queries:
        for kind in ("video", "photo"):
            hit = _stock(kind, q, fmt, used)
            if not hit:
                continue
            try:  # downloaded, never hotlinked (Pixabay's rule)
                path = _download(hit["link"], work / f"v{i:02}.{'mp4' if kind == 'video' else 'jpg'}",
                                 150_000_000 if kind == "video" else 40_000_000)
                return Visual("video" if kind == "video" else "image", path, hit["credit"])
            except Exception as e:
                log.info("studio: stock %s download failed: %s", kind, e)
    ai = _ai_image(scene["image_prompt"], fmt, work / f"v{i:02}_ai.jpg")
    if ai:
        return ai
    if prev is not None:  # nothing new found: the previous shot again (the zoom runs the other way)
        return Visual(prev.kind, prev.path, prev.credit + " (shown again)", prev.ai, 0.0)
    path = work / f"v{i:02}_card.jpg"
    _card(path, SIZES[fmt], card_text or topic[:40], "")
    return Visual("image", path, "Title card made by JARVIS")


# ---------------------------------------------------------------- drawing (Pillow)
def _font(size: int, heavy: bool = True):
    from PIL import ImageFont
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in (["seguibl.ttf", "segoeuib.ttf", "arialbd.ttf"] if heavy else ["segoeuib.ttf", "arialbd.ttf"]):
        try:
            return ImageFont.truetype(str(fonts / name), size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _wrap(draw, text: str, font, max_w: float) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and draw.textlength(trial, font=font) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _text_png(text: str, path: Path, max_w: int, size: int, fill=(255, 255, 255, 255), stroke=(0, 0, 0, 255),
              box=None, heavy: bool = True) -> tuple[int, int]:
    """Text on a transparent image just big enough for it. Returns its size."""
    from PIL import Image, ImageDraw
    font = _font(size, heavy)
    sw = max(3, size // 10) if stroke else 0
    pad = int(size * 0.45) if box else 0
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    lines = _wrap(probe, text, font, max_w - 2 * (sw + pad))
    asc, desc = font.getmetrics()
    line_h = asc + desc + int(size * 0.08)
    w = int(max(probe.textlength(ln, font=font) for ln in lines) + 2 * (sw + pad))
    h = int(line_h * len(lines) + 2 * (sw + pad))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if box:
        d.rounded_rectangle([0, 0, w - 1, h - 1], radius=int(size * 0.3), fill=box)
    y = sw + pad
    for ln in lines:
        d.text(((w - d.textlength(ln, font=font)) / 2, y), ln, font=font, fill=fill,
               stroke_width=sw, stroke_fill=stroke if stroke else None)
        y += line_h
    img.save(path)
    return w, h


def _caption(text: str, path: Path, fmt: str) -> tuple[int, int, int, int]:
    """A caption image and where it goes: (x, y, w, h)."""
    W, H = SIZES[fmt]
    if fmt == "short":
        w, h = _text_png(text, path, int(W * 0.86), 84)
        return (W - w) // 2, int(H * 0.66 - h / 2), w, h
    w, h = _text_png(text, path, int(W * 0.8), 54, stroke=(0, 0, 0, 255), box=(0, 0, 0, 150))
    return (W - w) // 2, int(H * 0.9 - h), w, h


def _banner(text: str, path: Path, fmt: str) -> tuple[int, int]:
    W, H = SIZES[fmt]
    size = 64 if fmt == "short" else 60
    w, h = _text_png(text, path, int(W * (0.88 if fmt == "short" else 0.7)), size, fill=(10, 10, 10, 255),
                     stroke=None, box=(255, 214, 0, 240))
    return (W - w) // 2, int(H * (0.12 if fmt == "short" else 0.07))


def _cover(img, size: tuple[int, int]):
    from PIL import Image
    W, H = size
    scale = max(W / img.width, H / img.height)
    img = img.resize((max(W, round(img.width * scale)), max(H, round(img.height * scale))), Image.LANCZOS)
    left, top = (img.width - W) // 2, (img.height - H) // 2
    return img.crop((left, top, left + W, top + H))


def _prepare_still(src: Path, fmt: str, out: Path) -> Path:
    """A still cropped to the video's shape at 1.5x size, so the slow zoom stays smooth."""
    from PIL import Image
    W, H = SIZES[fmt]
    _cover(Image.open(src).convert("RGB"), (W * 3 // 2, H * 3 // 2)).save(out, quality=93)
    return out


def _card(path: Path, size: tuple[int, int], big: str, small: str) -> Path:
    """A dark gradient card with text (outro, last-resort visual)."""
    from PIL import Image, ImageDraw
    W, H = size
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=(int(12 + 18 * t), int(16 + 10 * t), int(38 + 30 * (1 - t))))
    for r, a in ((int(W * 0.55), 40), (int(W * 0.35), 60)):
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(glow).ellipse([W // 2 - r, H // 2 - r, W // 2 + r, H // 2 + r], fill=(60, 120, 255, a // 3))
        img.paste(glow, (0, 0), glow)
    tmp = path.with_suffix(".big.png")
    bw, bh = _text_png(big, tmp, int(W * 0.84), int(min(W, H) * 0.09))
    big_img = Image.open(tmp)
    img.paste(big_img, ((W - bw) // 2, int(H * 0.34 - bh / 2)), big_img)
    if small:
        tmp2 = path.with_suffix(".small.png")
        sw_, sh_ = _text_png(small, tmp2, int(W * 0.8), int(min(W, H) * 0.045), fill=(200, 215, 255, 255),
                             heavy=False)
        s_img = Image.open(tmp2)
        img.paste(s_img, ((W - sw_) // 2, int(H * 0.34 + bh / 2 + H * 0.03)), s_img)
    img.save(path, quality=93)
    return path


def _thumbnail(source: Path, text: str, out: Path) -> Path:
    from PIL import Image, ImageDraw, ImageEnhance, ImageFont
    W, H = 1280, 720
    img = _cover(Image.open(source).convert("RGB"), (W, H))
    img = ImageEnhance.Color(ImageEnhance.Contrast(img).enhance(1.15)).enhance(1.2)
    shade = Image.new("L", (W, H))
    sd = ImageDraw.Draw(shade)
    for x in range(W):
        sd.line([(x, 0), (x, H)], fill=int(215 * max(0.0, 1 - x / (W * 0.75))))
    img.paste(Image.new("RGB", (W, H), (0, 0, 0)), (0, 0), shade)
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    text = text.upper()
    d = ImageDraw.Draw(img)
    for size in range(150, 60, -8):
        try:
            font = ImageFont.truetype(str(fonts / "impact.ttf"), size)
        except OSError:
            font = _font(size)
        lines = _wrap(d, text, font, W * 0.62)
        asc, desc = font.getmetrics()
        if len(lines) <= 3 and (asc + desc) * len(lines) < H * 0.8:
            break
    total = (asc + desc) * len(lines)
    y = (H - total) / 2
    for n, ln in enumerate(lines):
        d.text((60, y), ln, font=font, fill=(255, 214, 0) if n == 0 else (255, 255, 255),
               stroke_width=max(4, size // 18), stroke_fill=(0, 0, 0))
        y += asc + desc
    img.save(out, optimize=True)
    if out.stat().st_size > 1_900_000:  # YouTube takes thumbnails up to 2 MB
        img.save(out.with_suffix(".jpg"), quality=90)
    return out


# ---------------------------------------------------------------- 5. assembly (FFmpeg)
def ffmpeg(name: str = "ffmpeg") -> str | None:
    """FFmpeg's path, also when winget just installed it and this process's PATH is older."""
    found = shutil.which(name)
    if found:
        return found
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates = [local / "Microsoft" / "WinGet" / "Links" / f"{name}.exe"]
    try:
        candidates += sorted((local / "Microsoft" / "WinGet" / "Packages").glob(f"Gyan.FFmpeg*/*/bin/{name}.exe"),
                             reverse=True)
    except OSError:
        pass
    candidates += [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ffmpeg" / "bin" / f"{name}.exe",
                   Path(r"C:\ffmpeg\bin") / f"{name}.exe"]
    return next((str(c) for c in candidates if c.is_file()), None)


def _run(cmd: list[str], timeout: float = 1800) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                       creationflags=NO_WINDOW)
    if r.returncode:
        raise StudioError(f"FFmpeg failed: {(r.stderr or r.stdout).strip()[-700:]}")
    return r.stdout


def _encoder(ff: str) -> list[str]:
    """The laptop's NVIDIA encoder when it works, else x264."""
    common = ["-pix_fmt", "yuv420p", "-r", str(FPS), "-g", str(FPS * 2)]
    try:
        r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                            "color=c=black:s=640x360:d=0.3", "-c:v", "h264_nvenc", "-f", "null", "-"],
                           capture_output=True, timeout=30, creationflags=NO_WINDOW)
        if r.returncode == 0:
            return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0", *common]
    except Exception:
        pass
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", *common]


def _segment(ff: str, vis: Visual, frames: int, overlays: list[tuple[Path, int, int, float, float]], fmt: str,
             zoom_in: bool, enc: list[str], out: Path) -> Path:
    W, H = SIZES[fmt]
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error"]
    if vis.kind == "video":
        cmd += ["-stream_loop", "-1", "-i", str(vis.path)]
        chain = [f"[0:v]setpts=PTS-STARTPTS,scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                 f"setsar=1,fps={FPS},format=yuv420p[v0]"]
    else:
        cmd += ["-loop", "1", "-framerate", str(FPS), "-i", str(vis.path)]
        z = f"1+0.10*on/{frames}" if zoom_in else f"1.10-0.10*on/{frames}"
        chain = [f"[0:v]zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={FPS},"
                 f"setsar=1,format=yuv420p[v0]"]
    last = "v0"
    for k, (png, x, y, t0, t1) in enumerate(overlays, 1):
        cmd += ["-i", str(png)]
        chain.append(f"[{last}][{k}:v]overlay={x}:{y}:enable='between(t,{t0:.3f},{t1:.3f})'[v{k}]")
        last = f"v{k}"
    cmd += ["-filter_complex", ";".join(chain), "-map", f"[{last}]", "-frames:v", str(frames), "-an", *enc, str(out)]
    _run(cmd)
    return out


def _wav(ff: str, mp3: Path, out: Path) -> float:
    _run([ff, "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3), "-ar", "48000", "-ac", "1",
          "-c:a", "pcm_s16le", str(out)])
    with wave.open(str(out), "rb") as w:
        return w.getnframes() / w.getframerate()


def _join_wavs(parts: list[Path], out: Path) -> None:
    with wave.open(str(out), "wb") as dst:
        for n, p in enumerate(parts):
            with wave.open(str(p), "rb") as src:
                if n == 0:
                    dst.setparams(src.getparams())
                dst.writeframes(src.readframes(src.getnframes()))


def _music() -> tuple[Path, str] | None:
    """Optional background music from the owner's own folder (JARVIS_STUDIO_MUSIC), e.g. YouTube Audio Library."""
    folder = _key("JARVIS_STUDIO_MUSIC")
    if not folder or not Path(folder).is_dir():
        return None
    tracks = [p for p in Path(folder).iterdir() if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".ogg")]
    if not tracks:
        return None
    pick = random.choice(tracks)
    return pick, f"Music: {pick.stem} (from the owner's music folder)"


def _made_today() -> int:
    today = _dt.date.today().isoformat()
    return sum(1 for d in _state().get("made", []) if d == today)


def _make(topic: str, fmt: str, project: Path | None, reference: str, angle: str) -> str:
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    t_start = time.time()
    ff = ffmpeg()
    if not ff:
        raise StudioError(FFMPEG_HINT)
    if project is None:
        _update("_current", step="researching and writing the script", title=topic)
        project, data = write_script(topic, fmt, reference, angle)
    else:
        data = read_json(project / "script.json", None)
        if not data:
            raise StudioError(f"There's no script in {project}.")
    if not data.get("sources"):
        raise StudioError("This project has no research source links; add sources before making its video.")
    slug, fmt = project.name, data.get("format") or _fmt(fmt)
    W, H = SIZES[fmt]
    work = Path(tempfile.gettempdir()) / "jarvis-studio" / slug
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    _update(slug, title=data["title"], format=fmt, status="making", step="voice", error="",
            started=_dt.datetime.now().isoformat(timespec="seconds"))
    scenes = [dict(s) for s in data["scenes"]] + [{"narration": data["outro"], "search": "", "image_prompt": "",
                                                    "outro": True}]
    # voice: one clip per scene, so each scene's picture lasts exactly as long as its words
    wavs, durations, timings = [], [], []
    for i, sc in enumerate(scenes):
        _update(slug, step=f"voice {i + 1}/{len(scenes)}")
        bounds = _tts(sc["narration"], work / f"a{i:02}.mp3")
        durations.append(_wav(ff, work / f"a{i:02}.mp3", work / f"a{i:02}.wav"))
        wavs.append(work / f"a{i:02}.wav")
        timings.append(_align(bounds, sc["narration"]))
    # visuals
    used: set = set()
    budget = ClipBudget(clip_cap() if paid_on() else 0.0)
    visuals: list[Visual] = []
    for i, sc in enumerate(scenes):
        _update(slug, step=f"visuals {i + 1}/{len(scenes)}")
        if sc.get("outro"):
            name = channel()
            card = _card(work / "outro_card.jpg", (W, H), "Subscribe for more" if name else "Thanks for watching",
                         (name + " | " if name else "") + "Sources and credits are in the description")
            visuals.append(Visual("image", card, "Outro card made by JARVIS"))
        else:
            visuals.append(_visual(sc, i, fmt, durations[i], work, used, budget, data.get("topic", data["title"]),
                                   visuals[-1] if visuals else None, data["thumbnail_text"]))
    # segments: picture + burned-in captions (+ the hook banner on scene 1)
    enc = _encoder(ff)
    bounds_t = [0.0]
    for d in durations:
        bounds_t.append(bounds_t[-1] + d)
    segments = []
    for i, (sc, vis) in enumerate(zip(scenes, visuals)):
        _update(slug, step=f"assembling {i + 1}/{len(scenes)}")
        frames = round(bounds_t[i + 1] * FPS) - round(bounds_t[i] * FPS)
        if vis.kind == "image":
            vis = Visual(vis.kind, _prepare_still(vis.path, fmt, work / f"still{i:02}.jpg"), vis.credit, vis.ai,
                         vis.cost)
        overlays = []
        if i == 0:
            bx, by = _banner(data["title"], work / "banner.png", fmt)
            overlays.append((work / "banner.png", bx, by, 0.0, min(3.2, durations[0])))
        for k, (text, t0, t1) in enumerate(_chunks(timings[i], fmt, durations[i], sc["narration"])):
            png = work / f"c{i:02}_{k:03}.png"
            x, y, _, _ = _caption(text, png, fmt)
            overlays.append((png, x, y, t0, t1))
        segments.append(_segment(ff, vis, max(1, frames), overlays, fmt, i % 2 == 0, enc, work / f"seg{i:02}.mp4"))
    # join
    _update(slug, step="joining")
    (work / "list.txt").write_text("".join(f"file '{s.as_posix()}'\n" for s in segments), encoding="utf-8")
    _run([ff, "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"),
          "-c", "copy", str(work / "silent.mp4")])
    _join_wavs(wavs, work / "narration.wav")
    music = _music()
    out = project / "video.mp4"
    cmd = [ff, "-y", "-hide_banner", "-loglevel", "error", "-i", str(work / "silent.mp4"),
           "-i", str(work / "narration.wav")]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music[0]), "-filter_complex",
                "[2:a]volume=0.10,aresample=48000[m];[1:a]aresample=48000[n];"
                "[n][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]", "-map", "0:v", "-map", "[a]"]
    else:
        cmd += ["-map", "0:v", "-map", "1:a"]
    cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", "-movflags", "+faststart",
            str(out)]
    _run(cmd)
    # thumbnail
    _update(slug, step="thumbnail")
    first = visuals[0]
    if first.kind == "video":
        frame = work / "thumb_src.jpg"
        _run([ff, "-y", "-hide_banner", "-loglevel", "error", "-ss", "1", "-i", str(first.path), "-frames:v", "1",
              str(frame)])
    else:
        frame = first.path
    _thumbnail(frame, data["thumbnail_text"], project / "thumbnail.png")
    # credits, description, metadata
    ai_visuals = any(v.ai for v in visuals)
    cost = round(sum(v.cost for v in visuals), 2)
    total = bounds_t[-1]
    _write_credits(project, data, visuals, music, ai_visuals)
    description = _description(data, visuals, music, ai_visuals)
    (project / "description.txt").write_text(description, encoding="utf-8", newline="\n")
    meta = {"title": data["title"], "description": description, "tags": data["tags"], "format": fmt,
            "size": f"{W}x{H}", "seconds": round(total, 1), "ai_visuals": ai_visuals, "synthetic_voice": True,
            "paid_cost_usd": cost, "voice": voice(), "made": _dt.datetime.now().isoformat(timespec="seconds"),
            "youtube_id": ""}
    write_json(project / "meta.json", meta)
    if not _key("JARVIS_STUDIO_KEEP_WORK"):
        shutil.rmtree(work, ignore_errors=True)
    with _lock:
        st = _state()
        st["made"] = [d for d in st.get("made", []) if d >= (_dt.date.today() - _dt.timedelta(days=7)).isoformat()]
        st["made"].append(_dt.date.today().isoformat())
        write_json(STATE_FILE, st)
    _update(slug, status="done", step="", video=str(out), seconds=round(total, 1))
    stock = sum(1 for v in visuals if " on Pixabay:" in v.credit or " on Pexels:" in v.credit)
    return (f"Your video '{data['title']}' is ready to review: {out} ({int(total // 60)}:{int(total % 60):02}, "
            f"{stock} stock shots, {sum(v.ai for v in visuals)} AI images, paid clips ${cost:.2f}; made in "
            f"{(time.time() - t_start) / 60:.1f} min). Script, sources, credits and thumbnail are in the same folder. "
            f"Nothing was uploaded.")


def _write_credits(project: Path, data: dict, visuals: list[Visual], music, ai_visuals: bool) -> None:
    lines = [f"# Credits: {data['title']}", "",
             f"- Narration: synthetic voice (Microsoft Edge neural voice {voice()}).",
             "- Script: written with AI assistance by JARVIS from the research in sources.md, checked for copied "
             "wording.", "", "## Footage and images", ""]
    lines += [f"{i}. {'Outro' if i == len(visuals) else f'Scene {i}'}: {v.credit}" for i, v in enumerate(visuals, 1)]
    licences = {"Pixabay": "Pixabay footage and photos are free to use under the Pixabay Content License "
                           "(https://pixabay.com/service/license-summary/).",
                "Pexels": "Pexels footage and photos are free to use under the Pexels license "
                          "(https://www.pexels.com/license/)."}
    sites = [s for s in licences if any(f" on {s}:" in v.credit for v in visuals)]
    if sites:
        lines += [""] + [licences[s] for s in sites] + ["Both ask that you show where footage comes from, so the "
                                                       "description credits the creators." if len(sites) > 1 else
                                                       "The description credits the creators."]
    lines.append("")
    if music:
        lines += ["## Music", "", f"- {music[1]}", ""]
    lines += ["## Disclosure", "",
              ("AI-generated visuals are used, so an upload sets YouTube's altered or synthetic content flag."
               if ai_visuals else "No AI-generated visuals (stock footage and title cards only)."), ""]
    (project / "credits.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")


def _description(data: dict, visuals: list[Visual], music, ai_visuals: bool) -> str:
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    if not data.get("sources"):
        raise StudioError("This video has no research source links; add sources before making its description.")
    parts = [data["description"], ""]
    if subscribe_url():
        parts += [f"Subscribe to {channel()} for more explainers like this: {subscribe_url()}", ""]
    if data["sources"]:
        parts += ["Sources:"] + [f"- {s['title']}: {s['url']}" for s in data["sources"][:10]] + [""]
    for site in ("Pixabay", "Pexels"):
        names = list(dict.fromkeys(re.sub(rf"^(?:Video|Photo) by (.*?) on {site}:.*$", r"\1", v.credit)
                                   for v in visuals if f" on {site}:" in v.credit))
        if names:
            parts.append(f"Footage from {site} by " + ", ".join(names) + ".")
    if ai_visuals:
        parts.append("Some images are AI-generated.")
    parts.append("Narrated with an AI voice.")
    if music:
        parts.append(music[1] + ".")
    tags = _hashtags(data)
    if tags:
        parts += ["", tags]
    return "\n".join(parts).strip()[:4900] + "\n"


def _hashtags(data: dict) -> str:
    """#shorts for a Short, up to 3 topic hashtags from the tags (one or two words), and #tech for a tech channel."""
    out = ["#shorts"] if data.get("format") == "short" else []
    for t in data.get("tags") or []:
        words = re.findall(r"[A-Za-z0-9]+", str(t))
        tag = "#" + "".join(words).lower()
        if 1 <= len(words) <= 2 and 3 <= len(tag) <= 21 and tag not in out:
            out.append(tag)
        if len(out) >= 4:
            break
    if "tech" in niche().lower() and "#tech" not in out:
        out.append("#tech")
    return " ".join(out)


# ---------------------------------------------------------------- projects
def projects() -> list[Path]:
    try:
        found = [p for p in studio_dir().iterdir() if p.is_dir() and (p / "script.json").exists()]
    except OSError:
        return []
    return sorted(found, key=lambda p: (p / "script.json").stat().st_mtime, reverse=True)


def find(which: str = "") -> Path | None:
    all_ = projects()
    w = (which or "").strip().lower()
    if not all_:
        return None
    if not w or w in ("last", "latest", "newest", "it", "this", "that"):
        return all_[0]
    s = _slug(w)
    for p in all_:
        if p.name == s:
            return p
    words = set(_slug(w).split("-"))
    scored = [(len(words & set(p.name.split("-"))), p) for p in all_]
    best = max(scored, key=lambda x: x[0])
    return best[1] if best[0] else None


def make(topic: str = "", fmt: str = "", which: str = "", reference: str = "", angle: str = "",
         wait: bool = False) -> str:
    if not AI_VIDEO_CONTENT_ENABLED:
        return NO_AI_CONTENT_MESSAGE
    if not ffmpeg():
        return FFMPEG_HINT
    busy = [n for n, t in _threads.items() if n.startswith("make") and t.is_alive()]
    if busy:
        return "The studio is already making a video. " + status_text(brief=True)
    if _made_today() >= daily_limit():
        return (f"That's {daily_limit()} videos today already. YouTube treats mass-produced, templated uploads as "
                f"inauthentic content, so the studio stops here for today (JARVIS_STUDIO_DAILY_LIMIT changes this).")
    project = None
    if which.strip():
        project = find(which)
        if not project:
            return f"I couldn't find a studio project called '{which}'. " + status_text(brief=True)
    elif not topic.strip():
        return "What should the video be about? Give a topic, or ask the studio for research and ideas first."

    def run() -> str:
        try:
            msg = _make(topic, fmt, project, reference, angle)
        except StudioError as e:
            msg = f"The video couldn't be made: {e}"
            if project:
                _update(project.name, status="failed", error=str(e)[:300])
        except Exception as e:
            log.exception("studio: making the video failed")
            msg = f"The video couldn't be made ({type(e).__name__}: {e})."
            if project:
                _update(project.name, status="failed", error=msg[:300])
        _update("_current", step="", title="")
        if not wait:
            _notify(msg)
        return msg

    if wait:
        return run()
    t = threading.Thread(target=run, name="youtube-studio-make", daemon=True)
    _threads["make"] = t
    t.start()
    fmt_name = _fmt(fmt) if not project else (read_json(project / "script.json", {}).get("format") or "short")
    minutes = "3 to 6 minutes" if fmt_name == "short" else "10 to 20 minutes"
    return (f"Started making the {'Short' if fmt_name == 'short' else 'long video'} in the background (about "
            f"{minutes}). I'll say when it's ready to review; nothing gets uploaded.")


def status_text(brief: bool = False) -> str:
    st = _state()
    jobs = st.get("jobs", {})
    running = any(t.is_alive() for t in _threads.values())
    out = []
    cur = jobs.get("_current", {})
    for slug, j in jobs.items():
        if j.get("status") == "making":
            out.append(f"Making '{j.get('title', slug)}': {j.get('step') or 'working'}." if running else
                       f"'{j.get('title', slug)}' was interrupted ({j.get('step')}); ask to make it again.")
    if running and cur.get("step") and not out:
        out.append(f"Working on '{cur.get('title', '')}': {cur['step']}.")
    if brief:
        return " ".join(out) or "Nothing is being made right now."
    recent = []
    for p in projects()[:6]:
        j = jobs.get(p.name, {})
        meta = read_json(p / "meta.json", {})
        if meta.get("youtube_id"):
            state = (f"on YouTube ({meta.get('visibility') or 'uploaded as private'}): "
                     f"https://studio.youtube.com/video/{meta['youtube_id']}/edit")
        elif (p / "video.mp4").exists():
            secs = meta.get("seconds", 0)
            state = f"video ready ({int(secs // 60)}:{int(secs % 60):02})"
        elif j.get("status") == "failed":
            state = f"failed: {j.get('error', '')[:120]}"
        else:
            state = "script only"
        recent.append(f"{p.name} ({j.get('format') or read_json(p / 'script.json', {}).get('format', '?')}): {state}")
    setup = [f"FFmpeg {'found' if ffmpeg() else 'missing'}",
             "stock footage: " + (" and ".join(n for n, k in (("Pixabay", "PIXABAY_API_KEY"), ("Pexels", "PEXELS_API_KEY"))
                                             if _key(k)) or "off: no PIXABAY_API_KEY (AI images instead)"),
             (f"YouTube key set (today: {calls_used('search')}/{DAILY_CALLS['search']} searches, "
              f"{calls_used('upload')}/{DAILY_CALLS['upload']} uploads, {units_used()}/{DAILY_UNITS:,} other units)"
              if _key("YOUTUBE_API_KEY") else "YouTube key missing (web news only)"),
             f"YouTube upload {'signed in' if TOKEN_FILE.exists() else 'not signed in yet'}",
             f"paid clips {'on, cap $' + format(clip_cap(), '.2f') + ' a video' if paid_on() else 'off'}",
             f"default {_fmt()} format, {language()}, voice {voice()}",
             f"{_made_today()}/{daily_limit()} videos made today",
             (f"autopilot on ({auto_per_day()} a day, {auto_visibility()})" if autopilot_enabled()
              else "autopilot off")]
    return (" ".join(out) + ("\n" if out else "") + "Projects (newest first): " + ("; ".join(recent) or "none yet")
            + f". Folder: {studio_dir()}.\nSetup: " + "; ".join(setup) + ".")


def open_project(which: str = "") -> str:
    p = find(which)
    if not p:
        return "There's no studio project yet." if not which else f"I couldn't find a project called '{which}'."
    target = p / "video.mp4" if (p / "video.mp4").exists() else p
    try:
        os.startfile(str(target))
    except OSError as e:
        return f"Couldn't open {target}: {e}"
    return f"Opened {target.name} from {p} (script.md, sources.md, credits.md and thumbnail.png are there too)."


# ---------------------------------------------------------------- 7. upload (PRIVATE only)
def _save_token(refresh: str) -> None:
    import google_account as ga
    TOKEN_FILE.write_text(json.dumps({"refresh": ga._protect(refresh.encode()), "scope": UPLOAD_SCOPE,
                                      "since": time.strftime("%Y-%m-%d %H:%M")}), encoding="utf-8")


def _sign_in(timeout: float = 300) -> str:
    """Google's sign-in page for YouTube uploads (the owner's own Desktop-app client, loopback redirect). Returns an
    access token; the refresh token is kept in data/youtube_token.json, encrypted with the Windows login."""
    import base64
    import hashlib
    import http.server
    import secrets
    import webbrowser
    import google_account as ga
    global _access
    try:
        client = ga._client()
    except ga.GoogleError as e:
        raise StudioError(str(e)) from None
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    got: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] != state:
                self.send_response(404)
                self.end_headers()
                return
            got.update({k: v[0] for k, v in q.items()})
            text = ("JARVIS can now upload PRIVATE videos to your channel. You can close this tab." if "code" in q
                    else "Sign-in didn't finish. You can close this tab.")
            page = (f"<html><body style='font-family:Segoe UI,sans-serif;background:#0b0f14;color:#f3c66b;"
                    f"display:flex;align-items:center;justify-content:center;height:90vh'><h2>{text}</h2>"
                    f"</body></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)  # only this PC can reach it
    server.timeout = 1
    redirect = f"http://127.0.0.1:{server.server_port}/"
    url = ga.AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": UPLOAD_SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256"})
    deadline = time.time() + timeout
    try:
        webbrowser.open(url)
        while not got and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if not got:
        raise StudioError("The YouTube sign-in timed out (nobody finished it in the browser).")
    if "error" in got:
        raise StudioError("The YouTube sign-in was cancelled." if got["error"] == "access_denied"
                          else f"The YouTube sign-in failed ({got['error']}).")
    try:
        r = ga._request(ga.TOKEN_URL, {"code": got["code"], "client_id": client["client_id"],
                                       "client_secret": client["client_secret"], "redirect_uri": redirect,
                                       "grant_type": "authorization_code", "code_verifier": verifier})
    except ga.GoogleError as e:
        raise StudioError(str(e)) from None
    if UPLOAD_SCOPE not in r.get("scope", "").split():
        raise StudioError("You didn't tick 'Manage your YouTube videos', so I can't upload. Ask again and allow it.")
    if not r.get("refresh_token"):
        raise StudioError("Google didn't hand over a lasting sign-in. Please try again.")
    _save_token(r["refresh_token"])
    _access = (r["access_token"], time.time() + float(r.get("expires_in", 3600)))
    log.info("studio: signed in for YouTube uploads")
    return _access[0]


def _upload_token() -> str:
    import google_account as ga
    global _access
    if _access[0] and time.time() < _access[1] - 60:
        return _access[0]
    saved = read_json(TOKEN_FILE, {})
    if not saved.get("refresh"):
        return _sign_in()
    try:
        client = ga._client()
        refresh = ga._unprotect(saved["refresh"]).decode()
    except ga.GoogleError as e:
        raise StudioError(str(e)) from None
    except Exception:
        TOKEN_FILE.unlink(missing_ok=True)
        return _sign_in()
    try:
        r = ga._request(ga.TOKEN_URL, {"client_id": client["client_id"], "client_secret": client["client_secret"],
                                       "refresh_token": refresh, "grant_type": "refresh_token"})
    except ga.GoogleError as e:
        if str(e) == "invalid_grant":
            TOKEN_FILE.unlink(missing_ok=True)
            return _sign_in()
        raise StudioError(str(e)) from None
    _access = (r["access_token"], time.time() + float(r.get("expires_in", 3600)))
    return _access[0]


def _upload(project: Path, meta: dict, privacy: str = "private") -> str:
    """Resumable upload (PRIVATE unless the autopilot says otherwise). Returns the video id."""
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    token = _upload_token()
    video = project / "video.mp4"
    size = video.stat().st_size
    tags, total = [], 0
    for t in meta.get("tags", []):
        total += len(t) + 3
        if total > 450:
            break
        tags.append(t)
    body = {"snippet": {"title": re.sub(r"[<>]", "", meta["title"])[:100], "description": meta["description"][:4900],
                        "tags": tags, "categoryId": "28", "defaultLanguage": lang_code(),
                        "defaultAudioLanguage": lang_code()},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False,
                       "containsSyntheticMedia": bool(meta.get("ai_visuals"))}}
    init = urllib.request.Request(
        f"{YT_UPLOAD}/videos?uploadType=resumable&part=snippet,status", data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4", "User-Agent": UA})
    try:
        with urllib.request.urlopen(init, timeout=60) as r:
            location = r.headers["Location"]
        with open(video, "rb") as f:
            put = urllib.request.Request(location, data=f, method="PUT", headers={
                "Authorization": f"Bearer {token}", "Content-Type": "video/mp4", "Content-Length": str(size),
                "User-Agent": UA})
            with urllib.request.urlopen(put, timeout=3600) as r:
                result = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise StudioError(_yt_error(e)) from None
    except urllib.error.URLError as e:
        raise StudioError(f"The upload couldn't reach YouTube ({e.reason}).") from None
    _spend_units(call="upload")
    vid = result.get("id")
    if not vid:
        raise StudioError("YouTube didn't return a video id.")
    return vid


def _set_thumbnail(vid: str, project: Path) -> str:
    thumb = project / "thumbnail.jpg" if (project / "thumbnail.jpg").exists() else project / "thumbnail.png"
    if not thumb.exists():
        return ""
    req = urllib.request.Request(
        f"{YT_UPLOAD}/thumbnails/set?videoId={vid}", data=thumb.read_bytes(), method="POST",
        headers={"Authorization": f"Bearer {_upload_token()}", "User-Agent": UA,
                 "Content-Type": "image/jpeg" if thumb.suffix == ".jpg" else "image/png"})
    try:
        with urllib.request.urlopen(req, timeout=120):
            pass
        _spend_units(50)
        return " Custom thumbnail set."
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return (" The custom thumbnail wasn't set: YouTube allows those only on phone-verified channels "
                    "(youtube.com/verify); add thumbnail.png in YouTube Studio after verifying.")
        return f" The custom thumbnail wasn't set ({_yt_error(e)})."
    except Exception as e:
        return f" The custom thumbnail wasn't set ({e})."


def upload_private(which: str = "", wait: bool = False) -> str:
    if not AI_VIDEO_CONTENT_ENABLED:
        return NO_AI_CONTENT_MESSAGE
    p = find(which)
    if not p:
        return "There's no studio project yet." if not which else f"I couldn't find a project called '{which}'."
    if not (p / "video.mp4").exists():
        return f"{p.name} has no finished video yet; make it first."
    meta = read_json(p / "meta.json", {})
    if not meta.get("title"):
        return f"{p.name} has no metadata (meta.json); make the video again first."
    if meta.get("youtube_id"):
        return f"Already uploaded as private: https://studio.youtube.com/video/{meta['youtube_id']}/edit"
    if any(t.is_alive() for n, t in _threads.items() if n.startswith("upload")):
        return "An upload is already running."
    if calls_used("upload") >= DAILY_CALLS["upload"]:
        return (f"JARVIS's Google project has used its {DAILY_CALLS['upload']} API uploads for today; it can upload "
                f"again after midnight Pacific time (or upload video.mp4 by hand in YouTube Studio).")

    def run() -> str:
        try:
            vid = _upload(p, meta)
            meta["youtube_id"] = vid
            meta["uploaded"] = _dt.datetime.now().isoformat(timespec="seconds")
            write_json(p / "meta.json", meta)
            _update(p.name, status="uploaded", youtube=vid)
            note = _set_thumbnail(vid, p)
            msg = (f"Uploaded '{meta['title']}' to YouTube as a PRIVATE video: https://studio.youtube.com/video/"
                   f"{vid}/edit. Nobody else can see it. Review it there and publish it yourself when you're happy."
                   f"{note}" + (" The altered or synthetic content flag is set (AI visuals)."
                                if meta.get("ai_visuals") else "")
                   + " (If YouTube keeps it locked private, the API project isn't audited yet: upload video.mp4 by "
                     "hand in YouTube Studio instead.)")
        except StudioError as e:
            msg = f"The upload didn't happen: {e}"
        except Exception as e:
            log.exception("studio: upload failed")
            msg = f"The upload didn't happen ({type(e).__name__}: {e})."
        if not wait:
            _notify(msg)
        return msg

    if wait:
        return run()
    t = threading.Thread(target=run, name="youtube-studio-upload", daemon=True)
    _threads["upload"] = t
    t.start()
    first = "" if TOKEN_FILE.exists() else (" A Google sign-in page will open first: sign in with the channel's "
                                            "account and allow 'Manage your YouTube videos'.")
    return (f"Uploading '{meta['title']}' to YouTube as a PRIVATE video in the background; it won't be public."
            f"{first} I'll say when it's done.")


# ---------------------------------------------------------------- 8. autopilot
# The owner's standing choice (2026-11-28): make and upload the day's Shorts without asking. Each one still gets the
# originality check, an editor's review of the script and a few file checks; anything that fails is kept, not uploaded.
AUTO_LOCK = DATA / "youtube_autopilot.lock"
AUTO_GAP = 3600         # seconds between auto videos while the day is on schedule
CATCHUP_GAP = 1200      # ... while it's behind (JARVIS or the PC was off at a video's time)
AUTO_RETRY_GAP = 900    # seconds before trying again after an attempt that failed
AUTO_EXTRA_TRIES = 6    # failed attempts allowed a day on top of the daily number
UPLOAD_TRIES = 3        # tries to upload a made-and-checked video before making another instead
TOPUP_GAP = 1800        # seconds between the end-of-day extra videos
BEHIND_AT = (20, 0)     # when to tell the owner that today's regular videos aren't all up yet
OPEN_FROM = (5, 0)      # "open" schedule: using the laptop before this doesn't start the day (a late night)
OPEN_LATEST = (12, 0)   # ... and if JARVIS runs but nobody has used the laptop by this time, it starts anyway
OPEN_IDLE = 120         # seconds since the last key or mouse input that still count as using the laptop

PICK_PROMPT = """You choose the next video for a faceless YouTube channel about {niche}, in {language}, making
YouTube Shorts. The channel promise is: {channel_promise}
Pick ONE evergreen, factual topic that helps curious viewers use an AI tool or workflow, understand technology in
everyday life, or learn a well-supported business idea behind AI or technology. Prefer a specific question with clear
viewer value, supported by today's research and credible sources. RPM figures in social-media niche lists are
unverified estimates and do not predict Shorts earnings; never promise income or present those figures as facts.
Rules: no breaking news, rumours, leaks or unreleased products; no prices, deals or investment tips; no medical,
legal or financial advice; no politics; no claims about real, named people; nothing that needs this week's facts to
be right. It must NOT repeat or closely overlap a video already made:
{done}

Today's research (use an idea only if it fits the rules):
{ideas}

Reply with ONLY a JSON object: {{"topic": "the topic in under 12 words", "angle": "our own take in one sentence"}}"""

REVIEW_PROMPT = """You are the standards editor of a YouTube channel about {niche}. The channel promise is:
{channel_promise}
This Short will be published
automatically, with nobody else checking it. Check the script and reply with ONLY a JSON object:
{{"ok": true or false, "problems": ["each serious problem in one short sentence"]}}
Set ok to false only for serious problems: a claim that is likely false or misleading, a made-up number or quote, an
unsupported RPM or income promise, medical, legal or financial advice, hateful, sexual or dangerous content, a title
or hook the video doesn't deliver, a title or description that says something is available or happening now when the
script describes research, a prototype or a plan, a description that misstates what the video is about, or a key
factual claim that is unsupported by the listed sources. Also reject an empty or clearly irrelevant source list and a
topic that does not fit the channel promise. Style preferences are not problems.

Title: {title}
Narration:
{narration}
Description: {description}
Sources: {sources}"""


def autopilot_enabled() -> bool:
    """On/off as the owner last said ("autopilot on/off"), else JARVIS_STUDIO_AUTOPILOT in .env."""
    if not AI_VIDEO_CONTENT_ENABLED:
        return False
    saved = _state().get("autopilot", {}).get("enabled")
    if saved is not None:
        return bool(saved)
    return (_key("JARVIS_STUDIO_AUTOPILOT") or "off").lower() in ("on", "1", "true", "yes")


def auto_per_day() -> int:
    try:
        n = int(_key("JARVIS_STUDIO_AUTOPILOT_PER_DAY") or 3)
    except ValueError:
        n = 3
    return max(0, min(n, daily_limit()))


def auto_times() -> list[tuple[int, int]]:
    """The earliest time of day for each auto video (JARVIS_STUDIO_AUTOPILOT_TIMES, e.g. 09:00,14:00,19:00)."""
    out = []
    for part in re.split(r"[,;\s]+", _key("JARVIS_STUDIO_AUTOPILOT_TIMES") or "09:00,14:00,19:00"):
        m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", part.strip())
        if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
            out.append((int(m.group(1)), int(m.group(2))))
    return sorted(set(out)) or [(9, 0), (14, 0), (19, 0)]


def auto_on_open() -> bool:
    """JARVIS_STUDIO_AUTOPILOT_TIMES=open: the day's Shorts start when the owner first uses the laptop that day."""
    return (_key("JARVIS_STUDIO_AUTOPILOT_TIMES") or "").strip().lower() in ("open", "on open", "first open")


def auto_gap() -> int:
    """Seconds between the regular auto videos (JARVIS_STUDIO_AUTOPILOT_GAP in minutes, default 60)."""
    return 60 * _int_key("JARVIS_STUDIO_AUTOPILOT_GAP", AUTO_GAP // 60, 10, 240)


def auto_visibility() -> str:
    v = (_key("JARVIS_STUDIO_AUTOPILOT_VISIBILITY") or "public").lower()
    return v if v in ("public", "unlisted", "private") else "public"


def _int_key(name: str, default: int, low: int, high: int) -> int:
    try:
        n = int(_key(name) or default)
    except ValueError:
        n = default
    return max(low, min(n, high))


def _time_key(name: str, default: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", (_key(name) or default).strip())
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return int(m.group(1)), int(m.group(2))
    h, mm = default.split(":")
    return int(h), int(mm)


def auto_topup() -> int:
    """Extra Shorts the autopilot may add at the end of the day, on top of the regular ones and the daily limit
    (JARVIS_STUDIO_AUTOPILOT_TOPUP, at most 3), so capacity left over isn't wasted."""
    return _int_key("JARVIS_STUDIO_AUTOPILOT_TOPUP", 0, 0, 3)


def topup_time() -> tuple[int, int]:
    return _time_key("JARVIS_STUDIO_AUTOPILOT_TOPUP_AT", "21:00")


def _at(now: _dt.datetime, hm: tuple[int, int]) -> _dt.datetime:
    return now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)


def _in_use() -> bool:
    """Someone is using the laptop now: unlocked, with keyboard or mouse input in the last OPEN_IDLE seconds."""
    try:
        import telegram_bot
        return not telegram_bot.screen_locked() and telegram_bot.idle_seconds() < OPEN_IDLE
    except Exception:
        return True  # can't tell: JARVIS running counts


def _note_open(now: _dt.datetime) -> None:
    """For the "open" schedule: remember when the owner first used the laptop today (from OPEN_FROM)."""
    has_due_long = any(e.get("status") != "uploaded" and e.get("date", "") <= now.date().isoformat()
                       for e in _long_schedules())
    if not (auto_on_open() or has_due_long) or now < _at(now, OPEN_FROM):
        return
    today = now.date().isoformat()
    if _auto().get("opened_day") == today or not _in_use():
        return
    _auto_save(opened_day=today, opened_at=now.isoformat(timespec="seconds"))
    log.info("studio autopilot: the laptop's first use today; the day's Shorts start now")


def _day_start(now: _dt.datetime) -> _dt.datetime:
    """When the "open" schedule's first video is due: the day's first use of the laptop, else OPEN_LATEST."""
    a = _auto()
    if a.get("opened_day") == now.date().isoformat():
        try:
            return _dt.datetime.fromisoformat(a["opened_at"])
        except (KeyError, TypeError, ValueError):
            pass
    return _at(now, OPEN_LATEST)


def _auto() -> dict:
    return _state().get("autopilot", {})


def _long_schedules() -> list[dict]:
    schedules = _auto().get("long_schedule", [])
    return schedules if isinstance(schedules, list) else []


def schedule_long(which: str, day: str) -> str:
    """Queue a finished long video for public release on a day, after first laptop use."""
    if not AI_VIDEO_CONTENT_ENABLED:
        raise StudioError(NO_AI_CONTENT_MESSAGE)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or ""):
        raise StudioError("Give the release date as YYYY-MM-DD.")
    try:
        scheduled_day = _dt.date.fromisoformat(day)
    except ValueError:
        raise StudioError("That release date isn't valid; use YYYY-MM-DD.") from None
    if scheduled_day < _dt.date.today():
        raise StudioError("The release date must be today or later.")
    project = find(which)
    if not project:
        raise StudioError(f"I couldn't find the long-video project '{which}'.")
    script = read_json(project / "script.json", {})
    meta = read_json(project / "meta.json", {})
    if script.get("format") != "long" and meta.get("format") != "long":
        raise StudioError(f"'{project.name}' isn't a long-video project.")
    if not (project / "video.mp4").is_file() or not meta.get("title"):
        raise StudioError(f"'{project.name}' isn't finished yet; finish making it before scheduling its release.")
    if meta.get("youtube_id"):
        raise StudioError(f"'{project.name}' is already uploaded.")
    schedules = _long_schedules()
    existing = next((e for e in schedules if e.get("slug") == project.name and e.get("status") != "uploaded"),
                    None)
    if existing:
        raise StudioError(f"'{project.name}' is already scheduled for {existing.get('date', 'a date')}.")
    schedules.append({"slug": project.name, "date": day, "status": "scheduled", "attempts": 0})
    _auto_save(long_schedule=schedules)
    return (f"Scheduled '{meta['title']}' for public release on {day}, after you first use the laptop that day. "
            "That day's Shorts will wait until the long video is released.")


def _auto_save(**values) -> None:
    with _lock:
        st = _state()
        st.setdefault("autopilot", {}).update(values)
        write_json(STATE_FILE, st)


def _auto_entries(day: str) -> list[dict]:
    """Today's real attempts (dry runs don't count)."""
    return [e for e in _auto().get("log", []) if e.get("day") == day and not e.get("dry")]


def _pending_long_schedules(now: _dt.datetime) -> list[dict]:
    if not AI_VIDEO_CONTENT_ENABLED:
        return []
    today = now.date().isoformat()
    return sorted((e for e in _long_schedules()
                   if e.get("status") != "uploaded" and e.get("date", "") <= today),
                  key=lambda e: e.get("date", ""))


def _next_scheduled_long(now: _dt.datetime) -> tuple[dict, _dt.datetime] | None:
    pending = _pending_long_schedules(now)
    if not pending:
        return None
    entry = pending[0]
    due = _day_start(now)
    if entry.get("attempt_day") == now.date().isoformat():
        if int(entry.get("attempts", 0)) >= AUTO_EXTRA_TRIES:
            return entry, now.replace(hour=23, minute=59, second=59, microsecond=0)
        if entry.get("last_attempt"):
            try:
                retry_at = _dt.datetime.fromisoformat(entry["last_attempt"]) + _dt.timedelta(
                    seconds=AUTO_RETRY_GAP)
                due = max(due, retry_at)
            except (TypeError, ValueError):
                log.warning("invalid retry time for scheduled long video %s", entry.get("slug", ""))
    return entry, due


def _update_long_schedule(entry: dict, **values) -> None:
    with _lock:
        st = _state()
        autopilot = st.setdefault("autopilot", {})
        schedules = autopilot.setdefault("long_schedule", [])
        target = next((e for e in schedules if e.get("slug") == entry.get("slug")
                       and e.get("date") == entry.get("date")), None)
        if target is None:
            raise StudioError("The scheduled long video was removed before its upload could finish.")
        target.update(values)
        write_json(STATE_FILE, st)


def _auto_record(entry: dict) -> None:
    with _lock:
        st = _state()
        a = st.setdefault("autopilot", {})
        keep = (_dt.date.today() - _dt.timedelta(days=14)).isoformat()
        log_ = [e for e in a.get("log", []) if e.get("day", "") >= keep and e.get("at") != entry["at"]]
        a["log"] = log_ + [entry]
        write_json(STATE_FILE, st)


def auto_next(now: _dt.datetime | None = None) -> _dt.datetime | None:
    """When the next auto video is due (maybe already), or None: off, or today's are done."""
    now = now or _dt.datetime.now()
    regular, extra = auto_per_day(), auto_topup()
    if not autopilot_enabled() or regular + extra == 0 or _pending_long_schedules(now):
        return None
    entries = _auto_entries(now.date().isoformat())
    uploaded = sum(1 for e in entries if e.get("ok"))
    late = _at(now, topup_time())
    # The regular videos; then, from the top-up time, the extras. The autopilot's own uploads and attempts count,
    # not every video made today: one that failed its checks, or the owner's own videos, mustn't use up the day.
    for topup in (False, True):
        cap = regular + (extra if topup else 0)
        if uploaded < cap and len(entries) < cap + AUTO_EXTRA_TRIES:
            break
        if not extra:
            return None
    else:
        return None
    on_open = not topup and auto_on_open()
    if topup:
        due, gap = late, TOPUP_GAP
    elif on_open:
        due, gap = _day_start(now), auto_gap()
    else:
        times = auto_times()
        due, gap = _at(now, times[min(uploaded, len(times) - 1)]), auto_gap()
    if entries:
        last = _dt.datetime.fromisoformat(entries[-1]["at"])
        if not entries[-1].get("ok"):
            gap = AUTO_RETRY_GAP
        elif not topup and not on_open and due <= last:
            gap = min(gap, CATCHUP_GAP)  # this one's time had passed before the last one started: catch up
        due = max(due, last + _dt.timedelta(seconds=gap))
    return due


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word


STOP = set("how why what when does do the a an and or of to in on for with your you my is are it its this that "
           "really actually explained secret science behind work works".split())


def _content(text: str) -> set[str]:
    return {_stem(w) for w in _words(text) if w not in STOP and len(w) > 2}


def _clash(topic: str, done: list[str]) -> str:
    """The made video this topic overlaps (most of its key words), or ""."""
    mine = _content(topic)
    for d in done:
        theirs = _content(d)
        shared = mine & theirs
        if len(shared) >= 2 and len(shared) >= 0.5 * min(len(mine), len(theirs)):
            return d
    return ""


def _done_topics() -> list[str]:
    out = []
    for p in projects():
        data = read_json(p / "script.json", {})
        out += [t for t in (data.get("title"), data.get("topic")) if t]
    return list(dict.fromkeys(out))


def _auto_topic() -> tuple[str, str]:
    today = _dt.date.today().isoformat()
    a = _auto()
    ideas = a.get("ideas", "") if a.get("ideas_day") == today else ""
    if not ideas:
        try:
            ideas = research()  # once a day: one YouTube search plus this week's news, saved in _research
        except Exception as e:
            ideas = f"(no research today: {e})"
        _auto_save(ideas=ideas[:6000], ideas_day=today)
    done = _done_topics()
    feedback = ""
    for _ in range(4):
        reply = _complete(PICK_PROMPT.format(niche=niche(), language=language(), channel_promise=CHANNEL_PROMISE,
                                                  done="\n".join(f"- {d}" for d in done[:80]) or "(none yet)",
                                                  ideas=ideas[:5000]) + feedback, max_tokens=1500, timeout=90)
        try:
            d = _parse_json(reply)
        except ValueError:
            feedback = "\n\nReply with the JSON object only."
            continue
        topic, angle = _plain(d.get("topic"), 120), _plain(d.get("angle"), 300)
        clash = _clash(topic, done) if topic else "(empty)"
        if topic and not clash:
            return topic, angle
        feedback = f"\n\n'{topic}' overlaps a video already made ('{clash}'). Pick a clearly different topic."
    raise StudioError("couldn't pick a fresh topic")


def _auto_review(data: dict) -> list[str]:
    """The editor's pass: [] when the script is fine to publish, else the serious problems."""
    prompt = REVIEW_PROMPT.format(niche=niche(), channel_promise=CHANNEL_PROMISE, title=data["title"],
                                  narration="\n".join(s["narration"] for s in data["scenes"]) + "\n" + data["outro"],
                                  description=data["description"],
                                  sources="; ".join(f"{s['title']} ({s['url']})" for s in data["sources"]) or "none")
    for _ in range(2):
        try:
            d = _parse_json(_complete(prompt, max_tokens=1500, timeout=90))
        except ValueError:
            continue
        except Exception as e:
            return [f"the review couldn't run ({type(e).__name__})"]
        if str(d.get("ok")).lower() == "true":
            return []
        return [_plain(x, 200) for x in d.get("problems") or [] if _plain(x)] or ["the editor said no without a reason"]
    return ["the editor's reply was unreadable"]


def _auto_checks(project: Path, meta: dict) -> list[str]:
    problems = []
    video = project / "video.mp4"
    if not video.exists() or video.stat().st_size < 200_000:
        problems.append("the video file is missing or too small")
    secs = float(meta.get("seconds") or 0)
    if not 15 <= secs <= 90:
        problems.append(f"it runs {secs:.0f} s (a Short here is 15-90 s)")
    if not read_json(project / "script.json", {}).get("sources"):
        problems.append("it lists no sources")
    if not meta.get("title"):
        problems.append("it has no title")
    return problems


def _take_lock() -> bool:
    """One autopilot run at a time, also across processes (JARVIS and the command line)."""
    try:
        if AUTO_LOCK.exists() and time.time() - AUTO_LOCK.stat().st_mtime < 50 * 60:
            return False
        AUTO_LOCK.write_text(f"{os.getpid()} {time.strftime('%Y-%m-%d %H:%M:%S')}", encoding="utf-8")
        return True
    except OSError:
        return False


def _public_status(vid: str) -> str:
    """privacyStatus as the public sees it ("" when YouTube doesn't show it publicly)."""
    key = _key("YOUTUBE_API_KEY")
    if not key:
        return "?"
    q = urllib.parse.urlencode({"part": "status", "id": vid, "key": key})
    items = _http_json(f"{YT_API}/videos?{q}").get("items") or []
    _spend_units(1)
    return items[0]["status"].get("privacyStatus", "") if items else ""


def _watch_visibility(vid: str, title: str, wanted: str, waits=(180, 300, 600)) -> None:
    """Tell the owner if YouTube kept an auto-upload private (an API project Google hasn't audited can be)."""
    for w in waits:
        time.sleep(w)
        try:
            seen = _public_status(vid)
        except Exception:
            seen = "?"
        if seen in (wanted, "?"):
            return
    _notify(f"Autopilot: '{title}' was uploaded as {wanted}, but YouTube still isn't showing it publicly. If it's "
            f"stuck as private, publish it in YouTube Studio: https://studio.youtube.com/video/{vid}/edit")


def _ready_to_upload(now: _dt.datetime) -> Path | None:
    """A video an autopilot run made and checked (today or yesterday) but couldn't upload, e.g. the network or
    YouTube failed: the next run uploads it instead of making another. Given up after UPLOAD_TRIES."""
    log_ = [e for e in _auto().get("log", []) if not e.get("dry")]
    since = (now.date() - _dt.timedelta(days=1)).isoformat()
    for e in reversed(log_):
        name = e.get("ready")
        if not name or e.get("ok") or e.get("day", "") < since:
            continue
        if sum(1 for x in log_ if x.get("ready") == name) >= UPLOAD_TRIES:
            continue
        p = studio_dir() / name
        meta = read_json(p / "meta.json", {})
        if p.is_dir() and not meta.get("youtube_id") and not _auto_checks(p, meta):
            return p
    return None


def _scheduled_long_run(entry: dict, now: _dt.datetime) -> str:
    """Release one explicitly scheduled long video before the day's Shorts."""
    if not AI_VIDEO_CONTENT_ENABLED:
        _update_long_schedule(entry, status="cancelled_no_ai_content", error=NO_AI_CONTENT_MESSAGE[:300])
        msg = f"Scheduled long video '{entry.get('slug', 'long video')}' was not released. {NO_AI_CONTENT_MESSAGE}"
        _notify(msg)
        return msg
    attempt_day = now.date().isoformat()
    attempts = int(entry.get("attempts", 0)) if entry.get("attempt_day") == attempt_day else 0
    _update_long_schedule(entry, attempt_day=attempt_day, attempts=attempts + 1,
                          last_attempt=now.isoformat(timespec="seconds"), error="")
    project = studio_dir() / entry["slug"]
    try:
        script = read_json(project / "script.json", {})
        meta = read_json(project / "meta.json", {})
        if script.get("format") != "long" and meta.get("format") != "long":
            raise StudioError(f"'{entry['slug']}' is no longer a long-video project.")
        if not (project / "video.mp4").is_file() or not meta.get("title"):
            raise StudioError(f"'{entry['slug']}' is no longer ready to upload.")
        if meta.get("youtube_id"):
            raise StudioError(f"'{entry['slug']}' was uploaded outside the JARVIS schedule.")
        vid = _upload(project, meta, privacy="public")
        meta.update(youtube_id=vid, uploaded=_dt.datetime.now().isoformat(timespec="seconds"),
                    visibility="public, scheduled by JARVIS", channel=channel() or meta.get("channel", ""))
        write_json(project / "meta.json", meta)
        _update(project.name, status="uploaded", youtube=vid)
        _update_long_schedule(entry, status="uploaded", id=vid, completed_at=meta["uploaded"], error="")
        note = _set_thumbnail(vid, project)
        msg = (f"Scheduled long video '{meta['title']}' is on YouTube (public): "
               f"https://youtube.com/watch?v={vid}.{note}")
        threading.Thread(target=_watch_visibility, args=(vid, meta["title"], "public"),
                         name="youtube-long-visibility-check", daemon=True).start()
    except StudioError as e:
        error = str(e)
        _update_long_schedule(entry, error=error[:300])
        msg = (f"Scheduled long video '{entry['slug']}' wasn't released: {error}. "
               "Shorts are held until the long video is released.")
    except Exception as e:
        log.exception("studio: scheduled long-video upload failed")
        error = f"{type(e).__name__}: {e}"
        _update_long_schedule(entry, error=error[:300])
        msg = (f"Scheduled long video '{entry['slug']}' wasn't released ({error}). "
               "Shorts are held until the long video is released.")
    _notify(msg)
    return msg


def auto_run(now: _dt.datetime | None = None, upload: bool = True) -> str:
    """One auto video now: topic, script, review, make, checks, upload. Returns what happened (also notified)."""
    if not AI_VIDEO_CONTENT_ENABLED:
        return NO_AI_CONTENT_MESSAGE
    now = now or _dt.datetime.now()
    entry = {"day": now.date().isoformat(), "at": now.isoformat(timespec="seconds"), "ok": False}
    if not upload:
        entry["dry"] = True
    _auto_record(entry)  # counted before the work, so a crash can't retry in a tight loop
    _threads["make-auto"] = threading.current_thread()
    _auto_flag.on = True
    vid, wanted = "", auto_visibility()
    try:
        ready = _ready_to_upload(now) if upload else None
        if ready:  # made and checked by an earlier run whose upload failed: upload that, don't make another
            project, data = ready, read_json(ready / "script.json", {})
            data.setdefault("title", project.name)
            entry.update(topic=data.get("topic") or data["title"], slug=project.name)
            _update("_current", step="autopilot: uploading a video made earlier", title=data["title"])
            log.info("studio autopilot: uploading %s, made earlier but not uploaded yet", project.name)
        else:
            _update("_current", step="autopilot: choosing a topic", title="")
            topic, angle = _auto_topic()
            entry["topic"] = topic
            _update("_current", step="autopilot: researching and writing the script", title=topic)
            project, data = write_script(topic, "short", angle=angle)
            entry["slug"] = project.name
            problems = _auto_review(data)
            if problems:  # one more draft: the writer starts again, told what the editor found
                _update(project.name, status="held", error="; ".join(problems)[:300])
                log.info("studio autopilot: the editor held back %s (%s); writing it again", project.name, problems)
                fix = ((angle + " " if angle else "") + "Avoid what the editor found in a first draft: "
                       + "; ".join(problems))
                _update("_current", step="autopilot: rewriting after the editor's review", title=topic)
                project, data = write_script(topic, "short", angle=fix[:700])
                entry["slug"] = project.name
                problems = _auto_review(data)
            if problems:
                _update(project.name, status="held", error="; ".join(problems)[:300])
                raise StudioError(f"the editor held back '{data['title']}' ({'; '.join(problems)}). The script is "
                                  f"kept in {project.name}; nothing was made or uploaded")
            if not data.get("sources"):  # checked before the slow part: the video would only be thrown away
                _update(project.name, status="held", error="no sources")
                raise StudioError(f"the script for '{data['title']}' has no sources (the web search may be "
                                  f"blocking JARVIS for a while); nothing was made")
            _make("", "short", project, "", angle)
        meta = read_json(project / "meta.json", {})
        problems = _auto_checks(project, meta)
        if problems:
            raise StudioError(f"'{data['title']}' was made but not uploaded: {'; '.join(problems)}")
        if not upload:
            msg = f"Autopilot test run: '{data['title']}' is made and passed the checks; not uploaded ({project})."
        else:
            entry["ready"] = project.name  # if the upload fails, the next run uploads this one
            vid = _upload(project, meta, privacy=wanted)
            meta.update(youtube_id=vid, uploaded=_dt.datetime.now().isoformat(timespec="seconds"),
                        visibility=f"{wanted}, uploaded by the autopilot", channel=channel() or meta.get("channel", ""))
            write_json(project / "meta.json", meta)
            _update(project.name, status="uploaded", youtube=vid)
            entry.update(ok=True, id=vid, title=data["title"])
            note = _set_thumbnail(vid, project)
            msg = (f"Autopilot: '{data['title']}' is on YouTube ({wanted}): https://youtube.com/shorts/{vid}"
                   f"{note}")
    except StudioError as e:
        msg = f"Autopilot: no video this time: {e}."
        entry["error"] = str(e)[:300]
    except Exception as e:
        log.exception("studio autopilot: run failed")
        msg = f"Autopilot: no video this time ({type(e).__name__}: {e})."
        entry["error"] = msg[:300]
    finally:
        _auto_flag.on = False
        _threads.pop("make-auto", None)
        _update("_current", step="", title="")
        _auto_record(entry)
    nxt = auto_next()
    if upload and nxt:
        msg += f" Next one at {nxt:%H:%M}" + ("" if nxt.date() == _dt.date.today() else " tomorrow") + "."
    _notify(msg)
    if vid and wanted != "private":
        threading.Thread(target=_watch_visibility, args=(vid, entry.get("title", ""), wanted),
                         name="youtube-autopilot-check", daemon=True).start()
    return msg


# ---------------------------------------------------------------- 9. daily jobs: old video files, channel report
def keep_days() -> int:
    """Days an uploaded video's file stays on the PC (JARVIS_STUDIO_KEEP_DAYS, default 7; 0 keeps it for good)."""
    return _int_key("JARVIS_STUDIO_KEEP_DAYS", 7, 0, 3650)


def _recycle(path: Path) -> bool:
    import tidy
    return tidy.recycle([path]) == 1


def cleanup_uploaded(now: _dt.datetime | None = None) -> tuple[list[str], float]:
    """Send video.mp4 of videos uploaded more than keep_days() ago to the Recycle Bin. YouTube keeps the video; the
    script, thumbnail, sources and credits stay in the folder. Returns (projects cleaned, MB freed)."""
    days = keep_days()
    if not days:
        return [], 0.0
    now = now or _dt.datetime.now()
    cutoff = now - _dt.timedelta(days=days)
    names, mb = [], 0.0
    for p in projects():
        video, meta = p / "video.mp4", read_json(p / "meta.json", {})
        if not (meta.get("youtube_id") and meta.get("uploaded")) or not video.exists():
            continue
        try:
            if _dt.datetime.fromisoformat(str(meta["uploaded"])) > cutoff:
                continue
        except ValueError:
            continue
        size = video.stat().st_size / 1e6
        if _recycle(video):
            meta["video_removed"] = now.isoformat(timespec="seconds")
            write_json(p / "meta.json", meta)
            names.append(p.name)
            mb += size
    if names:
        log.info("studio: sent %d uploaded video files (%.0f MB) to the Recycle Bin: %s", len(names), mb, names)
    return names, mb


def report_time() -> tuple[int, int]:
    return _time_key("JARVIS_STUDIO_REPORT_TIME", "21:00")


def report_on() -> bool:
    return (_key("JARVIS_STUDIO_REPORT") or "on").lower() not in ("off", "0", "false", "no")


def _api_key() -> str:
    key = _key("YOUTUBE_API_KEY")
    if not key:
        raise StudioError("The channel numbers need YOUTUBE_API_KEY in .env (a YouTube Data API v3 key).")
    return key


def channel_stats() -> dict:
    """The channel's public numbers and its latest public videos' views and likes (3 quota units)."""
    name = channel()
    if not re.fullmatch(r"@[\w.\-]{3,30}", name):
        raise StudioError("Put the channel's @handle in .env as JARVIS_STUDIO_CHANNEL to get its numbers.")
    key = _api_key()
    try:
        q = urllib.parse.urlencode({"part": "snippet,statistics,contentDetails", "forHandle": name, "key": key})
        items = _http_json(f"{YT_API}/channels?{q}").get("items") or []
        _spend_units(1)
        if not items:
            raise StudioError(f"YouTube doesn't show a channel with the handle {name}.")
        ch, st = items[0], items[0].get("statistics", {})
        out = {"title": ch["snippet"]["title"], "handle": name,
               "subs": None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount") or 0),
               "views": int(st.get("viewCount") or 0), "videos": int(st.get("videoCount") or 0), "per_video": {}}
        uploads = ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
        if uploads:
            q = urllib.parse.urlencode({"part": "contentDetails", "playlistId": uploads, "maxResults": 50, "key": key})
            ids = [i["contentDetails"]["videoId"] for i in _http_json(f"{YT_API}/playlistItems?{q}").get("items") or []]
            _spend_units(1)
            if ids:
                q = urllib.parse.urlencode({"part": "snippet,statistics", "id": ",".join(ids), "key": key})
                for v in _http_json(f"{YT_API}/videos?{q}").get("items") or []:
                    s = v.get("statistics", {})
                    out["per_video"][v["id"]] = {"title": v["snippet"]["title"][:80],
                                                 "views": int(s.get("viewCount") or 0),
                                                 "likes": int(s.get("likeCount") or 0),
                                                 "comments": int(s.get("commentCount") or 0)}
                _spend_units(1)
        # the channel's own view total can lag by days; the videos' counts are fresher
        out["views"] = max(out["views"], sum(v["views"] for v in out["per_video"].values()))
        return out
    except urllib.error.HTTPError as e:
        raise StudioError(f"YouTube didn't give the channel numbers: {_yt_error(e)}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise StudioError(f"Couldn't reach YouTube for the channel numbers ({type(e).__name__}).") from None


def _signed(n: int) -> str:
    return f"+{n:,}" if n > 0 else (f"{n:,}" if n < 0 else "no change")


def _since(at: str, now: _dt.datetime) -> str:
    try:
        then = _dt.datetime.fromisoformat(at)
    except (TypeError, ValueError):
        return "since the last check"
    days = (now.date() - then.date()).days
    return "since yesterday" if days == 1 else ("since this morning" if days == 0 else f"since {then:%d %b}")


def channel_report(save: bool = False, now: _dt.datetime | None = None) -> str:
    """Subscribers, views and the best videos, with the change since the last daily report. save=True makes this
    the new daily report (what tomorrow's is compared with)."""
    now = now or _dt.datetime.now()
    s = channel_stats()
    reports = _state().get("stats", {}).get("reports", [])
    last = reports[-1] if reports else None
    who = f"{s['title']} ({s['handle']})"
    subs = "hidden" if s["subs"] is None else f"{s['subs']:,}"
    if last and last.get("subs") is not None and s["subs"] is not None:
        since = _since(last.get("at"), now)
        lines = [f"YouTube report for {who}: {subs} subscribers ({_signed(s['subs'] - last['subs'])} {since}), "
                 f"{s['views']:,} views ({_signed(s['views'] - int(last.get('views') or 0))}), {s['videos']} videos."]
        before = last.get("per_video", {})
        gains = sorted(((v["views"] - int(before.get(i, {}).get("views", 0)), i) for i, v in s["per_video"].items()),
                       reverse=True)
        top = [(g, i) for g, i in gains if g > 0][:3]
        if top:
            lines.append("Most watched " + since + ": " + "; ".join(
                f"'{s['per_video'][i]['title']}' {_signed(g)} views ({s['per_video'][i]['likes']} likes)"
                for g, i in top) + ".")
    else:
        lines = [f"YouTube report for {who}: {subs} subscribers, {s['views']:,} views, {s['videos']} videos."
                 + ("" if last else " This is the first count; the next report shows the change.")]
        top = sorted(s["per_video"].items(), key=lambda kv: kv[1]["views"], reverse=True)[:3]
        if top:
            lines.append("Most watched so far: " + "; ".join(
                f"'{v['title']}' {v['views']:,} views ({v['likes']} likes)" for _, v in top) + ".")
    if s["subs"] is not None and s["subs"] >= 1000:
        lines.append("(Past 1,000, YouTube rounds the public subscriber count, so small changes can show as none.)")
    if save:
        with _lock:
            st = _state()
            rs = st.setdefault("stats", {}).setdefault("reports", [])
            rs.append({"at": now.isoformat(timespec="seconds"), "subs": s["subs"], "views": s["views"],
                       "videos": s["videos"],
                       "per_video": {i: {"views": v["views"]} for i, v in s["per_video"].items()}})
            del rs[:-60]
            write_json(STATE_FILE, st)
    return " ".join(lines)


def _last_problem(day: str) -> str:
    failed = [e for e in _auto_entries(day) if not e.get("ok") and e.get("error")]
    return f" Last problem: {failed[-1]['error'][:200]}" if failed else ""


def _missed_note(now: _dt.datetime) -> str:
    """Once a day: yesterday's regular Shorts didn't all go up and the owner wasn't told that evening."""
    if not autopilot_enabled() or not auto_per_day():
        return ""
    day = (now.date() - _dt.timedelta(days=1)).isoformat()
    if _auto().get("behind_day") == day:
        return ""
    up = sum(1 for e in _auto_entries(day) if e.get("ok"))
    if up >= auto_per_day():
        return ""
    why = _last_problem(day) or " JARVIS wasn't running, or the laptop was asleep, at the upload times."
    return (f"Autopilot: yesterday only {up} of {auto_per_day()} Shorts went up.{why} Keep the laptop on and "
            "plugged in so JARVIS can make them.")


def daily_jobs(now: _dt.datetime | None = None) -> list[str]:
    """Run from the autopilot's loop: once a day, old uploaded video files go to the Recycle Bin; after the report
    time, the day's channel report goes to the owner (and Telegram). Returns what ran."""
    now = now or _dt.datetime.now()
    today, ran = now.date().isoformat(), []
    a = _auto()
    if a.get("cleanup_day") != today:
        _auto_save(cleanup_day=today)
        names, mb = cleanup_uploaded(now)
        if names:
            _auto_save(cleaned=a.get("cleaned", 0) + len(names), cleaned_mb=round(a.get("cleaned_mb", 0) + mb, 1))
            ran.append("cleanup")
        note = _missed_note(now)
        if note:
            _notify(note)
            ran.append("missed")
        a = _auto()
    if autopilot_enabled() and auto_per_day() and now >= _at(now, BEHIND_AT) and a.get("behind_day") != today:
        up = sum(1 for e in _auto_entries(today) if e.get("ok"))
        if up < auto_per_day():
            _auto_save(behind_day=today)
            nxt = auto_next(now)
            _notify(f"Autopilot: only {up} of {auto_per_day()} Shorts are up today. "
                    + (f"It tries again at {max(nxt, now):%H:%M} and keeps going until midnight, so keep the "
                       "laptop on, plugged in and awake tonight." if nxt and nxt.date() == now.date()
                       else "It has used all of today's tries.") + _last_problem(today))
            ran.append("behind")
            a = _auto()
    if (report_on() and now >= _at(now, report_time()) and a.get("report_day") != today
            and time.time() - float(a.get("report_try") or 0) > 1800):
        _auto_save(report_try=time.time())
        try:
            msg = channel_report(save=True, now=now)
        except StudioError as e:
            log.warning("studio: daily channel report failed: %s", e)
            return ran
        if a.get("cleaned"):
            msg += (f" Also sent {a['cleaned']} uploaded video file{'s' if a['cleaned'] != 1 else ''} older than "
                    f"{keep_days()} days ({a.get('cleaned_mb', 0):.0f} MB) to the Recycle Bin; they stay on YouTube.")
        _auto_save(report_day=today, cleaned=0, cleaned_mb=0)
        _notify(msg)
        ran.append("report")
    return ran


def _stay_awake(on: bool) -> None:
    """Keep Windows from sleeping while the autopilot works (a render or upload cut off by sleep is lost)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        es_continuous, es_system_required = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | (es_system_required if on else 0))
    except Exception:
        pass


class Autopilot:
    """Checks once a minute whether an auto video is due and makes it (JARVIS starts this at launch)."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="youtube-autopilot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self._stop.wait(120)  # let JARVIS finish starting first
        while not self._stop.is_set():
            for job in (daily_jobs, self.tick):
                try:
                    job()
                except Exception:
                    log.exception("studio autopilot: %s failed", job.__name__)
            self._stop.wait(60)

    def tick(self, now: _dt.datetime | None = None) -> str:
        now = now or _dt.datetime.now()
        _note_open(now)
        scheduled_long = _next_scheduled_long(now)
        if scheduled_long:
            entry, due = scheduled_long
            if now < due:
                return ""
            if entry.get("attempt_day") == now.date().isoformat() \
                    and int(entry.get("attempts", 0)) >= AUTO_EXTRA_TRIES:
                return ""
            if any(t.is_alive() for t in _threads.values()) or not _take_lock():
                return ""
            _stay_awake(True)
            try:
                return _scheduled_long_run(entry, now)
            finally:
                _stay_awake(False)
                AUTO_LOCK.unlink(missing_ok=True)
        due = auto_next(now)
        if due is None or now < due or not ffmpeg():
            return ""
        if any(t.is_alive() for t in _threads.values()):  # the owner's own video or upload goes first
            return ""
        if not _take_lock():
            return ""
        _stay_awake(True)
        try:
            return auto_run(now)
        finally:
            _stay_awake(False)
            AUTO_LOCK.unlink(missing_ok=True)


AUTOPILOT = Autopilot()


def autopilot_switch(on: bool) -> str:
    if not AI_VIDEO_CONTENT_ENABLED:
        _auto_save(enabled=False)
        return autopilot_status()
    _auto_save(enabled=bool(on))
    return autopilot_status()


def _schedule_text() -> str:
    gap = auto_gap() // 60
    if auto_on_open():
        return (f"starting when you first use the laptop each day (from {OPEN_FROM[0]:02}:{OPEN_FROM[1]:02}; at "
                f"{OPEN_LATEST[0]:02}:{OPEN_LATEST[1]:02} if JARVIS is running but nobody has used it yet), {gap} "
                f"minutes apart")
    times = ", ".join(f"{h:02}:{m:02}" for h, m in auto_times()[:max(1, auto_per_day())])
    return f"from {times} ({gap} minutes apart at least)"


def autopilot_status() -> str:
    if not AI_VIDEO_CONTENT_ENABLED:
        return (f"The YouTube autopilot is disabled by your no-AI-content preference. "
                f"{NO_AI_CONTENT_MESSAGE}")
    if not autopilot_enabled():
        status = (f"The YouTube autopilot is off. When on, it makes and uploads {auto_per_day()} Shorts a day "
                  f"({auto_visibility()}) {_schedule_text()}.")
        for entry in _long_schedules():
            if entry.get("status") != "uploaded":
                meta = read_json(studio_dir() / entry.get("slug", "") / "meta.json", {})
                status += (f" Long video '{meta.get('title') or entry.get('slug', 'long video')}' is scheduled for "
                           f"{entry.get('date')} at first laptop use.")
        return status
    today = _dt.date.today().isoformat()
    done = [e for e in _auto_entries(today) if e.get("ok")]
    failed = [e for e in _auto_entries(today) if not e.get("ok") and e.get("error")]
    nxt = auto_next()
    parts = [f"The YouTube autopilot is on: {auto_per_day()} Shorts a day, uploaded as {auto_visibility()}, "
             f"{_schedule_text()}; after a failed try it tries again in {AUTO_RETRY_GAP // 60} minutes, up to "
             f"{AUTO_EXTRA_TRIES} failed tries a day."]
    if auto_topup():
        parts.append(f"From {topup_time()[0]:02}:{topup_time()[1]:02} it adds up to {auto_topup()} more if the day "
                     f"left room (it publishes each as soon as it's made).")
    parts.append(f"Today: {len(done)} uploaded" + (": " + "; ".join(f"'{e.get('title', '')}'" for e in done)
                                                    if done else "") + ".")
    if failed:
        parts.append(f"Last problem: {failed[-1]['error'][:200]}")
    now = _dt.datetime.now()
    long_job = _next_scheduled_long(now)
    if long_job:
        entry, due = long_job
        meta = read_json(studio_dir() / entry.get("slug", "") / "meta.json", {})
        title = meta.get("title") or entry.get("slug", "long video")
        parts.append(f"Long video '{title}' is scheduled for {entry.get('date')} and goes public before that day's "
                     "Shorts.")
        if entry.get("attempt_day") == today and int(entry.get("attempts", 0)) >= AUTO_EXTRA_TRIES:
            parts.append("Next: long-video retries resume tomorrow; Shorts are held until release.")
        elif due > now:
            parts.append(f"Next: long video at {due:%H:%M}; Shorts follow after release.")
        else:
            parts.append("Next: long video first; Shorts follow after release.")
    elif nxt and nxt > now and auto_on_open() and _auto().get("opened_day") != today:
        parts.append(f"Next: as soon as you use the laptop ({nxt:%H:%M} at the latest).")
    else:
        parts.append(f"Next: {nxt:%H:%M}." if nxt else "Done for today.")
    future_longs = [e for e in _long_schedules()
                    if e.get("status") != "uploaded" and e.get("date", "") > today]
    for entry in sorted(future_longs, key=lambda e: e.get("date", "")):
        meta = read_json(studio_dir() / entry.get("slug", "") / "meta.json", {})
        parts.append(f"Long video '{meta.get('title') or entry.get('slug', 'long video')}' is queued for "
                     f"{entry.get('date')} at first laptop use.")
    return " ".join(parts)


# ---------------------------------------------------------------- the tool
def youtube_studio(action: str = "status", topic: str = "", format: str = "", which: str = "", reference: str = "",
                   angle: str = "", date: str = "") -> str:
    action = (action or "status").lower()
    try:
        if action == "research":
            return research(topic, format)
        if action == "script":
            return script(topic, format, reference, angle)
        if action == "make":
            return make(topic, format, which, reference, angle)
        if action == "open":
            return open_project(which)
        if action == "upload_private":
            return upload_private(which)
        if action == "schedule_long":
            return schedule_long(which, date)
        if action == "autopilot":
            return autopilot_status()
        if action in ("autopilot_on", "autopilot_off"):
            return autopilot_switch(action == "autopilot_on")
        if action in ("stats", "analytics", "subscribers"):
            return channel_report()
        return status_text()
    except StudioError as e:
        return str(e)


def _cli(argv: list[str]) -> None:
    import argparse
    import sys
    from dotenv import load_dotenv
    load_dotenv(HERE / ".env")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    p = argparse.ArgumentParser(prog="youtube_studio", description="JARVIS YouTube studio")
    p.add_argument("action", choices=["research", "script", "make", "status", "open", "upload", "autopilot",
                                      "schedule_long", "stats", "cleanup"])
    p.add_argument("topic", nargs="?", default="")
    p.add_argument("--long", action="store_true", help="a 6-8 minute 1920x1080 video instead of a Short")
    p.add_argument("--which", default="", help="an existing project (folder name or words from it)")
    p.add_argument("--date", default="", help="long-video release date (YYYY-MM-DD), at first laptop use")
    p.add_argument("--reference", default="", help="a transcript or link, used as research notes only")
    p.add_argument("--angle", default="")
    p.add_argument("--no-upload", action="store_true", help="autopilot now: make and check, but don't upload")
    a = p.parse_args(argv)
    try:  # a title with a character the console can't show (U+2011) mustn't crash after the work is done
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    fmt = "long" if a.long else ""
    if a.action == "make":
        print(make(a.topic, fmt, a.which, a.reference, a.angle, wait=True))
    elif a.action == "upload":
        print(upload_private(a.which or a.topic, wait=True))
    elif a.action == "research":
        print(research(a.topic, fmt))
    elif a.action == "script":
        print(script(a.topic, fmt, a.reference, a.angle))
    elif a.action == "open":
        print(open_project(a.which or a.topic))
    elif a.action == "autopilot":  # autopilot [status|on|off|now]
        sub = (a.topic or "status").lower()
        if sub in ("on", "off"):
            print(autopilot_switch(sub == "on"))
        elif sub == "now":
            if not _take_lock():
                print("An autopilot run is already going.")
                return
            try:
                print(auto_run(upload=not a.no_upload))
            finally:
                AUTO_LOCK.unlink(missing_ok=True)
        else:
            print(autopilot_status())
    elif a.action == "schedule_long":
        try:
            print(schedule_long(a.which or a.topic, a.date))
        except StudioError as e:
            print(str(e))
    elif a.action == "stats":
        print(channel_report())
    elif a.action == "cleanup":
        names, mb = cleanup_uploaded()
        print(f"Sent {len(names)} uploaded video files ({mb:.0f} MB) to the Recycle Bin." if names else
              f"No uploaded video file is older than {keep_days()} days.")
    else:
        print(status_text())


if __name__ == "__main__":
    import sys
    _cli(sys.argv[1:])
