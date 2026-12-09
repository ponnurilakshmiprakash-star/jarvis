"""JARVIS phones you: "call me in 20 minutes", "call me when Reliance goes above 1500", "call me with a reminder
to leave for the exam". A voice reads the message (twice by default). Two ways to ring:

- Twilio (when TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER and JARVIS_CALL_PHONE are in .env): a real
  phone call to your number. Free trial credit, then paid per minute plus a monthly number; a trial account can
  only call numbers verified in the Twilio console, and its calls start with a short Twilio notice ("press any key").
  About a minute after the call JARVIS checks whether you answered and, if not, tells you what it was about.
- CallMeBot (free): a Telegram voice call. In Telegram open @CallMeBot_txtbot and send /start (once); JARVIS calls
  the Telegram account in JARVIS_CALL_ME (@username or +number), else the paired Telegram account's @username. Its
  free shared line is often busy ("FLOOD"), so JARVIS retries a few times.
- ntfy (free): not a call but an urgent alert that buzzes and pops up on your phone, anywhere with internet.
  Install the ntfy app, subscribe to a private topic name and put the same name in JARVIS_NTFY_TOPIC. JARVIS sends
  it when the call can't get through (CallMeBot busy or failing), or on its own when there's no Telegram account.
JARVIS_CALL_PROVIDER=auto (default: Twilio when set up, else CallMeBot, with ntfy as the fallback), or twilio,
callmebot or ntfy to use only that one.

Privacy: the message text goes through the calling service so it can be read out; nothing else is sent. Keep private
details out of call messages. Calls only happen when you ask (or a routine or price alert you set up asks); delayed
calls are kept until JARVIS restarts.
"""
from __future__ import annotations

import base64
import html
import itertools
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape as _xml, quoteattr as _attr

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


# ---------- Twilio: a real phone call ----------
TWILIO_API = "https://api.twilio.com/2010-04-01"
# A Twilio <Say> voice name (Polly.Brian, Alice...). JARVIS_CALL_VOICE is a different setting: the edge-tts voice
# answering.py speaks with on WhatsApp and Phone Link calls. A JARVIS_CALL_VOICE from before the split that holds a
# Twilio voice name is still used for calls, so an existing .env keeps working.
_TWILIO_VOICES = re.compile(r"^(polly\.|alice$|man$|woman$)", re.I)


def _pick_voice(new: str = "", old: str = "") -> tuple[str, str]:
    """(the Twilio voice, a log note or ""). `new` is TWILIO_VOICE, `old` the pre-split JARVIS_CALL_VOICE."""
    new, old = (new or "").strip(), (old or "").strip()
    if new:
        return new, ""
    if old and _TWILIO_VOICES.match(old):
        return old, (f"call me: JARVIS_CALL_VOICE={old} is used as the Twilio voice; rename it to TWILIO_VOICE "
                     "(JARVIS_CALL_VOICE is now the edge-tts voice for WhatsApp and Phone Link calls)")
    return "Polly.Brian", ""


TWILIO_VOICE, _TWILIO_VOICE_NOTE = _pick_voice(env("TWILIO_VOICE"), env("JARVIS_CALL_VOICE"))
if _TWILIO_VOICE_NOTE:
    log.info(_TWILIO_VOICE_NOTE)
TWILIO_VOICE_LANG = env("TWILIO_VOICE_LANG", "en-GB")
WATCH_WAITS = (45, 45, 60)  # seconds: when to look at how the call went
_TWILIO_HINTS = {
    20003: "the Twilio Account SID or Auth Token in .env is wrong",
    21210: "TWILIO_FROM_NUMBER isn't a number in your Twilio account",
    21211: "JARVIS_CALL_PHONE isn't a valid number (write it with the country code, like +91 and the 10 digits)",
    21212: "TWILIO_FROM_NUMBER isn't a valid number",
    21215: "Twilio doesn't allow calls to that country yet: in the Twilio console open Voice > Settings > "
           "Geo permissions and tick the country",
    21217: "JARVIS_CALL_PHONE isn't a valid number",
    21219: "a Twilio trial account can only call verified numbers: add yours in the Twilio console under "
           "Phone Numbers > Verified Caller IDs",
}
_ENDED = {"busy": "the line was busy", "no-answer": "nobody answered", "failed": "the call failed",
          "canceled": "the call was cancelled"}


def _e164(number: str) -> str:
    digits = re.sub(r"[^\d+]", "", number or "")
    if not digits:
        return ""
    return digits if digits.startswith("+") else "+" + digits.lstrip("0")


def twilio_settings() -> dict:
    return {"sid": env("TWILIO_ACCOUNT_SID"), "token": env("TWILIO_AUTH_TOKEN"),
            "from": _e164(env("TWILIO_FROM_NUMBER")), "to": _e164(env("JARVIS_CALL_PHONE"))}


def twilio_ready() -> bool:
    return all(twilio_settings().values())


