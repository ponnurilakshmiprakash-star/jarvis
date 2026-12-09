"""Answering for the owner: replies to their messages and talks on calls while they're busy.

Only when the owner turns it on by voice ("handle my messages", "answer my calls", "answer for me"; "stop
answering for me" turns it off). Everyone in direct chats is answered; group chats never are; "don't answer for
Ravi" leaves someone out.

Messages (WhatsApp, and SMS through Phone Link): JARVIS waits a few seconds for the person to finish typing, reads
the recent chat for context, writes a short reply in their language and script (Telugu, Telugu in English letters,
English, mixed...) as a normal reply, sends it, and tells the owner on Telegram what it said. It never agrees to
plans, money or favours, never shares personal details, and if someone asks whether this is a bot it says honestly
that it's an automatic reply. Bank/OTP/shop messages are ignored, and at most a few replies go to one chat an hour.

Calls (phone calls through Phone Link, and WhatsApp calls): JARVIS switches the call's microphone to VB-Audio Virtual
Cable (so its voice goes into the call), accepts the call, listens to find the caller's language, introduces itself
as an assistant answering this phone, helps with simple questions, takes a message, then switches the microphone
back and sends the owner a summary. It hears the caller through the laptop's own sound (loopback).

Placing calls for the owner ("call Ravi and tell him I'll be late"): the same conversation, with a task.

Privacy: message text, the chat's recent messages and call audio go to the AI services (Groq for speech, the usual
AI models for the replies). Replies and call summaries go only to the owner's Telegram. Nothing is written to disk
except the on/off settings; the log only records counts.
"""
from __future__ import annotations

import asyncio
import collections
import datetime as _dt
import json
import queue
import re
import threading
import time
from typing import Callable

import numpy as np

from settings import DATA, env, log, read_json, write_json

STATE_FILE = DATA / "answering.json"
REPLY_WAIT = float(env("JARVIS_REPLY_WAIT_SECONDS", "10"))   # let them finish typing
REPLY_LIMIT = int(env("JARVIS_REPLY_LIMIT", "5"))             # replies per chat per hour
CALL_LANGUAGES = ("english",)
CALL_MAX_MINUTES = float(env("JARVIS_CALL_MAX_MINUTES", "10"))
# seconds a call rings before JARVIS picks up (the owner can still answer it themselves first)
ANSWER_AFTER = min(20.0, max(2.0, float(env("JARVIS_CALL_ANSWER_AFTER", "5"))))
REPLY_APPS = {"WhatsApp", "Phone"}
RING_POLL = 1.5  # seconds between looks for a ringing call on screen (only while call answering is on)
_AUTOMATED_TEXT = re.compile(
    r"\b(otp|one[- ]time password|verification code|do not share|is your (?:code|otp)|unsubscribe|cashback|"
    r"offer ends|recharge now|txn|debited|credited|a/c\b|avl bal|balance is|order #|out for delivery|"
    r"your (?:order|parcel|package)|t&c|terms apply)", re.I)
_AUTOMATED_SENDER = re.compile(r"^(?:[A-Z]{2}-[A-Z0-9]{3,10}(?:-[A-Z])?|\d{3,7})$")  # "VM-HDFCBK", "56767"


# ---------------------------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------------------------
def state() -> dict:
    s = read_json(STATE_FILE, {})
    return {"messages": bool(s.get("messages")), "calls": bool(s.get("calls")), "skip": list(s.get("skip") or [])}


def _save(s: dict):
    write_json(STATE_FILE, s)


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w+ ]", " ", name or "")).casefold().strip()


def skipped(name: str, s: dict | None = None) -> bool:
    n = _norm(name)
    return any(x and (x == n or x in n.split() or n in x.split()) for x in map(_norm, (s or state())["skip"]))


def set_mode(what: str, on: bool) -> str:
    s = state()
    kinds = ["messages", "calls"] if what in ("both", "all", "") else [what]
    for k in kinds:
        s[k] = on
    _save(s)
    log.info("answering mode: %s %s", "/".join(kinds), "on" if on else "off")
    return status_text(s)


def set_skip(who: str, add: bool) -> str:
    s = state()
    who = (who or "").strip()
    if not who:
        return "Whom should I leave out?"
    s["skip"] = [x for x in s["skip"] if _norm(x) != _norm(who)] + ([who] if add else [])
    _save(s)
    return (f"I won't answer for you when {who} writes or calls." if add
            else f"I'll answer {who} again when answering is on.")


def status_text(s: dict | None = None) -> str:
    s = s or state()
    on = [k for k in ("messages", "calls") if s[k]]
    head = ("Answering for you is on for " + " and ".join(on) + "." if on
            else "Answering for you is off (say 'handle my messages' or 'answer my calls').")
    if s["skip"]:
        head += " Left for you: " + ", ".join(s["skip"]) + "."
    return head


_SUMMARY = re.compile(r"\b\d+\s+(new\s+)?(messages?|chats?)\b|\bnew messages\b", re.I)
_NAME_COLON = re.compile(r"^~?\s*[^:\n]{1,60}:\s+\S")


