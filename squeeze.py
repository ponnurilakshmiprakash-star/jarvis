"""Headroom inside JARVIS: big tool results take fewer tokens before they join the conversation.

Headroom (github.com/chopratejas/headroom, Apache 2.0, the headroom-ai package) compresses what goes to a language
model. JARVIS runs it in its lossless "agent" mode, on the laptop: a JSON list of 80 files becomes a compact table
(about 60% fewer tokens) with every row still there; logs, web pages and phone screens are left as they are, and
nothing is ever dropped, so there's never anything to fetch back. Fewer tokens mean quicker answers and more room in
small free tiers (Groq's 6,000 tokens a minute).

Privacy: Headroom is set to send nothing (no usage beacon, no update check: HEADROOM_OFFLINE) and to write nothing to
disk (HEADROOM_STATELESS: no copy of any tool output is kept). JARVIS_HEADROOM=off turns it off.
"""
from __future__ import annotations

import json
import os
import threading
import time

from settings import env, log

ENABLED = env("JARVIS_HEADROOM", "on").lower() not in ("off", "0", "false", "no")
MIN_CHARS = 1200   # smaller results aren't worth it (Headroom skips under ~250 tokens anyway)
MIN_SAVING = 0.10  # keep the original unless at least this share of tokens is saved
SKIP_MARKERS = ("Screen now:",)  # phone screen lists: brain._compact recognises and trims these itself
_PRIVATE_ENV = {"HEADROOM_OFFLINE": "1", "HEADROOM_TELEMETRY": "off", "HEADROOM_BEACON": "off", "DO_NOT_TRACK": "1",
                "HEADROOM_UPDATE_CHECK": "off", "HEADROOM_STATELESS": "1", "HEADROOM_CCR_BACKEND": "memory"}

_compress = None
_ready = threading.Event()  # set once Headroom is loaded and warmed up (the first call takes ~0.7 s)
_lock = threading.Lock()
stats = {"results": 0, "packed": 0, "tokens_before": 0, "tokens_after": 0}


def _load():
    global _compress
    os.environ.update(_PRIVATE_ENV)
    try:
        from headroom import compress
        compress(_conversation("warm-up", "list", json.dumps([{"n": i, "ok": True} for i in range(60)])),
                 model="gpt-4o", mode="agent")
        _compress = compress
        _ready.set()
        log.info("headroom ready (lossless tool-result packing)")
    except Exception as e:  # not installed, or broken: JARVIS works as before
        log.info("headroom isn't available (%s: %s); tool results go as they are", type(e).__name__, e)


def warm():
    """Load Headroom in the background, once."""
    if not ENABLED or _ready.is_set():
        return
    with _lock:
        if getattr(warm, "started", False):
            return
        warm.started = True
    threading.Thread(target=_load, name="headroom", daemon=True).start()


def _conversation(request: str, tool: str, text: str) -> list[dict]:
    return [{"role": "user", "content": request or "(request)"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_0", "type": "function", "function": {"name": tool, "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_0", "content": text}]


def _unwrap(text: str) -> str:
    """Headroom hands some packed tables back as a JSON string literal ("...\\n..."): the plain text is shorter."""
    if len(text) > 1 and text[0] == '"' and text[-1] == '"':
        try:
            value = json.loads(text)
            return value if isinstance(value, str) else text
        except ValueError:
            return text
    return text


def tool_result(tool: str, text: str, request: str = "") -> str:
    """The tool's output, packed losslessly if that saves enough; otherwise unchanged. Never waits for Headroom to
    load and never raises."""
    if not ENABLED or len(text) < MIN_CHARS or not _ready.is_set() or any(m in text for m in SKIP_MARKERS):
        return text
    started = time.perf_counter()
    try:
        result = _compress(_conversation(request, tool, text), model="gpt-4o", mode="agent")
        packed = _unwrap(str(result.messages[-1].get("content") or ""))
        before, after = result.tokens_before, result.tokens_after
    except Exception as e:
        log.info("headroom couldn't pack %s's result (%s)", tool, type(e).__name__)
        return text
    stats["results"] += 1
    if not packed or before <= 0 or after > before * (1 - MIN_SAVING) or len(packed) >= len(text):
        return text
    stats["packed"] += 1
    stats["tokens_before"] += before
    stats["tokens_after"] += after
    log.info("headroom: %s result %d -> %d tokens [%.0f ms]", tool, before, after,
             (time.perf_counter() - started) * 1000)
    return packed
