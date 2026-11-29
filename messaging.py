"""Messages and calls: JARVIS reads your new messages, replies on WhatsApp or by SMS, and places calls.

Reading
  * New-message notifications (WhatsApp, Telegram, SMS through Phone Link, Instagram, Messenger, Signal, Teams...)
    come from Windows' own notification store, so JARVIS can say who wrote what and announce new ones as they
    arrive. Only the latest 100 are kept, in memory, while JARVIS runs; nothing is written to disk.
  * WhatsApp Desktop's unread chats and the recent messages of one chat are read through Windows UI Automation.
Sending and calling
  * WhatsApp: opens the chat (by name through WhatsApp's own search, or by phone number), checks that the open chat
    is the one meant, types the message and presses Enter. Calls press WhatsApp's Voice call / Video call button.
  * SMS and ordinary phone calls go through Phone Link, so the phone must be linked to this PC.
  * Every send and call is read back first, with a few seconds to say "stop" (LAST_CHANCE, wired up by the app).
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import datetime as _dt
import functools
import os
import re
import sqlite3
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable

import psutil

from settings import env, log

# Wired by the app: say `summary` aloud and give the user a moment to say "stop". True = go ahead.
LAST_CHANCE: Callable[[str], bool] = lambda summary: True
MEMORY = None  # memory.Memory, set by the app: lets "call Mom" find a number the user told JARVIS to remember

# Which new messages JARVIS reads out by itself: direct (one-to-one chats), all (groups too) or off.
ANNOUNCE = env("JARVIS_ANNOUNCE_MESSAGES", "direct").lower()
WHATSAPP_PFN = "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"
PHONE_LINK_PFN = "Microsoft.YourPhone_8wekyb3d8bbwe"
_COUNTRY_CODES = {"IN": "91", "US": "1", "CA": "1", "GB": "44", "AU": "61", "AE": "971", "SG": "65", "DE": "49",
                  "FR": "33", "PK": "92", "BD": "880", "LK": "94", "NP": "977", "MY": "60", "SA": "966"}
_LANG = env("JARVIS_LANGUAGE", "en-IN")
COUNTRY_CODE = env("JARVIS_COUNTRY_CODE", _COUNTRY_CODES.get(_LANG.split("-")[-1].upper(), "")).lstrip("+")


class ChatError(Exception):
    """Something the user should hear about (no such chat, several matches, WhatsApp not ready...)."""


# ---------------------------------------------------------------------------------------------------------------
# Reading new messages from Windows notifications
# ---------------------------------------------------------------------------------------------------------------
NOTIFICATION_DB = Path(os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db"))
_APPS = [(re.compile(p, re.I), name) for p, name in [
    (r"WhatsApp", "WhatsApp"), (r"Telegram", "Telegram"), (r"YourPhone", "Phone"), (r"Instagram", "Instagram"),
    (r"Messenger|Facebook", "Messenger"), (r"Signal", "Signal"), (r"MSTeams|Teams", "Teams"),
    (r"Discord", "Discord"), (r"Slack", "Slack")]]
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202f\u2060-\u2069\ufeff]")  # zero-width, bidi
# Phone Link's copies of the phone's notifications: only chat apps count as messages
_MIRROR = re.compile(r"YourPhoneNotifications_([\w.]+)")
_CHAT_PACKAGES = {
    "com.whatsapp": "WhatsApp", "com.whatsapp.w4b": "WhatsApp", "org.telegram.messenger": "Telegram",
    "com.instagram.android": "Instagram", "com.facebook.orca": "Messenger", "com.snapchat.android": "Snapchat",
    "com.discord": "Discord", "org.thoughtcrime.securesms": "Signal", "com.aratai.chat": "Arattai",
    "com.google.android.apps.messaging": "Phone", "com.samsung.android.messaging": "Phone", "com.android.mms": "Phone"}
RECENT: collections.deque = collections.deque(maxlen=100)  # newest last
OWN_CHATS: set = set()  # JARVIS's own Telegram bot (its notices on this laptop are not messages to answer)
_ANNOUNCED: collections.deque = collections.deque(maxlen=5)
_lock = threading.Lock()


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", _INVISIBLE.sub("", s or "")).strip()


def _filetime(ft: int) -> _dt.datetime:
    return (_dt.datetime(1601, 1, 1, tzinfo=_dt.timezone.utc) + _dt.timedelta(microseconds=ft / 10)).astimezone()


# A call notice's own words (English, Telugu): "Incoming voice call", "Voice call", "Calling…", "ఇన్‌కమింగ్ వాయిస్ కాల్"
_CALL_TEXT = re.compile(r"\bincoming\b.{0,20}\bcall\b|^\W*(whatsapp\s+)?(voice|video|audio)\s+call(ing)?\b|"
                        r"^\W*(calling|ringing)\W*$|ఇన్\u200c?కమింగ్|^\W*(వాయిస్|వీడియో|ఆడియో)\s*కాల్", re.I)
_MISSED = re.compile(r"\bmissed\b|మిస్డ్", re.I)
_ACCEPT_ARG = re.compile(r"(?<![a-z])(accept|answer|pick_?up)(?![a-z])", re.I)  # an icon-only Accept button's code
_CALL_LINK = re.compile(r"\b(voip|incoming_?call|call_?id|callid)\b|[/?&]call\b|\bcall\?|\"type\"\s*:\s*\"call\"", re.I)
_UI_WORDS = {"accept", "answer", "decline", "reject", "ignore", "dismiss", "reply", "message", "text", "call",
             "voice", "video", "audio", "pick", "up", "end", "mute", "open", "mark", "as", "read", "like", "incoming"}
# Words that make a message urgent (it's read out / replied to first)
URGENT = re.compile(r"\b(urgent|urgently|asap|emergency|hospital|accident|help me|right now|immediately|call me)\b|"
                    r"అర్జెంట్|వెంటనే|ఎమర్జెన్సీ|ప్రమాదం", re.I)


def _shape(x, texts: list, acts: list, sound: str, launch: str, call: bool) -> str:
    """A notice's layout for the log, never its words: which call words it has, its buttons (interface words only),
    its sound and its link's parameter names. Names, numbers and message text are left out."""
    def words(s: str) -> str:
        tags = [t for t, hit in (("callwords", _CALL_TEXT.search(s)), ("missed", _MISSED.search(s)),
                                 ("telugu", re.search(r"[\u0c00-\u0c7f]", s))) if hit]
        return f"{len(s.split())}w" + "".join("+" + t for t in tags)

    def label(s: str) -> str:
        s = re.sub(r"\d", "9", _clean(s))
        return re.sub(r"[^\W\d_]+", lambda m: m.group(0) if m.group(0).lower() in _UI_WORDS else "x", s)[:30]

    keys = sorted(set(re.findall(r"[?&]([A-Za-z_]{1,20})=", launch) + re.findall(r'"([A-Za-z_]{1,20})"\s*:', launch)))
    return (f"scenario={x.get('scenario')} duration={x.get('duration')} sound={sound.rsplit(':', 1)[-1][:40] or None} "
            f"buttons={[label(a.get('content') or a.get('hint-toolTip') or '') for a in acts]} "
            f"button_codes={[label(a.get('arguments') or '')[:20] for a in acts]} texts={[words(s) for _, s in texts]} "
            f"link_keys={keys[:8]} addr={sorted(set(re.findall(r'@([a-z.]+)', launch)))} "
            f"link_says_call={bool(_CALL_LINK.search(launch))} call={call}")


