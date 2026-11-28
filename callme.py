"""JARVIS phones you: "call me in 20 minutes", "call me when Reliance goes above 1500", "call me with a reminder
to leave for the exam". It uses CallMeBot's free Telegram voice-call service: your phone rings in Telegram and a
voice reads the message (twice by default).

One-time setup: in Telegram open @CallMeBot_txtbot and send /start, which lets CallMeBot call you. JARVIS calls the
Telegram account in JARVIS_CALL_ME (.env: your @username or your phone number with country code, like +9198...),
or else the Telegram account paired with JARVIS, if it has a @username.

Privacy: the message text goes through CallMeBot (a free outside service, not part of Telegram) so it can be read
out on the call; nothing else is sent. Keep private details out of call messages. Calls only happen when you ask
(or a routine or price alert you set up asks); delayed calls are kept until JARVIS restarts.
"""
from __future__ import annotations

import html
import itertools
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from settings import env, log

URL = "https://api.callmebot.com/start.php"
LANG = env("JARVIS_CALL_LANG", "en-GB-Standard-B")
REPEAT = max(1, min(int(env("JARVIS_CALL_REPEAT", "2") or 2), 5))
MAX_TEXT = 250
MIN_GAP = 70              # seconds between calls (CallMeBot refuses two calls to one user within 65 s)
SETUP = ("Before I can call you: in Telegram, open @CallMeBot_txtbot and send /start (once). "
         "Then set JARVIS_CALL_ME in .env to your Telegram @username or phone number with country code, "
         "unless your Telegram account paired with JARVIS has a @username.")
_PROBLEM = re.compile(r"\b(?:error|not\s+authori[sz]ed|need\s+to\s+authori[sz]e|authori[sz]e\s+callmebot|invalid|"
                      r"blocked|too\s+many|wait\s+\d+|not\s+found|unknown\s+user|incorrect)\b", re.I)

_ids = itertools.count(1)
_timers: dict[int, tuple[threading.Timer, float, str]] = {}
_lock = threading.Lock()
_last = 0.0
_who = ""


def who() -> str:
    """Who to ring: JARVIS_CALL_ME, else the paired Telegram account's @username."""
    global _who
    target = env("JARVIS_CALL_ME")
    if target:
        target = target.strip()
        return target if target.startswith(("@", "+")) else ("+" + target if target.isdigit() else "@" + target)
    if _who:
        return _who
    try:
        import tools
        bot = tools.TELEGRAM
        if bot is not None and getattr(bot, "owner", None):
            name = (bot._api("getChat", {"chat_id": bot.owner}) or {}).get("username", "")
            if name:
                _who = "@" + name
    except Exception as e:
        log.info("call me: couldn't read the Telegram username (%s)", type(e).__name__)
    return _who