def provider() -> str:
    """Which service goes first: 'twilio', 'callmebot' or 'ntfy' (JARVIS_CALL_PROVIDER; auto = Twilio when it's
    set up, else CallMeBot, else ntfy when there's no Telegram account to call but ntfy is set up)."""
    p = env("JARVIS_CALL_PROVIDER", "auto").lower()
    if p in ("twilio", "callmebot", "ntfy"):
        return p
    if twilio_ready():
        return "twilio"
    return "ntfy" if ntfy_ready() and not who() else "callmebot"


def _twilio_request(path: str, fields: dict | None = None, timeout: float = 30) -> tuple[int, dict]:
    """GET (fields None) or POST to Twilio's REST API: (status, JSON). Separate so tests can replace it."""
    cfg = twilio_settings()
    auth = base64.b64encode(f"{cfg['sid']}:{cfg['token']}".encode()).decode()
    data = urllib.parse.urlencode(fields).encode() if fields is not None else None
    req = urllib.request.Request(f"{TWILIO_API}/Accounts/{cfg['sid']}/{path}", data=data,
                                 headers={"User-Agent": "JARVIS", "Authorization": "Basic " + auth})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read(200_000)
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read(200_000)
    try:
        return status, json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError:
        return status, {"message": raw.decode("utf-8", "replace")[:200]}


def _twiml(text: str) -> str:
    say = f"<Say voice={_attr(TWILIO_VOICE)} language={_attr(TWILIO_VOICE_LANG)}>{_xml(text)}</Say>"
    return "<Response><Pause length=\"1\"/>" + "<Pause length=\"1\"/>".join([say] * REPEAT) + "</Response>"


def _twilio_call(text: str) -> str:
    cfg = twilio_settings()
    try:
        status, data = _twilio_request("Calls.json", {"To": cfg["to"], "From": cfg["from"], "Twiml": _twiml(text),
                                                      "Timeout": 45})
    except OSError as e:
        log.warning("call me: Twilio unreachable (%s)", type(e).__name__)
        return f"I couldn't reach Twilio ({type(e).__name__})."
    if status in (200, 201) and data.get("sid"):
        log.info("call me: Twilio call placed (%s)", data.get("status", ""))
        threading.Thread(target=_twilio_watch, args=(data["sid"], text), name="call-me-watch", daemon=True).start()
        return "Calling your phone now."
    code = data.get("code")
    log.warning("call me: Twilio said %s %s: %s", status, code, str(data.get("message", ""))[:300])
    hint = _TWILIO_HINTS.get(code) if isinstance(code, int) else None
    return (f"The call didn't go through (Twilio {code or status}: {str(data.get('message') or '')[:160]})."
            + (f" To fix it: {hint}." if hint else ""))


def _twilio_watch(call_sid: str, text: str) -> None:
    """A minute or two after the call: if it wasn't answered, say so (with the message) on screen and Telegram."""
    for wait in WATCH_WAITS:
        time.sleep(wait)
        try:
            status, data = _twilio_request(f"Calls/{call_sid}.json")
        except OSError:
            continue
        state = data.get("status", "") if status == 200 else ""
        if state == "completed":
            return
        if state in _ENDED:
            _tell(f"I called your phone but {_ENDED[state]}. The message was: {text}")
            return


# ---------- ntfy: an urgent alert on the phone (free) ----------
NTFY_TITLE = "JARVIS is calling"
NTFY_NOTE = "Sent an urgent alert to your phone (ntfy)"
NTFY_SETUP = ("To get alerts from me: install the free ntfy app on your phone, subscribe to a private topic name "
              "(hard to guess, like jarvis- and random letters) and put the same name in .env as JARVIS_NTFY_TOPIC.")


def ntfy_topic() -> str:
    return env("JARVIS_NTFY_TOPIC").strip("/")


def ntfy_ready() -> bool:
    return bool(ntfy_topic())


def _backup_ok() -> bool:
    """ntfy backs up a call that can't get through, unless JARVIS_CALL_PROVIDER names one service."""
    return ntfy_ready() and env("JARVIS_CALL_PROVIDER", "auto").lower() == "auto"