# Notices that aren't a message yet, or titles that name the app instead of the person (Snapchat's own layout).
_TYPING = re.compile(r"\bis typing\b|\btyping\s*(?:…|\.\.\.)|టైప్ చేస్తున్నారు", re.I)
_GENERIC_TITLE = re.compile(r"^(?:new\s+)?(?:chats?|snaps?|messages?|notifications?)$", re.I)
_SENDER_IN = [re.compile(p, re.I | re.S) for p in (
    r"^(?:new\s+\w+\s+)?from\s+(.{1,40}?)\s*(?:[:.!]|$)",  # "from Pani", "New Chat from Pani: hi"
    r"^(.{1,40}?)\s+(?:sent you|sent a|replied|reacted|mentioned you|added you|is calling|wants to)\b",
    r"^(.{1,40}?):\s+\S")]  # "Pani: hi"


def _generic_title(title: str, app: str) -> bool:
    t = (title or "").strip().lower()
    return not t or t == (app or "").strip().lower() or bool(_GENERIC_TITLE.match(t))


def _sender_in(body: str) -> str:
    """The person a notice's text names, when its title only names the app: 'from Pani' -> 'Pani'."""
    for pattern in _SENDER_IN:
        m = pattern.match((body or "").strip())
        if m and m.group(1).strip() and not _generic_title(m.group(1), ""):
            return m.group(1).strip()
    return ""


def _parse_toast(app: str, payload) -> dict | None:
    try:
        x = ET.fromstring(payload.decode("utf-8", "replace") if isinstance(payload, bytes) else payload)
    except ET.ParseError:
        return None
    texts = [(t.get("placement") or t.get("hint-style") or "", _clean(t.text)) for t in x.iter("text")]
    main = [s for kind, s in texts if not kind]
    if not main or not main[0]:
        return None
    via = next((s for kind, s in texts if kind == "attribution" and s), "")
    chat, body = main[0], " ".join(s for s in main[1:] if s)
    launch = urllib.parse.unquote(x.get("launch") or "")
    group = "@g.us" in launch
    # what the notice is about: one person, a group, a channel/status, or unknown (no address in it)
    kind = ("group" if group else "channel" if re.search(r"@(newsletter|broadcast)\b|status@", launch)
            else "person" if re.search(r"@(s\.whatsapp\.net|c\.us|lid)\b", launch) else "unknown")
    sender = chat
    if group:  # WhatsApp groups: "~ Ravi: see you at 8"
        m = re.match(r"^~?\s*(.{1,60}?):\s+(.*)$", body, re.S)
        sender, body = (m.group(1).strip(), m.group(2).strip()) if m else ("", body)
    acts = list(x.iter("action"))
    actions = [_clean(a.get("content")) for a in acts if _clean(a.get("content"))]
    codes = [_clean(f"{a.get('arguments') or ''} {a.get('hint-toolTip') or ''}") for a in acts]  # icon-only buttons
    audio = next(x.iter("audio"), None)
    sound = (audio.get("src") or "") if audio is not None else ""
    if not group and _CALL_TEXT.search(chat) and not _MISSED.search(chat):
        chat = sender = body or "someone"  # "Incoming voice call" as the title, the caller's name below it
        body = main[0]
    call = (x.get("scenario") == "incomingCall" or any(_ACCEPT.match(a) for a in actions)
            or any(_ACCEPT_ARG.search(c) for c in codes) or "call" in sound.lower()
            or bool(_CALL_LINK.search(launch)) or bool(_CALL_TEXT.search(body)))
    if _MISSED.search(f"{main[0]} {body}") and x.get("scenario") != "incomingCall":
        call = False  # "Missed voice call": nothing to pick up
    video = bool(re.search(r"\bvideo\b|వీడియో", " ".join([main[0], body, *actions, *codes]), re.I))
    if not group and not call and _TYPING.search(f"{chat} {body}"):
        return None  # "Pani is typing…": the message itself comes next
    if not group and _generic_title(chat, via or app):  # "Snapchat" / "New message" as the title, the name below
        found = _sender_in(body)
        if found:
            chat = sender = found
    if not body and not call:
        body = "(no text: a photo, voice note, sticker or call)"
    return {"app": via or app, "chat": chat, "sender": sender, "text": body, "group": group, "call": call,
            "actions": actions, "kind": kind, "video": video, "shape": _shape(x, texts, acts, sound, launch, call)}


def app_for(primary: str) -> tuple[str | None, str]:
    """(app name or None if it isn't a messaging app, the phone package if Phone Link copied it from the phone)."""
    m = _MIRROR.search(primary or "")
    if m:
        return _CHAT_PACKAGES.get(m.group(1)), m.group(1)
    return next((name for pattern, name in _APPS if pattern.search(primary or "")), None), ""


def _query(after_id: int = 0, limit: int = 300) -> tuple[list[dict], int]:
    """Messaging-app notifications newer than after_id (oldest first), and the newest notification id overall."""
    if not NOTIFICATION_DB.exists():
        return [], after_id
    con = sqlite3.connect(f"file:{NOTIFICATION_DB}?mode=ro", uri=True, timeout=2)
    try:
        newest = con.execute("SELECT max(Id) FROM Notification").fetchone()[0] or 0
        rows = con.execute(
            "SELECT n.Id, h.PrimaryId, n.Payload, n.ArrivalTime FROM Notification n "
            "JOIN NotificationHandler h ON h.RecordId = n.HandlerId "
            "WHERE n.Type = 'toast' AND n.Id > ? ORDER BY n.Id DESC LIMIT ?", (after_id, limit)).fetchall()
    finally:
        con.close()
    out = []
    for nid, primary, payload, arrived in reversed(rows):
        app, mirrored = app_for(primary)
        msg = _parse_toast(app, payload) if app else None
        if msg and mirrored:
            msg["mirrored"] = mirrored  # a copy from the phone, without a chat address
        elif msg and after_id and app in ("WhatsApp", "Phone"):  # (layout only: helps when a call goes unnoticed)
            log.info("%s notice layout: %s", app, msg.get("shape"))
        if msg:
            msg["id"] = nid
            msg["time"] = _filetime(arrived) if arrived else _dt.datetime.now().astimezone()
            out.append(msg)
    return out, max(newest, after_id)


def _seen(msg: dict) -> bool:
    key = (msg["app"], msg["chat"], msg["sender"], msg["text"])
    cutoff = msg["time"] - _dt.timedelta(minutes=15)
    return any((m["app"], m["chat"], m["sender"], m["text"]) == key and m["time"] >= cutoff for m in RECENT)