def eligible(m: dict, s: dict | None = None) -> bool:
    """A message from ONE person that JARVIS may answer: never a group, a channel or a summary notice. (Before
    replying on WhatsApp, the chat itself is checked too: see Answerer._reply.)"""
    s = s or state()
    if m.get("group") or m.get("call") or m.get("app") not in REPLY_APPS:
        return False
    if m.get("mirrored"):  # Phone Link's copy of a phone notification: no chat address, can't be checked
        return False
    if re.search(r"\bmissed\b.{0,20}\bcall\b", m.get("text") or "", re.I):  # a missed-call notice isn't a message
        return False
    chat, text = m.get("chat") or "", m.get("text") or ""
    if not chat or _AUTOMATED_SENDER.match(chat.strip()) or _AUTOMATED_TEXT.search(text):
        return False
    if _SUMMARY.search(chat) or "@" in chat:  # "3 new messages", "Ravi @ Family"
        return False
    if m.get("app") == "WhatsApp":
        kind = m.get("kind", "unknown")
        if kind in ("group", "channel"):
            return False
        if kind == "unknown" and _NAME_COLON.match(text):  # "Ravi: see you" with no address: a group's notice
            return False
    elif re.search(r",|&|\band\b", chat):  # a group text ("Ravi, Kiran")
        return False
    return not skipped(chat, s)


_INTERRUPTED = re.compile(r"lost the focus|list changed|Something changed|couldn't press Enter|couldn't type|"
                          r"still seems|bring WhatsApp to the front|doesn't look like|search box|close the chat")
_REASONS = ["lost the focus", "list changed", "Something changed", "couldn't press Enter", "couldn't type",
            "still seems", "bring WhatsApp to the front", "doesn't look like", "search box", "close the chat",
            "no WhatsApp chat or contact", "More than one WhatsApp chat", "Is that number on WhatsApp", "isn't installed",
            "didn't open its chats", "Phone Link", "number"]


def _why(result: str) -> str:
    """Why a send failed, as a fixed phrase (the tool's own text has names in it, which stay out of the log)."""
    return next((r for r in _REASONS if r.lower() in (result or "").lower()), "other")


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}


# ---------------------------------------------------------------------------------------------------------------
# Message replies
# ---------------------------------------------------------------------------------------------------------------
REPLY_SYSTEM = """You write replies to text messages for the phone's owner while they're busy. Write AS the owner, \
in first person, like a normal quick reply from them.
Language: use exactly the language and script of their latest message. Telugu script -> Telugu script. Telugu written \
in English letters (e.g. "ela unnav", "em chestunnav", "tinnava") -> the same romanised Telugu. English -> English. \
Mixed Telugu-English -> mix the same way. Hindi -> Hindi.
Style: short and natural like a text, 1-2 short sentences, casual and friendly, matching their tone. No emojis unless \
they used some. No formal sign-offs.
Content: actually respond to what they said. Greetings, small talk and simple questions you can answer, answer. \
Anything that needs the owner (where they are, what they're doing, plans, decisions, facts about them you don't \
see in the conversation) -> don't guess: say you'll tell them / get back to them soon.
Never: agree to plans, meetings, payments, loans, favours or promises (say you'll confirm later); share personal \
details (location, schedule, addresses, numbers, passwords, OTPs, bank details, anything about other people); be rude.
Honesty: if they ask whether this is a bot / auto-reply / AI, say honestly it's an automatic reply from their \
assistant and they'll reply themselves soon.
Urgent (hospital, accident, police, emergency, "call me now", someone in trouble): reply briefly that you'll call \
back very soon, and set "urgent": true.
No reply needed (they only said ok / thanks / a sticker, or the chat is clearly finished): "reply": "".
Answer with JSON only: {"reply": "...", "urgent": false, "note": "<what they wanted, 5-15 words, in English>"}"""


def compose_reply(app: str, chat: str, context: str, new: list[str]) -> dict:
    import brain
    prompt = (f"App: {app}. Chat with: {chat}.\n"
              + (f"Recent conversation (oldest first; 'You' is the owner):\n{context}\n" if context else "")
              + "New message(s) from them:\n" + "\n".join(f"- {t}" for t in new) + "\nWrite the owner's reply.")
    out = _json(brain.complete(prompt, system=REPLY_SYSTEM, max_tokens=600, timeout=45))
    reply = str(out.get("reply") or "").strip().strip('"')
    return {"reply": reply[:600], "urgent": bool(out.get("urgent")), "note": str(out.get("note") or "")[:200]}