def _hide(secret: str) -> str:
    return secret[:min(7, len(secret) // 2)] + "****"


def _ntfy_post(url: str, text: str, headers: dict, timeout: float = 20) -> tuple[int, str]:
    """One POST to ntfy: (status, text). Separate so tests can replace it."""
    req = urllib.request.Request(url, data=text.encode("utf-8"), headers={"User-Agent": "JARVIS", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(20_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(20_000).decode("utf-8", "replace")


def _ntfy_alert(text: str) -> str:
    """Max-priority ntfy message: long vibration bursts and a pop-up on the phone (and, with ntfy's "keep alerting"
    setting, a sound until it's dismissed)."""
    topic = ntfy_topic()
    if not topic:
        return NTFY_SETUP
    url = env("JARVIS_NTFY_SERVER", "https://ntfy.sh").rstrip("/") + "/" + urllib.parse.quote(topic, safe="")
    headers = {"Title": NTFY_TITLE, "Priority": "5", "Tags": "telephone_receiver"}
    if env("JARVIS_NTFY_TOKEN"):
        headers["Authorization"] = "Bearer " + env("JARVIS_NTFY_TOKEN")
    try:
        status, body = _ntfy_post(url, text, headers)
    except OSError as e:
        log.warning("call me: ntfy unreachable (%s)", type(e).__name__)
        return f"I couldn't reach ntfy ({type(e).__name__})."
    if status == 200:
        log.info("call me: ntfy alert sent")
        return NTFY_NOTE + "."
    try:
        reason = str(json.loads(body).get("error") or body)
    except (ValueError, AttributeError):
        reason = body
    log.warning("call me: ntfy said %s: %s", status, reason[:300])
    return f"The ntfy alert didn't go through (ntfy {status}: {reason.strip()[:160]})."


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
    result = _callmebot_call(text, tries)
    if result.startswith(BUSY_NOTE):
        return  # it tries again by itself
    _tell("The call got through on another try: your phone is ringing on Telegram." if result.startswith("Calling")
          else f"I couldn't call you: {result}")


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip()) or "This is JARVIS calling, as you asked."
    if len(text) > MAX_TEXT:
        cut = text[:MAX_TEXT - 1]
        text = (cut.rsplit(" ", 1)[0] if " " in cut[-40:] else cut) + "…"
    return text


def can_call() -> bool:
    return twilio_ready() or bool(who()) or ntfy_ready()


def call_now(text: str) -> str:
    """Ring the owner now and read `text`. Returns what happened, in a sentence. Twilio when it's set up (falling
    back to CallMeBot if Twilio fails), else CallMeBot; an urgent ntfy alert when the call can't get through.
    JARVIS_CALL_PROVIDER naming one service uses only that one."""
    text = _clean(text)
    first = provider()
    if first == "ntfy":
        return _ntfy_alert(text)
    if first == "twilio":
        result = _twilio_call(text)
        if result.startswith("Calling") or env("JARVIS_CALL_PROVIDER", "auto").lower() == "twilio":
            return result
        if who():
            log.info("call me: Twilio failed; trying CallMeBot")
            return f"{result} Trying a Telegram call instead: {_callmebot_call(text)}"
        return f"{result} {_ntfy_alert(text)}" if _backup_ok() else result
    return _callmebot_call(text)


def _callmebot_call(text: str, _tries: int = BUSY_TRIES) -> str:
    """A CallMeBot Telegram call. When its free line is busy it tries again in the background (BUSY_TRIES in all,
    BUSY_WAIT apart) and says how it went."""
    global _last
    target = who()
    if not target:
        return SETUP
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
        busy = bool(_BUSY.search(plain))
        if busy and _tries == BUSY_TRIES and _backup_ok():  # first try: alert at once instead of waiting
            if _ntfy_alert(text).startswith(NTFY_NOTE):
                return f"{BUSY_NOTE}, so I sent you an urgent alert through ntfy instead."
        if busy and _tries > 1:
            threading.Thread(target=_retry, args=(text, _tries - 1), name="call-me-retry", daemon=True).start()
            minutes = max(1, round((_tries - 1) * BUSY_WAIT / 60))
            return (f"{BUSY_NOTE} (too many calls), so I'll keep trying for about {minutes} minutes and tell you "
                    f"if it still can't get through.")
        m = re.search(r"\berror\s*:\s*(.{0,160})", plain, re.I)
        reason = (m.group(1) if m else plain[:160]) or str(status)
        hint = (" " + SETUP) if re.search(r"not\s+authori|is not received|not found|unknown user|incorrect",
                                          plain, re.I) else ""
        failed = f"The call didn't go through (CallMeBot: {reason.strip()}).{hint}"
        return f"{failed} {_ntfy_alert(text)}" if _backup_ok() else failed
    log.info("call me: call placed (%s)", plain[:300])
    return "Calling your phone on Telegram now."


def call_later(text: str, minutes: float) -> str:
    minutes = float(minutes or 0)
    if minutes <= 0:
        return call_now(text)
    if not can_call():
        return SETUP
    cid = next(_ids)
    due = time.time() + minutes * 60

    def fire():
        with _lock:
            _timers.pop(cid, None)
        result = call_now(text)
        # busy: it keeps trying and reports by itself; an ntfy alert reached the phone
        if not result.startswith(("Calling", BUSY_NOTE)) and NTFY_NOTE not in result:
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
        first = provider()
        if first == "twilio" and twilio_ready():
            target = twilio_settings()["to"]
            line = f"Calls go to {target[:-4]}{'*' * 4} as phone calls through Twilio."
            if who():
                line += f" If Twilio fails, I try a Telegram call to {who()}."
        else:
            target = who()
            line = f"Calls go to {target} on Telegram through CallMeBot." if target else SETUP
        if first == "ntfy":
            line = (f"Instead of calls I send urgent alerts to your phone through ntfy (topic "
                    f"{_hide(ntfy_topic())}).") if ntfy_ready() else NTFY_SETUP
        elif _backup_ok():
            line += (f" If a call can't get through, I send an urgent alert through ntfy (topic "
                     f"{_hide(ntfy_topic())}).")
        return f"{line} {len(_timers)} call(s) waiting."
    return f"Unknown call action '{action}'."