class MessageWatcher:
    """Checks the notification store every couple of seconds and reports new messages: on_new(list of dicts)."""

    def __init__(self, on_new: Callable[[list], None]):
        self.on_new = on_new
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, name="messages", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        last = 0
        try:
            existing, last = _query(0)
            with _lock:
                RECENT.extend(m for m in existing if not _seen(m) and not _mine(m))
        except Exception as e:
            log.info("can't read Windows notifications yet: %s", e)
        while not self._stop.wait(2):
            try:
                new, last = _query(last)
            except sqlite3.Error as e:  # the notification service is writing; try again next time
                log.debug("notification store busy: %s", e)
                continue
            except Exception:
                log.exception("message check failed")
                continue
            with _lock:
                fresh = [m for m in new if not _seen(m) and not _mine(m)]
                RECENT.extend(fresh)
            if fresh:
                try:
                    self.on_new(fresh)
                except Exception:
                    log.exception("new-message handler failed")


def _mine(m: dict) -> bool:
    """A notice from JARVIS's own Telegram bot, shown by Telegram on this laptop."""
    return m.get("app") == "Telegram" and _norm(m.get("chat") or "") in OWN_CHATS


def _who(m: dict) -> str:
    if m["group"]:
        return f"{m['sender']} in {m['chat']}" if m["sender"] else m["chat"]
    return m["chat"]


def _short(text: str, n: int = 180) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


REPEAT_AFTER = 180.0  # seconds before the same person in the same app is announced again
_LAST_SAID: dict[tuple[str, str], float] = {}  # (app, who) -> when JARVIS last announced them


def _from(m: dict) -> str:
    """'Pani in Snapchat' / 'Ravi in Family, on WhatsApp' (who and where, the way it's said)."""
    if m["group"]:
        return (f"{m['sender']} in {m['chat']}, on {m['app']}" if m["sender"] else f"{m['chat']}, on {m['app']}")
    if _generic_title(m["chat"], m["app"]):  # no name in the notice at all: "Message from Snapchat."
        return m["app"]
    return f"{m['chat']} in {m['app']}"


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def announcement(msgs: list[dict], catch_up: bool = False, now: float | None = None) -> str | None:
    """What JARVIS says about newly arrived messages, in one short line: "Message from Pani in Snapchat." Who and
    where, said once: the words stay unread unless the message sounds urgent (the owner asks to hear them), and the
    same person isn't announced again for a few minutes. catch_up: messages held while the owner was busy (said
    together afterwards, repeats included). None = stay quiet."""
    if ANNOUNCE == "off":
        return None
    now = time.time() if now is None else now
    pick = [m for m in msgs if m["call"] or ANNOUNCE == "all" or not m["group"]]
    if not pick:
        return None
    calls = [m for m in pick if m["call"]]
    if calls:
        return f"{_who(calls[-1])} is calling you on {calls[-1]['app']}."
    with _lock:
        _ANNOUNCED.extend((now, m) for m in pick)
        if not catch_up:  # the same person a moment ago (Snapchat sends several notices per message): once is enough
            pick = [m for m in pick if now - _LAST_SAID.get((m["app"], _who(m)), 0) >= REPEAT_AFTER
                    or URGENT.search(m.get("text") or "")]
        for m in pick:
            _LAST_SAID[(m["app"], _who(m))] = now
    if not pick:
        return None
    chats = list(dict.fromkeys(_from(m) for m in pick))
    urgent = [m for m in pick if URGENT.search(m.get("text") or "")]
    if urgent:  # the urgent one's words, the rest by name
        u = urgent[-1]
        others = [c for c in chats if c != _from(u)]
        line = (f"Urgent message from {_from(u)}: {_short(u['text'], 140).rstrip('.')}."
                + (f" Also messages from {_and(others[:3])}." if others else ""))
    elif len(chats) == 1:
        n = len(pick)
        line = f"{'Message' if n == 1 else f'{n} messages'} from {chats[0]}."
    else:
        more = len(chats) - 3
        line = "Messages from " + _and(chats[:3] + ([f"{more} more"] if more > 0 else [])) + "."
    return f"While you were busy: {line[0].lower()}{line[1:]}" if catch_up else line


def prompt_context() -> str:
    """Messages JARVIS announced in the last 10 minutes, so "reply to her" makes sense to the AI."""
    with _lock:
        recent = [m for t, m in _ANNOUNCED if time.time() - t < 600][-3:]
    return "\n".join(f"- [{m['time']:%I:%M %p}] {m['app']}, {_who(m)}: {_short(m['text'], 300)}" for m in recent)


def read_messages(app: str = "", contact: str = "", limit: int = 10) -> str:
    """New messages from notifications (WhatsApp, Telegram, SMS...), newest last."""
    try:
        fresh, _ = _query(0)
        with _lock:
            RECENT.extend(m for m in fresh if not _seen(m))
            msgs = list(RECENT)
    except Exception as e:
        log.info("couldn't read notifications: %s", e)
        with _lock:
            msgs = list(RECENT)
    if app:
        msgs = [m for m in msgs if app.lower() in m["app"].lower()]
    if contact:
        c = contact.lower()
        msgs = [m for m in msgs if c in m["chat"].lower() or c in (m["sender"] or "").lower()]
    msgs = sorted(msgs, key=lambda m: m["time"])[-max(1, min(int(limit or 10), 30)):]
    if not msgs:
        return ("No new message notifications" + (f" from {contact}" if contact else "") +
                ". (Only messages that showed a Windows notification appear here; for WhatsApp, "
                "whatsapp_unread_chats lists every unread chat.)")
    today = _dt.date.today()
    lines = [f"- {m['time']:%I:%M %p}{'' if m['time'].date() == today else m['time'].strftime(' %a %d %b')} "
             f"{m['app']}{' group' if m['group'] else ''} | {_who(m)}: {m['text']}" for m in msgs]
    return "New messages (oldest first):\n" + "\n".join(lines)


# ---------------------------------------------------------------------------------------------------------------
# Opening links in a particular app
# ---------------------------------------------------------------------------------------------------------------
def _launch(uri: str, package: str | None = None) -> bool:
    """Open a link (tel:, sms:, whatsapp:...) in a specific app, so Windows doesn't ask which app to use."""
    if package:
        try:
            from winrt.windows.foundation import Uri
            from winrt.windows.system import Launcher, LauncherOptions

            async def go():
                options = LauncherOptions()
                options.target_application_package_family_name = package
                try:
                    return await Launcher.launch_uri_async(Uri(uri), options)
                except TypeError:
                    return await Launcher.launch_uri_with_options_async(Uri(uri), options)
            if asyncio.run(go()):
                return True
        except Exception as e:
            log.info("couldn't open %s in %s: %s", uri.split(":")[0], package, e)
    try:
        os.startfile(uri)
        return True
    except OSError as e:
        log.info("couldn't open %s: %s", uri.split(":")[0], e)
        return False