class Answerer:
    """Gets new messages and calls from the message watcher and answers them while answering mode is on."""

    def __init__(self, notify: Callable[[str], None], idle_seconds: Callable[[], float] = lambda: 999.0,
                 on_call_change: Callable[[bool], None] = lambda active: None,
                 busy: Callable[[], bool] = lambda: False):
        self.notify = notify                    # tell the owner (Telegram + the window)
        self.idle_seconds = idle_seconds        # seconds since the owner last touched the laptop
        self.busy = busy                        # JARVIS is listening to / talking with the owner right now
        self.on_call_change = on_call_change    # the app pauses its own listening during a call
        self._pending: dict[tuple, list] = {}
        self._history: dict[tuple, collections.deque] = {}
        self._sent: dict[tuple, collections.deque] = {}
        self._limited: set = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.call: CallSession | None = None
        self.last_call: dict | None = None
        self.ringing_now = False                # a call is ringing on screen: message replies wait (calls first)
        self._video_told = 0.0
        self.recent: collections.deque = collections.deque(maxlen=20)  # (time, app, chat, they said, replied)

    def start(self):
        threading.Thread(target=self._loop, name="answering", daemon=True).start()
        threading.Thread(target=self._ring_loop, name="ring-watch", daemon=True).start()

    def stop(self):
        self._stop.set()
        if self.call:
            self.call.cancel()

    # ---------- incoming ----------
    def on_messages(self, msgs: list[dict]):
        s = state()
        if not (s["messages"] or s["calls"]):
            return
        for m in msgs:
            if m.get("call"):
                if s["calls"] and not m.get("group") and not skipped(m.get("chat", ""), s):
                    self.answer_incoming(m)
                continue
            if s["messages"] and eligible(m, s):
                with self._lock:
                    self._pending.setdefault((m["app"], m["chat"]), []).append((time.time(), m["text"]))

    def _loop(self):
        import messaging
        while not self._stop.wait(1):
            now = time.time()
            with self._lock:
                due = [k for k, v in self._pending.items() if v and now - v[-1][0] >= REPLY_WAIT]
                batches = [(k, [t for _, t in self._pending.pop(k)]) for k in due]
            batches.sort(key=lambda b: not messaging.URGENT.search(" ".join(b[1])))  # urgent ones first
            for key, texts in batches:
                try:
                    self._reply(key, texts)
                except Exception:
                    log.exception("answering: reply failed")

    def _wait_for_quiet(self, limit: float = 120) -> bool:
        """Typing into WhatsApp while the owner is using the laptop would get in their way: wait for a lull."""
        end = time.time() + limit
        while time.time() < end and not self._stop.is_set():
            if self.idle_seconds() >= 8 and self.call is None and not self.ringing_now and not self.busy():
                return True
            time.sleep(1)
        return False

    def _reply(self, key: tuple, texts: list[str]):
        import messaging
        app, chat = key
        if not state()["messages"]:
            return
        sent = self._sent.setdefault(key, collections.deque(maxlen=50))
        recent = [t for t in sent if time.time() - t < 3600]
        if len(recent) >= REPLY_LIMIT:
            if key not in self._limited:
                self._limited.add(key)
                self.notify(f"💬 {chat} keeps writing on {app}; I've stopped replying for now so you can take over. "
                            f"Latest: “{texts[-1][:200]}”")
            return
        self._limited.discard(key)
        if not self._wait_for_quiet():
            self.notify(f"💬 {chat} wrote on {app} (“{texts[-1][:200]}”). I didn't reply because you were using "
                        "the laptop.")
            return
        context, send_to = "", chat
        if app == "WhatsApp":
            # open the chat and look at it before replying: individual chats only, never a group
            info = messaging.whatsapp_chat(chat, 12)
            if isinstance(info, str):
                log.info("answering: didn't reply: couldn't check the chat (%s)", _why(info))
                self.notify(f"💬 {chat} wrote on WhatsApp, but I couldn't open the chat to check it's a one-to-one "
                            "chat, so I didn't reply.")
                return
            if info["group"]:
                log.info("answering: didn't reply: it's a group chat")
                return
            theirs = [r for r in info["rows"] if r[1] != "You"]
            if not theirs or any(r[1] != info["title"] for r in theirs):
                log.info("answering: didn't reply: couldn't confirm a one-to-one chat")
                return
            send_to = info["title"]
            context = "\n".join(f"- {'You' if who == 'You' else chat}: {text}" for _, who, text, _ in info["rows"])
        if not context and self._history.get(key):
            context = "\n".join(self._history[key])
        draft = compose_reply(app, chat, context, texts)
        if not draft["reply"]:
            log.info("answering: no reply needed for a %s chat", app)
            return
        if not state()["messages"] or not self._wait_for_quiet(30):
            return
        for attempt in range(2):
            if app == "WhatsApp":
                result = messaging.whatsapp_send(send_to, draft["reply"], confirm=False)
                ok = result.startswith("Sent to")
            else:
                result = messaging.sms_send(chat, draft["reply"], confirm=False)
                ok = result.startswith("Texted")
            if ok or attempt or not _INTERRUPTED.search(result):
                break
            # someone clicked or JARVIS's own window came up mid-way: wait for a lull and try once more
            log.info("answering: the send was interrupted (%s); trying again", _why(result))
            if not state()["messages"] or not self._wait_for_quiet(60):
                break
        hist = self._history.setdefault(key, collections.deque(maxlen=12))
        hist.extend(f"- {chat}: {t}" for t in texts)
        if ok:
            sent.append(time.time())
            hist.append(f"- You: {draft['reply']}")
            self.recent.append((time.time(), app, chat, texts[-1], draft["reply"]))
            log.info("answering: replied in a %s chat (%d chars)", app, len(draft["reply"]))
            self.notify(("⚠ Sounds urgent. " if draft["urgent"] else "") +
                        f"💬 Replied to {chat} on {app}: “{draft['reply']}”\n(They said: “{texts[-1][:300]}”"
                        + (f" — {draft['note']}" if draft["note"] else "") + ")")
        else:
            log.info("answering: couldn't send a %s reply (%s)", app, _why(result))
            self.notify(f"💬 {chat} wrote on {app}: “{texts[-1][:300]}”. I wrote a reply but couldn't send it "
                        f"({result[:120]}).")

    # ---------- calls ----------
    def answer_incoming(self, m: dict):
        if self.call is not None:
            return
        if m.get("video") or re.search(r"\bvideo\b", f"{m.get('text', '')} {' '.join(m.get('actions') or ())}", re.I):
            # answering a video call could switch the camera on: those stay for the owner
            if time.time() - self._video_told > 90:  # (once per call: the notice and the ring watcher both see it)
                self._video_told = time.time()
                log.info("answering: left a video call for the owner")
                self.notify(f"📹 {m.get('chat') or 'Someone'} is video calling on {m.get('app')}. I don't answer "
                            "video calls, so I left it for you.")
            return
        rang = m.get("time")
        session = CallSession(self, who=m.get("chat") or "someone", app=m.get("app") or "Phone",
                              labels=tuple(m.get("actions") or ()),
                              ring_start=rang.timestamp() if hasattr(rang, "timestamp") else None)
        self.call = session
        threading.Thread(target=session.run_incoming, name="call", daemon=True).start()

    def _ring_loop(self):
        """Backup for calls whose notification doesn't look like a call: while call answering is on, look for a
        ringing call's Accept button on screen. While something rings, message replies wait (calls come first)."""
        import messaging
        handled, gone = False, 0
        while not self._stop.wait(RING_POLL):
            ring = None
            if state()["calls"]:
                try:
                    ring = messaging.incoming_ring()
                except Exception:
                    log.debug("ring check failed", exc_info=True)
                if not isinstance(ring, dict):  # (a UI error comes back as text)
                    ring = None
            self.ringing_now = ring is not None
            if ring is None:
                gone += 1
                if gone >= 2:  # it stopped ringing: the next ring is a new call
                    handled = False
                continue
            gone = 0
            if handled or self.call is not None:  # (already being answered from its notification)
                handled = True
                continue
            handled = True
            try:
                self._on_ring(ring)
            except Exception:
                log.exception("answering: couldn't handle a ringing call")

    def _on_ring(self, ring: dict):
        import messaging
        now = time.time()
        with messaging._lock:  # the notice that came with it says who's calling (if it was taken for a message)
            recent = [m for m in messaging.RECENT if not m.get("mirrored") and now - m["time"].timestamp() < 20
                      and (ring["app"] is None or m["app"] == ring["app"])]
        likely = [m for m in recent if m.get("call") or m.get("text", "").startswith("(no text")
                  or len((m.get("text") or "").split()) <= 3]
        notice = (likely or recent or [None])[-1]
        app = ring["app"] or (notice or {}).get("app")
        if app not in ("WhatsApp", "Phone"):
            return  # an Accept button from something else (a meeting app...): not a call to answer
        who = (notice or {}).get("chat") or "someone"
        if who != "someone" and skipped(who):
            return
        self._drop_pending(app, who if notice else None, now - 20)
        log.info("answering: spotted a ringing %s call on screen", app)
        rang = notice["time"] if notice else _dt.datetime.now().astimezone() - _dt.timedelta(seconds=RING_POLL)
        self.answer_incoming({"app": app, "chat": who, "sender": who, "call": True, "group": False,
                              "text": "video call" if ring["video"] else "call", "video": ring["video"],
                              "actions": [ring["label"]], "time": rang})

    def _drop_pending(self, app: str, chat: str | None, since: float):
        """The call's own notification, taken for a message: don't reply to it."""
        import messaging
        with self._lock:
            for key in list(self._pending):
                if key[0] != app or (chat and key[1] != chat):
                    continue
                keep = [(t, s) for t, s in self._pending[key]
                        if t < since or not (s.startswith("(no text") or messaging._CALL_TEXT.search(s)
                                             or len(s.split()) <= 3)]
                if keep:
                    self._pending[key] = keep
                else:
                    del self._pending[key]

    def place_call(self, to: str, purpose: str, app: str = "phone") -> str:
        """Call someone for the owner (the tool runs this on the brain's thread: the read-back happens there)."""
        import messaging
        if self.call is not None:
            return "I'm already on a call."
        if not cable_ready():
            return ("I can't talk on calls yet: VB-Audio Virtual Cable isn't installed (it carries my voice into "
                    "the call).")
        # the read-back first, while JARVIS can still hear the owner say "stop" on their own microphone
        if not messaging.LAST_CHANCE(f"Calling {to}{' on WhatsApp' if app == 'whatsapp' else ''} to {purpose}"):
            return f"Cancelled. I didn't call {to}."
        route = CableMic()
        route.start()
        try:
            result = (messaging.whatsapp_call(to, confirm=False) if app == "whatsapp"
                      else messaging.phone_call(to, confirm=False))
        except Exception as e:
            route.restore()
            return f"I couldn't place the call: {e}"
        if not result.startswith("Calling"):
            route.restore()
            return result
        session = CallSession(self, who=to, app="WhatsApp" if app == "whatsapp" else "Phone", purpose=purpose,
                              route=route)
        self.call = session
        threading.Thread(target=session.run_outgoing, name="call", daemon=True).start()
        return f"{result} I'll talk to them about it and tell you what they say."

    def _call_done(self, session: "CallSession", report: dict):
        self.call = None
        self.last_call = report
        self.on_call_change(False)

    def last_call_text(self) -> str:
        c = self.last_call
        if not c:
            return "I haven't handled a call yet."
        lines = [f"{'Outgoing' if c['outgoing'] else 'Incoming'} call with {c['who']} at {c['when']:%I:%M %p}, "
                 f"{c['minutes']:.1f} min, in {c['language']}. {c['summary']}"]
        if c.get("message"):
            lines.append(f"Message: {c['message']}")
        lines.append("Transcript:\n" + "\n".join(c["transcript"][-30:]))
        return "\n".join(lines)

    def recent_text(self) -> str:
        if not self.recent:
            return "I haven't replied to any messages yet."
        return "\n".join(f"- {time.strftime('%I:%M %p', time.localtime(t))} {chat} ({app}) said “{said[:120]}”; "
                         f"I replied “{reply}”" for t, app, chat, said, reply in self.recent)