def _get(url: str, timeout: float = 30) -> tuple[int, str]:
    """One HTTP GET: (status, text). Separate so tests can replace it."""
    req = urllib.request.Request(url, headers={"User-Agent": "JARVIS"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(200_000).decode("utf-8", "replace")


# After "Autorization OK" CallMeBot still reports problems in its log text, e.g. "Error: FLOOD - Too many users making
# calls at this time. This call was skipped." (its free shared line is busy; seen 2026-11-28).
_FAILED = re.compile(r"\berror\s*:|\bFLOOD\b|call was skipped|not\s+authori[sz]ed|is not received", re.I)
_BUSY = re.compile(r"\bFLOOD\b|too many users|two calls to the same user", re.I)
BUSY_TRIES = 4            # tries in all when the free line is busy
BUSY_WAIT = 90            # seconds between those tries
BUSY_NOTE = "CallMeBot's free calling line is busy right now"


def _tell(message: str) -> None:
    try:
        import tools
        if tools.NOTIFY:
            tools.NOTIFY(message)
    except Exception:
        pass


def _retry(text: str, tries: int) -> None:
    time.sleep(BUSY_WAIT)
    result = call_now(text, tries)
    if result.startswith(BUSY_NOTE):
        return  # it tries again by itself
    _tell("The call got through on another try: your phone is ringing on Telegram." if result.startswith("Calling")
          else f"I couldn't call you: {result}")


def call_now(text: str, _tries: int = BUSY_TRIES) -> str:
    """Ring the owner now and read `text`. Returns what happened, in a sentence. When CallMeBot's free line is busy
    it tries again in the background (BUSY_TRIES in all, BUSY_WAIT apart) and says how it went."""
    global _last
    target = who()
    if not target:
        return SETUP
    text = re.sub(r"\s+", " ", (text or "").strip()) or "This is JARVIS calling, as you asked."
    if len(text) > MAX_TEXT:
        cut = text[:MAX_TEXT - 1]
        text = (cut.rsplit(" ", 1)[0] if " " in cut[-40:] else cut) + "…"
    with _lock:   # book the next free slot, then wait for it outside the lock
        now = time.time()
        slot = max(now, _last + MIN_GAP)
        _last = slot
    if slot > now:
        time.sleep(slot - now)
    url = URL + "?" + urllib.parse.urlencode({"user": target, "text": text, "lang": LANG, "rpt": REPEAT})
    try:
        status, body = _get(url)
    except OSError as e:
        log.warning("call me: CallMeBot unreachable (%s)", type(e).__name__)
        return f"I couldn't reach the calling service ({type(e).__name__})."
    body = re.sub(r"<(script|style)\b.*?</\1\s*>", " ", body, flags=re.S | re.I)  # analytics code, not the message
    plain = html.unescape(re.sub(r"<[^>]+>", " ", body))
    plain = re.sub(r"\s+", " ", plain).strip()
    # "Autorization OK" (CallMeBot's spelling) only means it will try; an "Error:" after it means the call didn't happen
    authorized = re.search(r"\bAuth?ori[sz]ation OK\b", plain, re.I)
    if status != 200 or _FAILED.search(plain) or (not authorized and _PROBLEM.search(plain)):
        log.warning("call me: CallMeBot said %s: %s", status, plain[:600])
        if _BUSY.search(plain) and _tries > 1:
            threading.Thread(target=_retry, args=(text, _tries - 1), name="call-me-retry", daemon=True).start()
            minutes = max(1, round((_tries - 1) * BUSY_WAIT / 60))
            return (f"{BUSY_NOTE} (too many calls), so I'll keep trying for about {minutes} minutes and tell you "
                    f"if it still can't get through.")
        m = re.search(r"\berror\s*:\s*(.{0,160})", plain, re.I)
        reason = (m.group(1) if m else plain[:160]) or str(status)
        hint = (" " + SETUP) if re.search(r"not\s+authori|is not received|not found|unknown user|incorrect",
                                          plain, re.I) else ""
        return f"The call didn't go through (CallMeBot: {reason.strip()}).{hint}"
    log.info("call me: call placed (%s)", plain[:300])
    return "Calling your phone on Telegram now."


def call_later(text: str, minutes: float) -> str:
    minutes = float(minutes or 0)
    if minutes <= 0:
        return call_now(text)
    if not who():
        return SETUP
    cid = next(_ids)
    due = time.time() + minutes * 60

    def fire():
        with _lock:
            _timers.pop(cid, None)
        result = call_now(text)
        if not result.startswith(("Calling", BUSY_NOTE)):  # busy: it keeps trying and reports by itself
            _tell(f"Scheduled call #{cid} failed: {result}")

    t = threading.Timer(minutes * 60, fire)
    t.daemon = True
    with _lock:
        _timers[cid] = (t, due, text)
    t.start()
    at = time.strftime("%H:%M", time.localtime(due))
    return (f"I'll call your phone at {at} (call #{cid}). It's kept until JARVIS restarts; for a fixed time or a "
            "daily call, ask for a routine that calls you.")


def call_me(action: str = "now", message: str = "", in_minutes: float = 0, which: str = "") -> str:
    action = (action or "now").lower().strip()
    if action in ("now", "call", "later", "schedule"):
        return call_later(message, in_minutes) if in_minutes else call_now(message)
    if action == "list":
        with _lock:
            items = sorted(_timers.items(), key=lambda kv: kv[1][1])
        if not items:
            return "No calls are waiting."
        return "Calls waiting:\n" + "\n".join(
            f"#{cid} at {time.strftime('%H:%M', time.localtime(due))}: {text[:80]}" for cid, (_, due, text) in items)
    if action == "cancel":
        w = (which or "").strip().lower()
        with _lock:
            if w in ("", "all", "every", "everything"):
                gone = list(_timers)
            else:
                m = re.search(r"\d+", w)
                gone = [cid for cid, (_, _, text) in _timers.items()
                        if (m and cid == int(m.group())) or (not m and w in text.lower())]
            for cid in gone:
                _timers.pop(cid)[0].cancel()
        return f"Cancelled {len(gone)} waiting call{'s' if len(gone) != 1 else ''}." if gone else "No call matches."
    if action == "status":
        target = who()
        return (f"Calls go to {target} on Telegram through CallMeBot." if target else SETUP) + \
            f" {len(_timers)} call(s) waiting."
    return f"Unknown call action '{action}'."