def _phone_number(text: str) -> str | None:
    """'+91 98765 43210' / '98765 43210' -> '919876543210' (country code first), or None if it isn't a number."""
    if re.search(r"[A-Za-z]", text or ""):
        return None
    digits = re.sub(r"\D", "", text or "")
    if len(digits) < 7:
        return None
    if text.strip().startswith("+") or text.strip().startswith("00"):
        return digits.lstrip("0") if text.strip().startswith("00") else digits
    if digits.startswith("0") and len(digits) == 11 and COUNTRY_CODE:
        return COUNTRY_CODE + digits[1:]
    if len(digits) == 10 and COUNTRY_CODE:
        return COUNTRY_CODE + digits
    return digits


def _number_from_memory(name: str) -> str | None:
    """A number the user told JARVIS to remember, e.g. "Mom's number is 98765 43210"."""
    facts = [f["text"] for f in (getattr(MEMORY, "facts", None) or [])]
    words = [w for w in re.findall(r"\w+", name.lower()) if len(w) > 1]
    for fact in facts:
        low = fact.lower()
        if words and all(w in low for w in words):
            m = re.search(r"(\+?\d[\d\s-]{6,}\d)", fact)
            if m:
                return _phone_number(m.group(1))
    return None


def _number_from_phone_link(name: str) -> tuple[str, str] | None:
    """(number, contact name) from the contacts Phone Link synced from an Android phone, if any."""
    base = Path(os.path.expandvars(r"%LOCALAPPDATA%\Packages")) / PHONE_LINK_PFN / "LocalCache" / "Indexed"
    want = name.lower().strip()
    for db in base.glob("*/System/Database/contacts.db"):
        try:  # newer Phone Link versions encrypt this file; then there is nothing to read
            with contextlib.closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)) as con:
                tables = {r[0].lower() for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"contact", "phonenumber"} <= tables:
                    continue
                ccols = {r[1].lower() for r in con.execute("PRAGMA table_info(contact)")}
                pcols = {r[1].lower() for r in con.execute("PRAGMA table_info(phonenumber)")}
                name_col = next((c for c in ("display_name", "displayname", "name") if c in ccols), None)
                num_col = next((c for c in ("phone_number", "phonenumber", "number", "display_phone_number")
                                if c in pcols), None)
                if not (name_col and num_col and "contact_id" in ccols and "contact_id" in pcols):
                    continue
                rows = con.execute(f"SELECT c.{name_col}, p.{num_col} FROM contact c JOIN phonenumber p "
                                   "ON p.contact_id = c.contact_id").fetchall()
        except sqlite3.Error:
            continue
        for exact in (True, False):
            for display, number in rows:
                d = (display or "").lower().strip()
                if (d == want) if exact else (want in d):
                    n = _phone_number(str(number))
                    if n:
                        return n, display
    return None


def _resolve_number(to: str) -> tuple[str | None, str]:
    """(number with country code, name to say) for a name or a number."""
    n = _phone_number(to)
    if n:
        return n, to
    found = _number_from_phone_link(to)
    if found:
        return found
    return _number_from_memory(to), to


# ---------------------------------------------------------------------------------------------------------------
# WhatsApp Desktop through UI Automation
# ---------------------------------------------------------------------------------------------------------------
def _auto():
    import uiautomation as auto
    auto.Logger.SetLogFile("")  # it would otherwise write @AutomationLog.txt next to jarvis.py
    return auto


def _ui_thread(fn):
    """UI Automation needs COM set up on whichever thread calls it (the brain runs tools on its own thread)."""
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        auto = _auto()
        with auto.UIAutomationInitializerInThread():
            try:
                return fn(*a, **kw)
            except ChatError as e:
                return str(e)
    return wrapper


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w+ ]", " ", _clean(s))).casefold().strip()


def _find_wa_window():
    auto = _auto()
    for w in auto.GetRootControl().GetChildren():
        if w.ControlTypeName != "WindowControl" or not (w.Name or "").endswith("WhatsApp"):
            continue
        try:
            if psutil.Process(w.ProcessId).name().lower().startswith("whatsapp"):
                return w
        except psutil.Error:
            continue
    return None


def _wa_window(timeout: float = 12):
    """WhatsApp's main window with its chat list loaded; opens WhatsApp if needed."""
    win = _find_wa_window()
    if win is not None and win.DataGridControl(searchDepth=40).Exists(0.5, 0.1):
        return win
    if not _launch("whatsapp:", WHATSAPP_PFN):
        raise ChatError("WhatsApp Desktop isn't installed. Get it from the Microsoft Store, then link your phone.")
    end = time.time() + timeout
    while time.time() < end:
        win = _find_wa_window()
        if win is not None and win.DataGridControl(searchDepth=40).Exists(0.3, 0.1):
            return win
        time.sleep(0.3)
    raise ChatError("WhatsApp didn't open its chats in time. If it's asking you to link your phone, do that first.")


def _bring_front(win) -> bool:
    import win32gui
    hwnd = win.NativeWindowHandle
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    _launch("whatsapp:", WHATSAPP_PFN)  # opening its own link lets WhatsApp take the foreground
    for _ in range(20):
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.1)
    if _force_foreground(hwnd):
        return True
    try:
        win.SetActive()
    except Exception:
        pass
    time.sleep(0.2)
    return win32gui.GetForegroundWindow() == hwnd


def _force_foreground(hwnd: int) -> bool:
    """Windows lets only the app in front choose the next foreground window, so a background program like JARVIS
    is refused. Joining the front app's input for a moment is the usual way round it (no key presses)."""
    import win32api
    import win32con
    import win32gui
    import win32process
    mine = win32api.GetCurrentThreadId()
    theirs, joined = 0, False
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        front = win32gui.GetForegroundWindow()
        theirs = win32process.GetWindowThreadProcessId(front)[0] if front else 0
        if theirs and theirs != mine:
            win32process.AttachThreadInput(mine, theirs, True)
            joined = True
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception as e:
        log.debug("WhatsApp to the front: %s", e)
    finally:
        if joined:
            with contextlib.suppress(Exception):
                win32process.AttachThreadInput(mine, theirs, False)
    for _ in range(5):
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.1)
    return False


def _click(win, ctrl) -> bool:
    """Real mouse click on a control in the (foreground) WhatsApp window, then put the pointer back. Web content
    only gets proper keyboard focus from a real click."""
    import pyautogui
    import win32gui
    if win32gui.GetForegroundWindow() != win.NativeWindowHandle:
        return False
    r, w = ctrl.BoundingRectangle, win.BoundingRectangle
    x, y = (r.left + r.right) // 2, (r.top + r.bottom) // 2
    if r.width() <= 0 or not (w.left <= x < w.right and w.top <= y < w.bottom):
        return False
    old = pyautogui.position()
    _auto().Click(x, y, waitTime=0.15)
    with contextlib.suppress(Exception):
        pyautogui.moveTo(*old)
    return True


@contextlib.contextmanager
def _clipboard(text: str):
    import pyperclip
    try:
        old = pyperclip.paste()
    except Exception:
        old = None
    pyperclip.copy(text)
    try:
        yield
    finally:
        time.sleep(0.3)
        if old is not None:
            with contextlib.suppress(Exception):
                pyperclip.copy(old)


def _compose(win):
    return win.EditControl(searchDepth=45, RegexName=r"^Type a message")