# ---------------------------------------------------------------------------------------------------------------
# Audio: the call's microphone is VB-Audio Virtual Cable while JARVIS is on the call
# ---------------------------------------------------------------------------------------------------------------
def _endpoint_id(flow: int, name_start: str) -> str | None:
    from pycaw.pycaw import AudioUtilities
    for d in AudioUtilities.GetAllDevices(data_flow=flow, device_state=1):
        if (d.FriendlyName or "").startswith(name_start):
            return d.id
    return None


def cable_ready() -> bool:
    try:
        import comtypes
        comtypes.CoInitialize()
        return _endpoint_id(1, "CABLE Output") is not None and _cable_out_index() is not None
    except Exception:
        return False


def _cable_out_index() -> int | None:
    """sounddevice index of 'CABLE Input' (what JARVIS plays into; the call hears it as its microphone)."""
    import sounddevice as sd
    for i, d in enumerate(sd.query_devices()):
        if d["name"].startswith("CABLE Input") and d["max_output_channels"] > 0 \
                and sd.query_hostapis(d["hostapi"])["name"] == "Windows WASAPI":
            return i
    return None


class CableMic:
    """Make 'CABLE Output' the default microphone (all roles) for the call, and put the owner's mic back after."""

    def __init__(self):
        self._saved: dict[int, str] = {}

    def start(self):
        import comtypes
        from pycaw.pycaw import AudioUtilities
        from pycaw.constants import ERole
        comtypes.CoInitialize()
        enum = AudioUtilities.GetDeviceEnumerator()
        for role in (ERole.eConsole, ERole.eMultimedia, ERole.eCommunications):
            try:
                self._saved[role.value] = enum.GetDefaultAudioEndpoint(1, role.value).GetId()
            except Exception:
                pass
        cable = _endpoint_id(1, "CABLE Output")
        if not cable:
            raise RuntimeError("VB-Audio Virtual Cable isn't installed")
        AudioUtilities.SetDefaultDevice(cable, [ERole.eConsole, ERole.eMultimedia, ERole.eCommunications])
        log.info("answering: call microphone switched to the virtual cable")

    def restore(self):
        if not self._saved:
            return
        try:
            import comtypes
            from pycaw.pycaw import AudioUtilities
            from pycaw.constants import ERole
            comtypes.CoInitialize()
            for role in (ERole.eConsole, ERole.eMultimedia, ERole.eCommunications):
                dev = self._saved.get(role.value)
                if dev:
                    AudioUtilities.SetDefaultDevice(dev, [role])
            log.info("answering: microphone switched back")
        except Exception:
            log.exception("answering: couldn't switch the microphone back")
        self._saved = {}


