"""Claude (Anthropic) as one of JARVIS's brains.

brain.py talks to every provider in OpenAI's chat format. ClaudeClient looks like an OpenAI client to it
(client.chat.completions.create / with_options) but calls Claude through Anthropic's own SDK: it translates the
messages, tools and screenshots on the way in, the reply on the way out, and Anthropic's errors into the OpenAI error
types brain.py already fails over on.

Setup: ANTHROPIC_API_KEY in .env (the owner creates it at console.anthropic.com and adds credit). It is paid per
token, so Claude only answers the owner's own live requests (JARVIS_CLAUDE: telegram = from the phone, the default;
owner = every request of the owner's; backup = only when the free models fail; off), never guests, routines or
background jobs, and CLAUDE_DAILY_BUDGET_USD (default 2) caps a day's estimated spend.
Thinking blocks are never sent back: JARVIS rebuilds its system prompt and tool list every request, and Claude's
history-editing check rejects replayed thinking after such edits.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
import threading
import time

from settings import DATA, env, log, read_json, write_json

DEFAULT_MODEL = "claude-opus-5-5"
API_URL = "https://api.anthropic.com"  # set explicitly, so an ANTHROPIC_BASE_URL in the environment is never used
OWNER_ORIGINS = {"user", "follow_up", "telegram"}
MIN_TOKENS = 16000  # room for adaptive thinking plus the answer (only what's generated is billed)
# $ per million tokens (input, output), for the daily budget estimate. Unknown models are priced like Opus.
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
          "claude-fable-5-2": (8.0, 40.0)}
USAGE_FILE = DATA / "claude_usage.json"
_usage_lock = threading.Lock()
_STOP = {"end_turn": "stop", "tool_use": "tool_calls", "max_tokens": "length", "refusal": "content_filter",
         "stop_sequence": "stop", "pause_turn": "stop"}


def key() -> str:
    return env("ANTHROPIC_API_KEY")


def mode() -> str:
    m = env("JARVIS_CLAUDE", "telegram").lower()
    return m if m in ("telegram", "owner", "backup", "off") else "telegram"


def allowed(origin: str) -> bool:
    """May a request from this origin use (paid) Claude at all?"""
    m = mode()
    if m == "off" or origin not in OWNER_ORIGINS:
        return False
    return m != "telegram" or origin == "telegram"


def first(origin: str) -> bool:
    """Should Claude be asked before the free models for this request?"""
    return allowed(origin) and mode() in ("telegram", "owner")


def budget() -> float:
    try:
        return max(0.0, float(env("CLAUDE_DAILY_BUDGET_USD", "2")))
    except ValueError:
        return 2.0


def spent_today() -> float:
    data = read_json(USAGE_FILE, {})
    return float(data.get("usd", 0.0)) if data.get("day") == _dt.date.today().isoformat() else 0.0


def _record(model: str, usage) -> float:
    price_in, price_out = PRICES.get(model, PRICES[DEFAULT_MODEL])
    fresh = getattr(usage, "input_tokens", 0) or 0
    written = getattr(usage, "cache_creation_input_tokens", 0) or 0
    read = getattr(usage, "cache_read_input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0
    usd = (fresh * price_in + written * price_in * 1.25 + read * price_in * 0.1 + out * price_out) / 1e6
    with _usage_lock:
        today = _dt.date.today().isoformat()
        data = read_json(USAGE_FILE, {})
        if data.get("day") != today:
            data = {"day": today, "usd": 0.0, "requests": 0}
        data["usd"] = round(data["usd"] + usd, 6)
        data["requests"] = data.get("requests", 0) + 1
        write_json(USAGE_FILE, data)
    log.info("claude %s: %d in (+%d cached, %d cache-written), %d out, ~$%.4f", model, fresh, read, written, out, usd)
    return usd


def _tool_id(value) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]", "_", str(value or ""))[:64]
    return s or "call_" + hashlib.md5(repr(value).encode()).hexdigest()[:12]


def _user_blocks(content) -> list:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content.strip() else []
    blocks = []
    for part in content or []:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind == "text" and str(part.get("text") or "").strip():
            blocks.append({"type": "text", "text": part["text"]})
        elif kind == "image_url":
            url = str((part.get("image_url") or {}).get("url") or "")
            m = re.match(r"data:(image/[\w.+-]+);base64,(.*)", url, re.S)
            if m:
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": m.group(1),
                                                           "data": m.group(2)}})
            elif url.startswith("http"):
                blocks.append({"type": "image", "source": {"type": "url", "url": url}})
    return blocks


def to_anthropic(messages: list) -> tuple[str, list]:
    """OpenAI chat messages -> (system text, Anthropic messages): tool results merged into one user turn right after
    their tool calls, every tool call answered, alternating roles, a user turn first and last, a cache breakpoint on
    the last block."""
    system, out = [], []

    def push(role: str, blocks: list):
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for m in messages:
        role = m.get("role")
        if role == "system":
            if m.get("content"):
                system.append(str(m["content"]))
        elif role == "user":
            push("user", _user_blocks(m.get("content")))
        elif role == "assistant":
            blocks = []
            if isinstance(m.get("content"), str) and m["content"].strip():
                blocks.append({"type": "text", "text": m["content"]})
            for c in m.get("tool_calls") or []:
                fn = c.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    args = {}
                blocks.append({"type": "tool_use", "id": _tool_id(c.get("id")), "name": fn.get("name") or "tool",
                               "input": args if isinstance(args, dict) else {"value": args}})
            push("assistant", blocks)
        elif role == "tool":
            text = str(m.get("content") or "").strip() or "(no output)"
            push("user", [{"type": "tool_result", "tool_use_id": _tool_id(m.get("tool_call_id")), "content": text}])

    while out and out[0]["role"] != "user":  # the conversation must start with the user
        out.pop(0)
    fixed = []
    for i, msg in enumerate(out):
        if msg["role"] == "user":
            calls = [b["id"] for b in (fixed[-1]["content"] if fixed and fixed[-1]["role"] == "assistant" else [])
                     if b["type"] == "tool_use"]
            results = [b for b in msg["content"] if b["type"] == "tool_result" and b["tool_use_id"] in calls]
            stray = [{"type": "text", "text": f"[tool result] {b['content']}"} for b in msg["content"]
                     if b["type"] == "tool_result" and b["tool_use_id"] not in calls]
            have = {b["tool_use_id"] for b in results}
            missing = [{"type": "tool_result", "tool_use_id": c, "content": "No result (interrupted)."}
                       for c in calls if c not in have]
            rest = [b for b in msg["content"] if b["type"] != "tool_result"]
            msg = {"role": "user", "content": results + missing + stray + rest}
        elif any(b["type"] == "tool_use" for b in msg["content"]) and (i + 1 == len(out) or out[i + 1]["role"] != "user"):
            fixed.append(msg)  # tool calls with no answer at all: answer them
            msg = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": b["id"],
                                                "content": "No result (interrupted)."}
                                               for b in msg["content"] if b["type"] == "tool_use"]}
        fixed.append(msg)
    while fixed and fixed[-1]["role"] != "user":  # no prefill: the last turn is the user's
        fixed.pop()
    if not fixed:
        fixed = [{"role": "user", "content": [{"type": "text", "text": "(continue)"}]}]
    last = dict(fixed[-1]["content"][-1])
    last["cache_control"] = {"type": "ephemeral"}  # the tool loop's next step re-reads this prefix from cache
    fixed[-1]["content"][-1] = last
    return "\n\n".join(system), fixed


def _translate(e: Exception) -> Exception:
    """Anthropic SDK errors -> the OpenAI SDK errors brain.py fails over on (both SDKs use httpx2)."""
    import anthropic
    import openai
    if isinstance(e, anthropic.APITimeoutError):
        return openai.APITimeoutError(request=e.request)
    if isinstance(e, anthropic.APIConnectionError):
        return openai.APIConnectionError(message=str(e), request=e.request)
    if isinstance(e, anthropic.APIStatusError):
        cls = {400: openai.BadRequestError, 401: openai.AuthenticationError, 403: openai.PermissionDeniedError,
               404: openai.NotFoundError, 409: openai.ConflictError, 422: openai.UnprocessableEntityError,
               429: openai.RateLimitError}.get(e.status_code)
        cls = cls or (openai.InternalServerError if e.status_code >= 500 else openai.APIStatusError)
        return cls(e.message, response=e.response, body=e.body)
    return e


class ClaudeClient:
    """Duck-types the parts of openai.OpenAI that brain.py uses."""

    def __init__(self, api_key: str = "", *, timeout=None, sdk=None, base_url: str = API_URL):
        if sdk is None:
            import anthropic
            sdk = anthropic.Anthropic(api_key=api_key, base_url=base_url, max_retries=0,
                                      timeout=timeout or anthropic.Timeout(120.0, connect=6.0))
        self._sdk = sdk
        self.base_url = base_url
        self._dropped: dict[str, set] = {}  # optional request features a model rejected (effort, fallbacks)
        self.chat = type("Chat", (), {})()
        self.chat.completions = type("Completions", (), {})()
        self.chat.completions.create = self._create

    def __repr__(self) -> str:
        return f"ClaudeClient({self.base_url})"

    def with_options(self, *, timeout=None, **_):
        twin = ClaudeClient(sdk=self._sdk.with_options(timeout=timeout), base_url=self.base_url)
        twin._dropped = self._dropped
        return twin

    def _over_budget(self):
        cap = budget()
        if not cap or spent_today() < cap:
            return
        import httpx2
        import openai
        now = _dt.datetime.now()
        left = int((now.replace(hour=0, minute=1, second=0) + _dt.timedelta(days=1) - now).total_seconds())
        msg = (f"Claude's daily budget (${cap:.2f}, CLAUDE_DAILY_BUDGET_USD) is used up. "
               f"Please retry in {left // 3600}h{left % 3600 // 60}m0s")
        body = {"error": {"message": msg, "type": "rate_limit_error"}}
        raise openai.RateLimitError(msg, response=httpx2.Response(
            429, json=body, request=httpx2.Request("POST", f"{self.base_url}/v1/messages")), body=body)

    def _create(self, *, model: str, messages: list, max_tokens: int = 4096, tools=None, tool_choice=None, **_):
        from openai.types.chat import ChatCompletion
        self._over_budget()
        system, msgs = to_anthropic(messages)
        req = {"model": model, "max_tokens": max(max_tokens or 0, MIN_TOKENS), "messages": msgs}
        if system:
            req["system"] = [{"type": "text", "text": system}]
        if tools:
            req["tools"] = [{"name": t["function"]["name"], "description": t["function"].get("description", ""),
                             "input_schema": t["function"].get("parameters") or {"type": "object", "properties": {}}}
                            for t in tools if t.get("type") == "function"]
            req["tool_choice"] = {"type": "none" if tool_choice == "none" else "auto"}
        dropped = self._dropped.setdefault(model, set())
        for _ in range(3):
            extra = {}
            if "effort" not in dropped:
                extra["output_config"] = {"effort": env("CLAUDE_EFFORT", "medium").lower()}
            if "fallbacks" not in dropped:  # on a safety decline, Anthropic re-runs it on a fallback model
                extra.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            try:
                resp = self._sdk.beta.messages.create(**req, **extra)
                break
            except Exception as e:
                import anthropic
                text = str(getattr(e, "message", e)).lower()
                feature = None
                if "fallback" in text and "betas" in extra:
                    feature = "fallbacks"
                elif ("effort" in text or "output_config" in text) and "output_config" in extra:
                    feature = "effort"
                if isinstance(e, anthropic.BadRequestError) and feature:
                    log.info("claude %s doesn't take %s; sending without it", model, feature)
                    dropped.add(feature)
                    continue
                if isinstance(e, anthropic.BadRequestError) and "credit balance" in text:
                    log.warning("claude: the Anthropic account has no credit left (add credit at console.anthropic.com)")
                raise _translate(e) from None
        try:
            _record(model, resp.usage)
        except Exception:
            log.exception("claude usage record failed")
        blocks = list(resp.content or [])
        text = "".join(b.text for b in blocks if getattr(b, "type", "") == "text").strip()
        calls = [{"id": b.id, "type": "function",
                  "function": {"name": b.name, "arguments": json.dumps(b.input or {}, ensure_ascii=False)}}
                 for b in blocks if getattr(b, "type", "") == "tool_use"]
        finish = _STOP.get(resp.stop_reason or "", "stop")
        if calls and finish != "content_filter":
            finish = "tool_calls"
        message = {"role": "assistant", "content": text or None}
        if calls:
            message["tool_calls"] = calls
        return ChatCompletion.model_validate({
            "id": resp.id, "object": "chat.completion", "created": int(time.time()), "model": resp.model or model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}]})