def _compose_text(win) -> str:
    c = _compose(win)
    if not c.Exists(0.5, 0.1):
        return ""
    tp = c.GetPattern(_auto().PatternId.TextPattern)
    return _clean(tp.DocumentRange.GetText(-1)) if tp else ""


def _open_title(win) -> str:
    """Name of the chat that is open right now, as its header shows it ('' if none). (The message box's own label
    names the phone number for business accounts and unsaved contacts, so the header is the better source.)
    Only reads: a part of the window that vanished mid-read (WhatsApp redrawing the chat) is simply read again."""
    from _ctypes import COMError
    for attempt in range(3):
        try:
            return _read_open_title(win)
        except COMError as e:
            if attempt == 2:
                raise
            log.info("WhatsApp redrew while JARVIS read the chat title (%s); reading again", e.args[1] if
                     len(e.args) > 1 else e)
            time.sleep(0.4)
    return ""


def _read_open_title(win) -> str:
    auto = _auto()
    c = _compose(win)
    if not c.Exists(0.3, 0.1):
        return ""
    main = win.Control(searchDepth=40, AutomationId="main")
    if main.Exists(0.3, 0.1):
        top = main.BoundingRectangle.top
        for ctrl, depth in auto.WalkControl(main, maxDepth=4):
            if ctrl.ControlTypeName != "ButtonControl" or not ctrl.Name or ctrl.BoundingRectangle.top > top + 120:
                continue
            if ctrl.Name in ("Search", "Menu", "Video call", "Voice call"):
                continue
            texts = [_clean(t.Name) for t, d in auto.WalkControl(ctrl, maxDepth=3)
                     if t.ControlTypeName == "TextControl" and _clean(t.Name)]
            return texts[0] if texts else re.sub(r"^(Contact|Group|Profile|Chat) (info|details)\s*", "",
                                                  _clean(ctrl.Name))
    m = re.match(r"^Type a message to (.+)$", _clean(c.Name))
    return m.group(1) if m else ""


_UNREAD = re.compile(r"^(\d+)\s+unread messages?\b\s*", re.I)


def _row_info(row) -> dict:
    """One chat-list row -> {title, unread, time, preview, row}, or {header: ...} for a section heading."""
    auto = _auto()
    name = row.Name or ""
    title_block, extra_labels = None, []
    for c, depth in auto.WalkControl(row, maxDepth=8):
        if c.ControlTypeName != "DataItemControl" or not c.Name or c.Name == name:
            continue
        if title_block is None and name.startswith(c.Name):
            title_block = c
        elif title_block is not None:
            extra_labels.append(c.Name)  # "Pinned chat", "Muted chat"...
    if title_block is None:
        texts = [_clean(c.Name) for c, d in auto.WalkControl(row, maxDepth=8)
                 if c.ControlTypeName == "TextControl" and _clean(c.Name)]
        if len(set(texts)) <= 1 and len(name) < 40:
            return {"header": _clean(name)}  # "Chats", "Contacts", "Messages"...
        return {"title": texts[0], "unread": 0, "time": "", "preview": " ".join(texts[1:]), "row": row}
    # The name is on the left of the row's top line and the time on the right. While searching, WhatsApp splits
    # the name into pieces around the highlighted letters, so join the left-hand pieces back together.
    box = title_block.BoundingRectangle
    split = box.left + box.width() * 0.62
    left, right = [], []
    for c, depth in auto.WalkControl(title_block, maxDepth=8):
        if c.ControlTypeName != "TextControl" or not c.Name or _UNREAD.match(_clean(c.Name)):
            continue
        r = c.BoundingRectangle
        (left if r.left < split else right).append(c.Name)
    unread = _UNREAD.match(_clean(title_block.Name))
    title = _clean("".join(left)) or _clean(_UNREAD.sub("", _clean(title_block.Name)))
    preview = name[len(title_block.Name):]
    for label in extra_labels:
        preview = preview.replace(label, "")
    return {"title": title, "unread": int(unread.group(1)) if unread else 0, "time": _clean("".join(right)),
            "preview": _clean(preview).lstrip(": "), "row": row}


def _chat_rows(win) -> list:
    side = win.Control(searchDepth=40, AutomationId="pane-side")
    grid = side.DataGridControl(searchDepth=12) if side.Exists(0.5, 0.1) else win.DataGridControl(searchDepth=40)
    return grid.GetChildren() if grid.Exists(1, 0.1) else []


def _clear_search(win):
    x = win.ButtonControl(searchDepth=40, Name="End icon button")  # the ✕ in the search box
    if x.Exists(0.3, 0.1):
        p = x.GetPattern(_auto().PatternId.InvokePattern)
        with contextlib.suppress(Exception):
            p.Invoke() if p else x.GetLegacyIAccessiblePattern().DoDefaultAction()


def _close_chat(win):
    """Close whatever chat is open, so the next chat title JARVIS sees is certainly the one it just opened."""
    if not _compose(win).Exists(0.3, 0.1):
        return
    if _click(win, _compose(win)):
        _auto().SendKeys("{Esc}", waitTime=0.1)
        for _ in range(15):
            if not _compose(win).Exists(0, 0):
                return
            time.sleep(0.1)
    raise ChatError("I couldn't close the chat that was open in WhatsApp, so I stopped to be safe.")


def _open_chat(win, to: str) -> str:
    """Open the chat `to` (a name, or a phone number) and return its title. Raises ChatError."""
    if not _bring_front(win):
        raise ChatError("I couldn't bring WhatsApp to the front.")
    _close_chat(win)
    number = _phone_number(to)
    if not number:
        title = _search_and_open(win, to)
        if title:
            return title
        number = _resolve_number(to)[0]
        if not number:
            raise ChatError(f"There's no WhatsApp chat or contact called {to}.")
    _launch(f"whatsapp://send?phone={number}", WHATSAPP_PFN)
    end = time.time() + 8
    while time.time() < end:
        title = _open_title(win)  # a saved contact shows its name; anyone else shows the number
        shown = _phone_number(title) if title else None
        if title and (shown is None or shown == number):
            return title
        time.sleep(0.25)
    raise ChatError(f"WhatsApp couldn't open a chat with {to}. Is that number on WhatsApp?")


def _search_results(win, timeout: float = 4.0) -> list[dict]:
    """Chats and contacts matching what is typed in the search box, once the list has stopped changing."""
    end, last, rows = time.time() + timeout, None, []
    while time.time() < end:
        time.sleep(0.35)
        rows = _chat_rows(win)[:15]
        names = tuple(r.Name or "" for r in rows)
        # Search results start with a heading ("Chats", "Contacts"...) or are empty when nothing matches.
        searching = not rows or "header" in _row_info(rows[0])
        if searching and names == last:
            break
        last = names
    candidates = []
    for row in rows:
        info = _row_info(row)
        if "header" in info:
            if re.match(r"^messages?$", info["header"], re.I):
                break  # below here are matches inside message text, not chat names
            continue
        info["name"] = row.Name or ""
        candidates.append(info)
    return candidates