# ---------------------------------------------------------------------------------------------------------------
# A call
# ---------------------------------------------------------------------------------------------------------------
CALL_SYSTEM = """You are JARVIS, an AI assistant answering a phone call for the phone's owner, who cannot come to \
the phone. The caller hears a synthetic voice: never pretend to be the owner.
English only: always answer in clear natural English, including when the caller has an Indian, British, American, \
Australian or any other English accent. If a caller speaks another language, politely say in English that you can \
only continue in English and ask them to repeat in English.
Each turn: 1-2 short spoken sentences (under 25 words), warm and polite, no lists, no emojis, no markdown.
Answer what they actually ask. General questions (facts, maths, meanings, the date or time, how-tos, simple \
advice) -> answer directly and correctly in a sentence or two; don't deflect or offer a message instead.
Needs current information (weather, news, scores, prices, opening hours, anything you aren't sure of) -> set \
"lookup" to a short web search (or "weather: <city>") and "say" to a brief "one moment, let me check" in their \
language; the result comes back to you straight away. Only public information: never look up the owner or \
private people.
Misheard or unclear -> ask them briefly to say it again.
Anything about the owner (where they are, plans, money, personal details, other people's numbers) -> don't share \
or guess; offer to take a message. Never agree to anything for the owner (meetings, payments, favours).
Urgent or an emergency -> say you'll tell the owner right away, set "urgent": true.
When they're done (bye, OK thanks, nothing else) -> a short goodbye and "end_call": true.
Answer with JSON only: {"say": "...", "language": "english", "lookup": "", "end_call": false, \
"urgent": false, \
"message_for_owner": "<what they want the owner to know, in English, or empty>", \
"summary": "<the whole call so far in one English sentence>"}"""

GREETINGS = {
    "english": "Hello, this is JARVIS, an assistant answering this phone. How can I help you?",
}


def _voice_for(language: str) -> str:
    # edge-tts voice for WhatsApp and Phone Link calls (English only); Twilio calls use their own TWILIO_VOICE.
    return env("JARVIS_CALL_VOICE", "en-GB-RyanNeural").strip() or "en-GB-RyanNeural"