def _search_and_open(win, name: str) -> str | None:
    """Find `name` with WhatsApp's search box and open the best match. None = nothing matched."""
    auto = _auto()
    search = win.EditControl(searchDepth=40, Name="Search or start a new chat")
    if not search.Exists(3, 0.1):
        raise ChatError("I couldn't find WhatsApp's search box.")
    if not _click(win, search):
        raise ChatError("WhatsApp lost the focus while I was searching. Try again.")
    with _clipboard(name):
        auto.SendKeys("{Ctrl}a{Ctrl}v", waitTime=0.1)
    want = _norm(name)
    candidates = _search_results(win)
    titles = lambda cs: list(dict.fromkeys(c["title"] for c in cs))  # noqa: E731
    exact = [c for c in candidates if _norm(c["title"]) == want]
    starts = [c for c in candidates if _norm(c["title"]).startswith(want)]
    words = [c for c in candidates if want in _norm(c["title"])]
    pick = exact or starts or words
    if not pick:
        _clear_search(win)
        return None
    if len(titles(pick)) > 1 and not (exact and len(titles(exact)) == 1):
        _clear_search(win)
        names = titles(pick)[:5]
        raise ChatError(f"More than one WhatsApp chat matches {name}: {', '.join(names)}. Which one?")
    best = pick[0]
    # The list redraws while results come in: only click if that row still shows the same chat.
    if (best["row"].Name or "") != best["name"] or not _click(win, best["row"]):
        _clear_search(win)
        raise ChatError("WhatsApp's list changed while I was opening the chat, so I stopped. Try again.")
    end = time.time() + 6
    title = ""
    while time.time() < end:
        title = _open_title(win)
        if title and (_norm(best["title"]) in _norm(title) or _norm(title) in _norm(best["title"])):
            _clear_search(win)
            return title
        time.sleep(0.2)
    _clear_search(win)
    raise ChatError(f"I opened a chat but it doesn't look like {best['title']} (it shows {title or 'nothing'}), "
                    "so I stopped.")


def _type_message(win, text: str) -> bool:
    auto = _auto()
    box = _compose(win)
    if not box.Exists(3, 0.1) or not _bring_front(win) or not _click(win, box):
        return False
    with _clipboard(text):
        auto.SendKeys("{Ctrl}a{Ctrl}v", waitTime=0.2)
    for _ in range(10):
        if _compose_text(win) == _clean(text):
            return True
        time.sleep(0.15)
    return False


def _clear_message(win):
    if _bring_front(win) and _click(win, _compose(win)):
        _auto().SendKeys("{Ctrl}a{Delete}", waitTime=0.1)


@_ui_thread
def whatsapp_send(to: str, text: str, confirm: bool = True) -> str:
    text = (text or "").strip()
    if not text:
        return "There's no message to send."
    win = _wa_window()
    title = _open_chat(win, to)
    if not _type_message(win, text):
        return f"I opened {title}'s chat but couldn't type the message into it."
    if confirm and not LAST_CHANCE(f"Sending to {title} on WhatsApp: {text}"):
        _clear_message(win)
        return f"Cancelled. Nothing was sent to {title}."
    # The user may have clicked around while JARVIS was reading it back: check again before pressing Enter.
    if _open_title(win) != title or _compose_text(win) != _clean(text):
        return (f"Something changed in WhatsApp while I was reading it back, so I didn't send it. "
                f"Check {title}'s chat.")
    if not (_bring_front(win) and _click(win, _compose(win))):
        return f"The message is typed in {title}'s chat, but I couldn't press Enter. Press Enter to send it."
    _auto().SendKeys("{Enter}", waitTime=0.2)
    for _ in range(15):
        if not _compose_text(win):
            log.info("whatsapp message sent (%d chars)", len(text))
            return f"Sent to {title} on WhatsApp."
        time.sleep(0.2)
    return f"I pressed Enter, but the message still seems to be in {title}'s chat box. Please check it."


@_ui_thread
def whatsapp_call(to: str, video: bool = False, confirm: bool = True) -> str:
    auto = _auto()
    win = _wa_window()
    title = _open_chat(win, to)
    kind = "video" if video else "voice"
    button = win.ButtonControl(searchDepth=45, Name="Video call" if video else "Voice call")
    if not button.Exists(2, 0.1):
        return f"{title}'s chat has no {kind} call button in WhatsApp."
    if confirm and not LAST_CHANCE(f"Starting a WhatsApp {kind} call with {title}."):
        return f"Cancelled. I didn't call {title}."
    p = button.GetPattern(auto.PatternId.InvokePattern)
    if p:
        p.Invoke()
    elif not (_bring_front(win) and _click(win, button)):
        return f"I couldn't press the call button in {title}'s chat."
    log.info("whatsapp %s call placed", kind)
    return f"Calling {title} on WhatsApp ({kind} call)."


@_ui_thread
def whatsapp_unread(limit: int = 10) -> str:
    auto = _auto()
    win = _wa_window()
    limit = max(1, min(int(limit or 10), 20))
    unread_button = win.ButtonControl(searchDepth=40, RegexName=r"^Unread\b")
    total = re.search(r"\d+", unread_button.Name or "") if unread_button.Exists(1, 0.1) else None
    if unread_button.Exists(0):
        p = unread_button.GetPattern(auto.PatternId.InvokePattern)
        if p:
            p.Invoke()
            time.sleep(0.8)
    chats = [i for i in (_row_info(r) for r in _chat_rows(win)) if "title" in i and i["unread"]]
    every = win.ButtonControl(searchDepth=40, AutomationId="all-filter")
    if every.Exists(0.5, 0.1):
        p = every.GetPattern(auto.PatternId.InvokePattern)
        if p:
            p.Invoke()  # back to the normal list
    if not chats:
        return "No unread WhatsApp chats."
    head = f"{total.group(0)} WhatsApp chats have unread messages" if total else "Unread WhatsApp chats"
    lines = [f"- {c['title']} ({c['unread']} unread, {c['time']}): {_short(c['preview'], 160)}"
             for c in chats[:limit]]
    return head + " (newest first):\n" + "\n".join(lines)


_TIME_ONLY = re.compile(r"^\d{1,2}[:.]\d{2}(?:\s?[ap]\.?m\.?)?$", re.I)


@_ui_thread
def whatsapp_read_chat(to: str, count: int = 10) -> str:
    info = whatsapp_chat(to, count)
    if isinstance(info, str):
        return info
    title, rows = info["title"], info["rows"]
    if not rows:
        return f"I opened {title}'s chat but couldn't read any messages in it."
    kind = ", a group chat" if info["group"] else ""
    return (f"Last {len(rows)} messages in {title}{kind} (oldest first):\n"
            + "\n".join(f"- {stamp} {sender}: {text}" for stamp, sender, text, _ in rows))


@_ui_thread
def whatsapp_chat(to: str, count: int = 10) -> dict | str:
    """Open a chat and read it: {title, rows: [(time, sender, text, labelled)], group}. Only group chats label each
    message with its sender's name, so a labelled message means a group. A string = why it couldn't."""
    win = _wa_window()
    title = _open_chat(win, to)
    time.sleep(0.6)
    rows = _read_rows(win, title)
    count = max(1, min(int(count or 10), 30))
    return {"title": title, "rows": rows[-count:], "group": any(r[3] for r in rows)}