def is_tone(samples: np.ndarray, rate: int = 16000) -> bool:
    """A ringing tone / beep, not a voice: nearly all the energy sits at one frequency."""
    x = samples.astype(np.float32)
    if len(x) < rate // 4:
        return False
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    freqs = np.fft.rfftfreq(len(x), 1 / rate)
    band = (freqs > 100) & (freqs < 4000)
    total = spec[band].sum()
    if total <= 0:
        return True
    peak = freqs[band][spec[band].argmax()]
    near = band & (np.abs(freqs - peak) < 25)
    return spec[near].sum() / total > 0.55


def transcribe(samples: np.ndarray, languages: tuple = CALL_LANGUAGES) -> tuple[str, str]:
    """(language name, text) through Groq Whisper in English-only call mode."""
    import audio_capture
    import recorder
    from openai import OpenAI
    client = OpenAI(api_key=env("GROQ_API_KEY"), base_url="https://api.groq.com/openai/v1", timeout=20, max_retries=1)
    wav = audio_capture.wav_bytes(samples)

    def ask(code: str = "en"):
        r = client.audio.transcriptions.create(model=env("JARVIS_WHISPER_MODEL", "whisper-large-v3-turbo"),
                                               file=("call.wav", wav), language=code, temperature=0,
                                               response_format="verbose_json")
        segs = [s if isinstance(s, dict) else getattr(s, "__dict__", {}) for s in (r.segments or [])]
        prob = min((float(s.get("no_speech_prob") or 0) for s in segs), default=0.0)
        logp = sum(float(s.get("avg_logprob") or -1) for s in segs) / len(segs) if segs else -9.0
        return (getattr(r, "language", "") or "").lower(), (r.text or "").strip(), prob, logp

    lang, text, prob, _ = ask("en")
    if prob > 0.6 or text.lower().strip(" .!,") in recorder.JUNK:
        return "", ""
    return "english", text