def _read_rows(win, title: str) -> list[tuple]:
    auto = _auto()
    main = win.Control(searchDepth=40, AutomationId="main")
    box = main.BoundingRectangle
    mine_from = box.left + box.width() * 0.2  # your bubbles sit on the right, theirs on the left
    rows, seen = [], set()
    for c, depth in auto.WalkControl(main, maxDepth=25):
        if c.ControlTypeName != "DataItemControl":  # one message row
            continue
        texts = [t for t, d in auto.WalkControl(c, maxDepth=12) if t.ControlTypeName == "TextControl"]
        stamp = next((_clean(t.Name) for t in reversed(texts) if _TIME_ONLY.match(_clean(t.Name))), None)
        if not stamp:
            continue  # a date divider or "messages are end-to-end encrypted"
        body = [t for t in texts if _clean(t.Name) and _clean(t.Name) != stamp]
        sender = next((_clean(g.Name)[:-1] for g, d in auto.WalkControl(c, maxDepth=6)
                       if g.ControlTypeName == "GroupControl" and _clean(g.Name).endswith(":")
                       and len(_clean(g.Name)) < 60), "")
        labelled = bool(sender)
        if not sender:
            sender = "You" if body and body[0].BoundingRectangle.left >= mine_from else title
        text = _short(_clean(" ".join(t.Name for t in body)), 400) or "(photo, sticker or voice note)"
        if (stamp, text) not in seen:
            seen.add((stamp, text))
            rows.append((stamp, sender.lstrip("~ ").strip(), text, labelled))
    return rows


# ---------------------------------------------------------------------------------------------------------------
# Phone calls and SMS through Phone Link
# ---------------------------------------------------------------------------------------------------------------
_NOT_LINKED = ("If Phone Link is showing a setup screen, link your phone first (Phone Link on the PC, Link to Windows "
               "on the phone).")


def _phone_link_window(timeout: float = 10):
    auto = _auto()
    end = time.time() + timeout
    while time.time() < end:
        win = auto.WindowControl(searchDepth=1, RegexName=r"^Phone Link")
        if win.Exists(0.5, 0.1):
            return win
        time.sleep(0.3)
    return None


@_ui_thread
def phone_call(to: str, confirm: bool = True) -> str:
    auto = _auto()
    number, name = _resolve_number(to)
    if not number:
        return (f"I don't have {to}'s phone number. Tell me the number (I can remember it), or I can call "
                f"{to} on WhatsApp instead.")
    if confirm and not LAST_CHANCE(f"Calling {name} on your phone."):
        return f"Cancelled. I didn't call {name}."
    if not _launch(f"tel:+{number}", PHONE_LINK_PFN):
        return "I couldn't open Phone Link to make the call."
    win = _phone_link_window()
    if win is None:
        return "Phone Link didn't open. " + _NOT_LINKED
    tail = number[-8:]
    end = time.time() + 8
    while time.time() < end:
        names = [(c, c.Name or "") for c, d in auto.WalkControl(win, maxDepth=30) if c.Name]
        if any(re.match(r"^(End call|Hang up|End)$", n, re.I) for c, n in names):
            log.info("phone call placed")
            return f"Calling {name} through Phone Link."
        # Phone Link may just put the number in its dialer: press Call, but only if that number is what it shows.
        shows_number = any(tail in re.sub(r"\D", "", n) for c, n in names)
        call = next((c for c, n in names if c.ControlTypeName == "ButtonControl"
                     and re.match(r"^(Call|Dial|Start call)$", n, re.I) and c.IsEnabled), None)
        if call is not None and shows_number:
            p = call.GetPattern(auto.PatternId.InvokePattern)
            if p:
                p.Invoke()
                log.info("phone call placed")
                return f"Calling {name} through Phone Link."
        time.sleep(0.5)
    return f"I opened Phone Link with {name}'s number but couldn't see the call start. Press Call there. " + _NOT_LINKED


@_ui_thread
def sms_send(to: str, text: str, confirm: bool = True) -> str:
    auto = _auto()
    text = (text or "").strip()
    number, name = _resolve_number(to)
    if not number:
        return f"I don't have {to}'s phone number. Tell me the number (I can remember it), or send it on WhatsApp."
    if not text:
        return "There's no message to send."
    if not _launch(f"sms:+{number}?body={urllib.parse.quote(text)}", PHONE_LINK_PFN):
        return "I couldn't open Phone Link to send the text."
    win = _phone_link_window()
    box = send = None
    end = time.time() + 10
    while win is not None and time.time() < end:
        box = win.EditControl(searchDepth=30, AutomationId="InputTextBox")
        send = win.ButtonControl(searchDepth=30, AutomationId="SendMessageButton")
        if box.Exists(0.3, 0.1) and send.Exists(0.3, 0.1):
            break
        time.sleep(0.4)
    else:
        return "Phone Link didn't open the message. " + _NOT_LINKED
    value = box.GetPattern(auto.PatternId.ValuePattern)
    if value is None:
        return f"I opened the text to {name} in Phone Link but can't check it. Press Send there if it looks right."
    if _clean(value.Value) != _clean(text):
        value.SetValue(text)
    if _clean(value.Value) != _clean(text):
        return f"I opened the text to {name} in Phone Link but couldn't fill in the message."
    m = re.search(r"(?:conversation with|message to)\s+(.+)$", _clean(box.Name), re.I)
    who = m.group(1) if m else name  # Phone Link shows the contact's name for a saved number
    if confirm and not LAST_CHANCE(f"Texting {who}: {text}"):
        with contextlib.suppress(Exception):
            value.SetValue("")
        return f"Cancelled. Nothing was sent to {who}."
    if _clean(value.Value) != _clean(text) or not send.IsEnabled:
        return f"The text to {who} changed while I was reading it back, so I didn't send it. Check Phone Link."
    p = send.GetPattern(auto.PatternId.InvokePattern)
    if not p:
        return f"The text to {who} is ready in Phone Link, but I couldn't press Send. Press Send there."
    p.Invoke()
    for _ in range(15):
        if not _clean(value.Value):
            log.info("sms sent (%d chars)", len(text))
            return f"Texted {who} through Phone Link."
        time.sleep(0.2)
    return "I pressed Send, but the text still seems to be in Phone Link's box. Please check it."


# ---------------------------------------------------------------------------------------------------------------
# Answering mode: accept, watch and end calls (Phone Link and WhatsApp)
# ---------------------------------------------------------------------------------------------------------------
# "Accept", "Answer", "Accept call", "Answer voice call"...; never a video answer or "reply with a message"
_ACCEPT = re.compile(r"^(accept|answer|pick up)\b(?!.*\b(video|message|text|reply|sms)\b)", re.I)
_END = re.compile(r"^(end( the)?( voice| video| audio)? call|hang ?up|leave( the)? call|end)\b", re.I)
_CALL_APPS = re.compile(r"^(whatsapp|phoneexperiencehost|yourphone|phonelink|shellexperiencehost|explorer)", re.I)