class CallSession:
    def __init__(self, owner: Answerer, who: str, app: str, labels: tuple = (), purpose: str = "",
                 route: CableMic | None = None, ring_start: float | None = None):
        self.owner, self.who, self.app, self.labels = owner, who, app, labels
        self.purpose, self.outgoing = purpose, bool(purpose)
        self.route = route
        self.language = ""
        self.transcript: list[str] = []
        self.summary = self.message = ""
        self.urgent = False
        self.started = time.time()
        self.ring_start = min(ring_start or self.started, self.started)
        self._audio: queue.Queue = queue.Queue()
        self._level = 0.0
        self._cancel = threading.Event()
        self._end_on_cancel = False
        self._active = True
        self._connected = False  # JARVIS picked up / placed this call (only then may it hang up)
        self._cap = None
        self._out_index = None
        self.end_reason = ""  # for the log: who or what ended the call
        self._speaking = False  # for the log: who or what ended the call
        self._echo_guard_until = 0.0
        self._own_utterances: collections.deque[str] = collections.deque(maxlen=8)

    def cancel(self, end: bool = False):
        """Stop talking: end=True also hangs up (the owner said so), otherwise the call stays up for them."""
        self.end_reason = self.end_reason or ("the owner hung up" if end else "the owner took over")
        self._end_on_cancel = end
        self._cancel.set()

    # ---------- audio in ----------
    def _on_audio(self, x: np.ndarray):
        if self._speaking or time.time() < self._echo_guard_until:
            return
        self._audio.put(x)
        rms = float(np.sqrt(np.mean(x.astype(np.float32) ** 2))) if len(x) else 0.0
        self._level = 0.6 * self._level + 0.4 * rms

    @staticmethod
    def _words(text: str) -> list[str]:
        return re.findall(r"[a-z0-9]+", (text or "").lower())

    def _is_echo(self, text: str) -> bool:
        heard = self._words(text)
        if len(heard) < 2:
            return False
        heard_set = set(heard)
        for own in self._own_utterances:
            words = self._words(own)
            if len(words) < 2:
                continue
            own_set = set(words)
            overlap = len(heard_set & own_set)
            if overlap >= 3 and overlap / max(1, len(set(heard_set))) >= 0.7:
                return True
        return False

    def listen(self, wait: float = 8.0, longest: float = 25.0) -> np.ndarray | None:
        """The caller's next utterance (16 kHz int16), or None if they stay quiet for `wait` seconds."""
        while True:
            try:
                self._audio.get_nowait()
            except queue.Empty:
                break
        frame = 800  # 50 ms
        floor, speech, quiet, started = 150.0, [], 0, None
        buf = np.zeros(0, np.int16)
        end = time.time() + wait
        pre: collections.deque = collections.deque(maxlen=6)
        while not self._cancel.is_set() and self._active:
            try:
                buf = np.concatenate([buf, self._audio.get(timeout=0.2)])
            except queue.Empty:
                if started is None and time.time() > end:
                    return None
                continue
            while len(buf) >= frame:
                f, buf = buf[:frame], buf[frame:]
                rms = float(np.sqrt(np.mean(f.astype(np.float32) ** 2)))
                loud = rms > max(500.0, floor * 3)
                if started is None:
                    floor = 0.95 * floor + 0.05 * rms if not loud else floor
                    pre.append(f)
                    if loud:
                        speech.append(f)
                        if len(speech) >= 3:
                            started = time.time()
                            speech = list(pre)
                    else:
                        speech = []
                        if time.time() > end:
                            return None
                    continue
                speech.append(f)
                quiet = 0 if loud else quiet + 1
                if quiet >= 12 or len(speech) * 0.05 >= longest:  # 0.6 s of quiet ends the sentence
                    return np.concatenate(speech)
        return None

    # ---------- audio out ----------
    async def _synth(self, text: str, voice_name: str) -> bytes:
        import edge_tts
        out = bytearray()
        async for chunk in edge_tts.Communicate(text, voice_name).stream():
            if chunk["type"] == "audio":
                out.extend(chunk["data"])
        return bytes(out)

    def say(self, text: str, language: str):
        import miniaudio
        import sounddevice as sd
        if not text:
            return
        self.transcript.append(f"JARVIS: {text}")
        self._own_utterances.append(text)
        self._speaking = True
        try:
            mp3 = asyncio.run(self._synth(text, _voice_for(language)))
            pcm = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.FLOAT32, nchannels=2, sample_rate=48000)
            samples = np.frombuffer(pcm.samples, dtype=np.float32).reshape(-1, 2)
            if self._out_index is None:
                self._out_index = _cable_out_index()
            talking_over = 0
            with sd.OutputStream(device=self._out_index, samplerate=48000, channels=2, dtype="float32") as out:
                for i in range(0, len(samples), 4800):  # 100 ms at a time, so the caller can interrupt
                    if self._cancel.is_set() or not self._active:
                        return
                    out.write(samples[i:i + 4800])
                    talking_over = talking_over + 1 if self._level > 1500 else 0
                    if talking_over >= 8:  # they've talked over JARVIS for most of a second: stop and listen
                        log.info("answering: caller interrupted")
                        return
        finally:
            self._speaking = False
            self._echo_guard_until = time.time() + 1.2

    # ---------- the conversation ----------
    def _think(self, opening: bool = False, note: str = "") -> dict:
        import brain
        task = (f"This is an OUTGOING call you placed to {self.who} for the owner. Your task: {self.purpose}\n"
                "Introduce yourself as JARVIS, an assistant calling for the owner, do the task, answer their "
                "follow-up questions about it, put their answers in message_for_owner, then end politely.\n"
                if self.outgoing else f"This is an INCOMING call from {self.who}.\n")
        prompt = (task + f"Date and time now: {_dt.datetime.now():%A %d %B %Y, %I:%M %p}.\n"
                  + (f"Caller's language so far: {self.language}.\n" if self.language else "")
                  + "Conversation so far:\n" + ("\n".join(self.transcript[-24:]) or "(nothing yet)")
                  + (f"\n{note}\nUse this to answer them now." if note else "")
                  + ("\nThey've just picked up: open the call." if opening else "\nYour next turn:"))
        raw = brain.complete(prompt, system=CALL_SYSTEM, max_tokens=300, timeout=12)
        out = _json(raw)
        if not out and raw and raw.strip():  # the model answered in plain words instead of JSON: say them
            log.info("answering: call reply wasn't JSON; speaking it as it is")
            out = {"say": re.sub(r"[*#`]", "", raw.strip())[:300], "language": "english"}
        return out

    def _lookup(self, query: str) -> str:
        """A web search (or the weather) for something the caller asked; only the kind of look-up is logged."""
        import tools
        query = query.strip()[:120]
        weather = re.match(r"(?i)^weather\s*[:\-]?\s*(.*)$", query)
        try:
            if weather:
                out, _ = tools.execute("get_weather", {"location": weather.group(1).strip() or "here"})
            else:
                out, _ = tools.execute("web_search", {"query": query, "max_results": 3})
        except Exception as e:
            out = f"The look-up failed ({type(e).__name__})."
        log.info("answering: call look-up (%s), %d chars back", "weather" if weather else "web search", len(str(out)))
        return f"Look-up result for '{query}':\n{str(out)[:1500]}"

    def _watch_call(self):
        """Notices when the other side hangs up (the call's End button disappears)."""
        import messaging
        misses, seen = 0, False
        while self._active and not self._cancel.is_set():
            time.sleep(2.5)
            try:
                active = messaging.call_active()
            except Exception:
                active = False
            if active:
                seen, misses = True, 0
            elif seen:  # (if the End button can't be seen at all, the silence handling ends the call instead)
                misses += 1
            if misses >= 2:
                log.info("answering: the other side hung up")
                self.end_reason = self.end_reason or "they hung up"
                self._active = False

    def _start_audio(self):
        import audio_capture
        self._cap = audio_capture.Capture("system", on_audio=self._on_audio).start()

    def run_incoming(self):
        import messaging
        self.owner.on_call_change(True)
        try:
            if not cable_ready():
                self.owner.notify(f"📞 {self.who} is calling on {self.app}. I can't talk on calls until VB-Audio "
                                  "Virtual Cable is installed, so I left it for you.")
                return
            # let it ring ANSWER_AFTER seconds first, so the owner can still pick up themselves
            wait = ANSWER_AFTER - (time.time() - self.ring_start)
            if wait > 0 and self._cancel.wait(wait):
                return
            if not messaging.ringing(self.labels, app=self.app):
                log.info("answering: the call stopped ringing before the pick-up time")
                self.owner.notify(f"📞 {self.who} called on {self.app}; it stopped ringing before I picked up "
                                  "(you may have answered it, or they hung up).")
                return
            self.route = CableMic()
            self.route.start()
            if not messaging.answer_call(self.labels, timeout=5, app=self.app):
                self.owner.notify(f"📞 {self.who} called on {self.app}, but I couldn't press Answer.")
                return
            log.info("answering: picked up after %.1f s of ringing", time.time() - self.ring_start)
            self._connected = True
            log.info("answering: picked up a call")
            self._start_audio()
            threading.Thread(target=self._watch_call, name="call-watch", daemon=True).start()
            self.language = "english"
            self.say(GREETINGS["english"], "english")
            self._converse()
        except Exception:
            log.exception("answering: call failed")
        finally:
            self._finish()

    def run_outgoing(self):
        self.owner.on_call_change(True)
        self._connected = True  # the call was placed
        try:
            self._start_audio()
            threading.Thread(target=self._watch_call, name="call-watch", daemon=True).start()
            picked = False
            end = time.time() + 50
            while time.time() < end and self._active and not self._cancel.is_set():
                utt = self.listen(wait=max(1.0, end - time.time()), longest=6)
                if utt is None:
                    break
                if is_tone(utt):
                    continue  # ringing
                lang, text = transcribe(utt)
                if text:
                    if self._is_echo(text):
                        log.info("answering: ignored outgoing transcript matching JARVIS's own response")
                        continue
                    self.language = lang
                    self.transcript.append(f"{self.who}: {text}")
                    picked = True
                    break
            if not picked:
                self.summary = "No one answered."
                return
            out = self._think(opening=True)
            self.language = "english"
            out["language"] = "english"
            self.say(str(out.get("say") or GREETINGS.get(self.language, GREETINGS["english"])), self.language)
            self._converse()
        except Exception:
            log.exception("answering: outgoing call failed")
        finally:
            self._finish()

    def _converse(self):
        silent = 0
        while self._active and not self._cancel.is_set() and time.time() - self.started < CALL_MAX_MINUTES * 60:
            utt = self.listen(wait=7)
            if utt is None:
                silent += 1
                if silent >= 2 or not self._active:
                    self.end_reason = self.end_reason or "no one spoke for a while"
                    if self._active:
                        self.say("I'll let the owner know you called. Goodbye!", "english")
                    return
                self.say("Are you still there?", "english")
                continue
            silent = 0
            if is_tone(utt):
                continue
            lang, text = transcribe(utt)
            if not text:
                continue
            if self._is_echo(text):
                log.info("answering: ignored caller transcript matching JARVIS's own response")
                continue
            self.language = "english"
            self.transcript.append(f"{'Caller' if not self.outgoing else self.who}: {text}")
            asked = time.time()
            out = self._think()
            looked = 0
            while out.get("lookup") and looked < 2 and self._active and not self._cancel.is_set():
                looked += 1  # "one moment" while it checks the weather, news or a fact
                self.say(str(out.get("say") or "One moment."), "english")
                out = self._think(note=self._lookup(str(out["lookup"])))
            log.info("answering: call turn: heard %d words, replied with %d words after %.1f s%s",
                     len(text.split()), len(str(out.get("say") or "").split()), time.time() - asked,
                     f" ({looked} look-up{'s' if looked > 1 else ''})" if looked else "")
            self.language = "english"
            out["language"] = "english"
            self.summary = str(out.get("summary") or self.summary)
            if out.get("message_for_owner"):
                self.message = str(out["message_for_owner"])
            if out.get("urgent") and not self.urgent:
                self.urgent = True
                self.owner.notify(f"⚠ Urgent call from {self.who}: {self.message or self.summary or text}")
            self.say(str(out.get("say") or ""), self.language)
            if out.get("end_call"):
                self.end_reason = self.end_reason or "JARVIS said goodbye"
                return

    def _finish(self):
        import messaging
        was_active = self._active
        self._active = False
        if was_active and self._connected and (not self._cancel.is_set() or self._end_on_cancel):
            try:
                messaging.end_call()
            except Exception:
                pass
        if self._cap is not None:
            try:
                self._cap.stop()
            except Exception:
                pass
        if self.route is not None:
            self.route.restore()
        minutes = (time.time() - self.started) / 60
        report = {"who": self.who, "app": self.app, "outgoing": self.outgoing, "when": _now(),
                  "minutes": minutes, "language": self.language or "unknown",
                  "summary": self.summary or ("No one answered." if self.outgoing else "They didn't say much."),
                  "message": self.message, "transcript": list(self.transcript), "urgent": self.urgent}
        turns = sum(1 for t in self.transcript if not t.startswith("JARVIS:"))
        why = self.end_reason or ("time limit" if minutes >= CALL_MAX_MINUTES else "not recorded")
        log.info("answering: call ended (%d turns, %.1f min, language %s; ended: %s)", turns, minutes,
                 report["language"], why)
        if self.transcript or self.outgoing:
            self.owner.notify(("⚠ " if self.urgent else "") +
                              f"📞 {'Called' if self.outgoing else 'Answered a call from'} {self.who} "
                              f"({self.app}, {minutes:.1f} min, {report['language']}). {report['summary']}"
                              + (f"\nMessage: {self.message}" if self.message else ""))
        self.owner._call_done(self, report)


def _now():
    import datetime as _dt
    return _dt.datetime.now()


AGENT: Answerer | None = None  # set by the app