def _top_windows(apps, visible_only: bool = True) -> list[tuple[int, str, int, int, int, bool]]:
    """(handle, process name, width, height, left, minimised) of the top-level windows of the matching apps, from
    the plain Windows window list (milliseconds; asking UI Automation for every window takes about a second)."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if visible_only and not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        name = _proc_name(pid.value)
        if apps.match(name):
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            found.append((int(hwnd), name, r.right - r.left, r.bottom - r.top, r.left, bool(user32.IsIconic(hwnd))))
        return True

    user32.EnumWindows(each, 0)
    return found


def _call_windows():
    """Top-level windows that can hold call buttons: toasts (the shell), Phone Link and WhatsApp."""
    auto = _auto()
    out = []
    for w in auto.GetRootControl().GetChildren():
        try:
            name = psutil.Process(w.ProcessId).name()
        except psutil.Error:
            continue
        if _CALL_APPS.match(name):
            out.append(w)
    return out


def _find_button(pattern, labels: tuple = (), max_depth: int = 18):
    auto = _auto()
    wanted = {x.casefold() for x in labels}
    for w in _call_windows():
        for c, d in auto.WalkControl(w, maxDepth=max_depth):
            if c.ControlTypeName != "ButtonControl":
                continue
            n = _clean(c.Name)
            if n and (n.casefold() in wanted or pattern.match(n)) and c.IsEnabled:
                return c
    return None


def _press(c) -> bool:
    auto = _auto()
    p = c.GetPattern(auto.PatternId.InvokePattern)
    if p:
        p.Invoke()
        return True
    try:
        c.Click(simulateMove=False)
        return True
    except Exception:
        return False


@_ui_thread
def answer_call(labels: tuple = (), timeout: float = 15, app: str = "") -> bool:
    """Press the incoming call's Accept/Answer button: the one in the app's small ringing pop-up when there is one
    (never a video call's), otherwise the first one found in its call windows (the toast's own labels first)."""
    labels = tuple(x for x in labels if not re.match(r"^(decline|reject|ignore|dismiss|message|text)", x, re.I))
    end = time.time() + timeout
    while time.time() < end:
        btn = None
        if app:
            info, popup_btn = _ring_popup()
            if info and info["app"] == app and not info["video"] and _ACCEPT.match(info["label"]):
                btn = popup_btn
        if btn is None:
            btn = _find_button(_ACCEPT, labels)
        if btn is not None and _press(btn):
            log.info("answering mode: accepted a call")
            return True
        time.sleep(0.4)
    log.info("answering mode: no Answer button found; call buttons showing: %s", _call_button_labels())
    return False


def _call_button_labels() -> str:
    """The buttons in call windows and toasts, for the log (names after 'from'/'with'/'to' and digits removed)."""
    auto = _auto()
    seen = []
    try:
        for w in _call_windows():
            for c, d in auto.WalkControl(w, maxDepth=18):
                if c.ControlTypeName == "ButtonControl":
                    n = re.sub(r"\s+(from|with|to|for)\s+.*$", "", _clean(c.Name), flags=re.I)
                    n = re.sub(r"\d", "#", n)[:30]
                    if n and n not in seen:
                        seen.append(n)
                if len(seen) >= 25:
                    break
    except Exception as e:
        return f"(couldn't list them: {type(e).__name__})"
    return ", ".join(seen) or "(none)"


@_ui_thread
def ringing(labels: tuple = (), app: str = "") -> bool:
    """An incoming call is still ringing: its Accept/Answer button is showing (the app's small ringing pop-up is
    checked first: that takes milliseconds, searching every call window takes a second or two)."""
    if app:
        info, _ = _ring_popup()
        if info and info["app"] == app:
            return True
    labels = tuple(x for x in labels if not re.match(r"^(decline|reject|ignore|dismiss|message|text)", x, re.I))
    return _find_button(_ACCEPT, labels) is not None


_ACCEPT_ANY = re.compile(r"^(accept|answer|pick up)\b(?!.*\b(message|text|reply|sms)\b)", re.I)  # (video too)
_DECLINE = re.compile(r"^(decline|reject|ignore|dismiss)\b", re.I)
_RING_APPS = re.compile(r"^(whatsapp|shellexperiencehost|phoneexperiencehost|yourphone|phonelink)", re.I)
_RING_WORDS = re.compile(r"\b(call|calling|incoming|ringing|voice|video)\b|కాల్", re.I)
_proc_names: dict = {}


def _proc_name(pid: int) -> str:
    name = _proc_names.get(pid)
    if name is None:
        if len(_proc_names) > 500:
            _proc_names.clear()
        try:
            name = psutil.Process(pid).name()
        except psutil.Error:
            name = ""
        _proc_names[pid] = name
    return name


@_ui_thread
def incoming_ring() -> dict | None:
    """A call ringing right now: an Accept/Answer button (next to a Decline button or call words) in a small call
    pop-up or notification of WhatsApp or Phone Link. WhatsApp's big main window is skipped (too slow to search every
    second or two). {"app": "WhatsApp" | "Phone" | None (a notification that doesn't say), "label", "video"}."""
    return _ring_popup()[0]


def _ring_popup():
    """(incoming_ring's answer, that pop-up's Accept button), or (None, None). Needs the UI thread setup."""
    auto = _auto()
    for hwnd, name, width, height, left, minimised in _top_windows(_RING_APPS):
        if minimised or not (0 < width <= 700 and 0 < height <= 800) or left <= -30000:
            continue
        try:
            w = auto.ControlFromHandle(hwnd)
            label, button, decline, seen, t0, n = None, None, False, [_clean(w.Name)], time.time(), 0
            for c, d in auto.WalkControl(w, maxDepth=14):
                n += 1
                if n > 400 or time.time() - t0 > 0.8:
                    break
                text = _clean(c.Name)
                if not text:
                    continue
                if c.ControlTypeName == "ButtonControl":
                    if label is None and _ACCEPT_ANY.match(text) and c.IsEnabled:
                        label, button = text, c
                    elif _DECLINE.match(text):
                        decline = True
                if len(seen) < 40:
                    seen.append(text)
        except Exception:  # (the window closed while being read)
            continue
        joined = " ".join(seen)
        if not label or not (decline or _RING_WORDS.search(joined)):
            continue
        shell = name.lower().startswith("shell")
        app = ("WhatsApp" if name.lower().startswith("whatsapp") or re.search(r"whatsapp", joined, re.I)
               else "Phone" if not shell or re.search(r"phone link", joined, re.I) else None)
        return {"app": app, "label": label, "video": bool(re.search(r"\bvideo\b|వీడియో", joined, re.I))}, button
    return None, None


@_ui_thread
def call_active() -> bool:
    """A call is going on: an End call / Hang up button is showing in Phone Link or WhatsApp."""
    return _find_button(_END, max_depth=22) is not None


@_ui_thread
def end_call() -> bool:
    btn = _find_button(_END, max_depth=22)
    return bool(btn is not None and _press(btn))
