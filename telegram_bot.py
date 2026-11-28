"""Talk to JARVIS from your phone through your own private Telegram bot.

Setup (once): in Telegram, message @BotFather, send /newbot, pick a name, and paste the token it gives you into
.env as TELEGRAM_BOT_TOKEN=... Restart JARVIS: its window shows a pairing code. Send "/pair <code>" to your bot.
From then on the bot obeys only that chat; everyone else is ignored.

What it does:
- Anything you send (text, or a voice note) is a command, as if you'd said it to JARVIS. The reply comes back here.
- Questions JARVIS would ask out loud (the "say stop to cancel" read-back, the yes/no for risky actions) come here
  as messages, and you answer by replying.
- When you're away from the laptop (no keyboard or mouse for JARVIS_TELEGRAM_AWAY_MINUTES, or it's locked),
  alerts and reminders are sent here too, and new-message alerts say who wrote (but not what, which stays on the
  laptop until you ask). JARVIS_TELEGRAM_ALERTS = away (default) | always | off.
- send_to_phone sends you files, screenshots or text ("send me resume.pdf", "send me a screenshot").
"""
from __future__ import annotations

import ctypes
import io
import json
import queue
import re
import secrets
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

from settings import DATA, env, log, read_json, write_json

TOKEN = env("TELEGRAM_BOT_TOKEN")
ALERTS = env("JARVIS_TELEGRAM_ALERTS", "away").lower()            # away | always | off
AWAY_MINUTES = float(env("JARVIS_TELEGRAM_AWAY_MINUTES", "10"))
STATE_FILE = DATA / "telegram.json"


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def idle_seconds() -> float:
    """Seconds since the last keyboard or mouse input on this PC."""
    info = _LASTINPUTINFO(ctypes.sizeof(_LASTINPUTINFO), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return max(0.0, (ctypes.windll.kernel32.GetTickCount() - info.dwTime) / 1000.0)


def screen_locked() -> bool:
    """True while the lock screen is up (no desktop can be opened for input)."""
    desk = ctypes.windll.user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
    if not desk:
        return True
    ok = ctypes.windll.user32.SwitchDesktop(desk)
    ctypes.windll.user32.CloseDesktop(desk)
    return not ok


def user_away() -> bool:
    return screen_locked() or idle_seconds() >= AWAY_MINUTES * 60


class TelegramBot:
    def __init__(self, on_command: Callable[[str], None], on_status: Callable[[str], None] = lambda s: None,
                 transcribe: Callable[[bytes], str | None] | None = None):
        """on_command(text): a command from the owner. on_status(text): something to show in JARVIS's window."""
        self.on_command = on_command
        self.on_status = on_status
        self.transcribe = transcribe
        self.state = read_json(STATE_FILE, {})
        self.owner: int | None = self.state.get("owner")
        # The pairing code stays the same until a chat pairs, so the link keeps working across restarts.
        self.code = self.state.get("pair_code") or f"{secrets.randbelow(10 ** 6):06d}"
        if self.owner is None and TOKEN and self.state.get("pair_code") != self.code:
            write_json(STATE_FILE, {"pair_code": self.code})
        self.bad_codes = 0
        self.username = ""
        self._answers: queue.Queue[str] = queue.Queue()
        self._waiting = threading.Event()   # a question to the owner is waiting for their reply
        self._stop = threading.Event()
        self._offset = 0

    @property
    def enabled(self) -> bool:
        return bool(TOKEN)

    @property
    def ready(self) -> bool:
        return bool(TOKEN and self.owner)

    def start(self):
        if TOKEN:
            threading.Thread(target=self._run, name="telegram", daemon=True).start()

    def stop(self):
        self._stop.set()

    # ---------- Bot API ----------
    def _api(self, method: str, params: dict | None = None, timeout: float = 20,
             files: dict[str, tuple[str, bytes]] | None = None) -> dict:
        url = f"https://api.telegram.org/bot{TOKEN}/{method}"
        if files:
            boundary = uuid.uuid4().hex
            body = io.BytesIO()
            for k, v in (params or {}).items():
                body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
            for k, (name, data) in files.items():
                safe = name.replace('"', "")
                body.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; filename=\"{safe}\"\r\n"
                           f"Content-Type: application/octet-stream\r\n\r\n".encode())
                body.write(data)
                body.write(b"\r\n")
            body.write(f"--{boundary}--\r\n".encode())
            req = urllib.request.Request(url, data=body.getvalue(),
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        else:
            req = urllib.request.Request(url, data=json.dumps(params or {}).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                out = json.loads(e.read())
            except Exception:
                raise RuntimeError(f"Telegram error {e.code}") from None
        if not out.get("ok"):
            raise RuntimeError(f"Telegram: {out.get('description', 'request failed')}")
        return out.get("result") or {}

    def send(self, text: str, chat: int | None = None) -> bool:
        chat = chat or self.owner
        if not (TOKEN and chat and text):
            return False
        try:
            for i in range(0, len(text), 4000):  # Telegram's message size limit
                self._api("sendMessage", {"chat_id": chat, "text": text[i:i + 4000]})
            return True
        except Exception as e:
            log.warning("telegram send failed: %s", e)
            return False

    def send_file(self, path: Path, caption: str = "") -> str:
        if not self.ready:
            return self.setup_hint()
        if path.stat().st_size > 49 * 2 ** 20:
            return f"{path.name} is over 50 MB, too big for a Telegram bot to send."
        self._api("sendDocument", {"chat_id": self.owner, "caption": caption[:1000]}, timeout=120,
                  files={"document": (path.name, path.read_bytes())})
        return f"Sent {path.name} to your phone."

    def send_photo(self, data: bytes, caption: str = "") -> str:
        if not self.ready:
            return self.setup_hint()
        self._api("sendPhoto", {"chat_id": self.owner, "caption": caption[:1000]}, timeout=60,
                  files={"photo": ("screen.jpg", data)})
        return "Sent the screenshot to your phone."

    def setup_hint(self) -> str:
        if not TOKEN:
            return ("Telegram isn't set up: create a bot with @BotFather in Telegram and put its token in .env as "
                    "TELEGRAM_BOT_TOKEN, then restart JARVIS.")
        return f"Telegram isn't paired yet: send /pair {self.code} to the bot @{self.username or 'your bot'}."

    # ---------- asking the owner (instead of out loud) ----------
    def ask(self, question: str, timeout: float) -> str | None:
        """Send a question and wait for the owner's next message. None if no answer in time."""
        while not self._answers.empty():
            self._answers.get_nowait()
        self._waiting.set()
        try:
            if not self.send(question):
                return None
            try:
                return self._answers.get(timeout=timeout)
            except queue.Empty:
                return None
        finally:
            self._waiting.clear()

    def alert(self, text: str, force: bool = False):
        """Forward an alert when the owner is away from the laptop (or always, per JARVIS_TELEGRAM_ALERTS)."""
        if not self.ready or ALERTS == "off":
            return
        if force or ALERTS == "always" or user_away():
            threading.Thread(target=self.send, args=(text,), daemon=True).start()

    # ---------- receiving ----------
    def _run(self):
        wait = 15.0
        while True:  # offline at start-up (or Telegram down): keep trying instead of staying off until a restart
            try:
                me = self._api("getMe")
                break
            except Exception as e:
                log.warning("Telegram bot unavailable: %s (trying again in %.0f s)", e, wait)
                if wait == 15.0:
                    self.on_status(f"Telegram bot not working yet: {e}. Trying again.")
                if self._stop.wait(wait):
                    return
                wait = min(wait * 2, 300.0)
        self.username = me.get("username", "")
        import messaging  # its own notices, shown by Telegram on this laptop, aren't new messages
        messaging.OWN_CHATS.update(messaging._norm(x) for x in (me.get("first_name"), self.username) if x)
        log.info("Telegram bot @%s ready (%s)", self.username, "paired" if self.owner else "not paired")
        if not self.owner:
            self.on_status(f"📱 Telegram: to control JARVIS from your phone, open  https://t.me/{self.username}"
                           f"?start={self.code}  on the phone and tap Start (or send  /pair {self.code}  to "
                           f"@{self.username})")
        self._take_back()
        while not self._stop.is_set():
            try:
                updates = self._api("getUpdates", {"offset": self._offset, "timeout": 50,
                                                   "allowed_updates": ["message"]}, timeout=65)
            except Exception as e:
                if "webhook" in str(e).lower():  # JARVIS Cloud answered while the laptop was off: take the bot back
                    self._take_back()
                    continue
                log.debug("telegram poll failed: %s", e)
                self._stop.wait(15)  # offline or Telegram down: try again soon
                continue
            for u in updates:
                self._offset = u["update_id"] + 1
                try:
                    self._message(u.get("message") or {})
                except Exception:
                    log.exception("telegram message failed")

    def _take_back(self):
        """Answer Telegram from the laptop again (JARVIS Cloud points the bot at itself while the laptop is off)."""
        try:
            info = self._api("getWebhookInfo")
            if info.get("url"):
                self._api("deleteWebhook", {"drop_pending_updates": False})
                log.info("Telegram: took the bot back from JARVIS Cloud")
        except Exception as e:
            log.debug("telegram webhook check failed: %s", e)
            self._stop.wait(5)

    def _message(self, msg: dict):
        chat = (msg.get("chat") or {}).get("id")
        if not chat or (msg.get("chat") or {}).get("type") != "private":
            return
        text = (msg.get("text") or "").strip()
        if chat != self.owner:
            self._stranger(chat, text)
            return
        if msg.get("voice") or msg.get("audio"):
            text = self._voice_note(msg.get("voice") or msg.get("audio")) or ""
            if not text:
                self.send("Sorry, I couldn't make out that voice note.")
                return
            self.send(f"🎤 “{text}”")
        if not text:
            return
        if text.lower() in ("/unpair", "unpair"):
            self.owner = None
            self.code = f"{secrets.randbelow(10 ** 6):06d}"
            write_json(STATE_FILE, {"pair_code": self.code})
            self.send("Unpaired. This chat no longer controls JARVIS.", chat)
            return
        if text.startswith("/start"):
            self.send("Paired with JARVIS. Send me anything you'd say to it.")
            return
        if self._waiting.is_set():  # the answer to a question JARVIS asked here
            self._answers.put(text)
            return
        self.on_command(text)

    def _stranger(self, chat: int, text: str):
        """Only a message with the right pairing code (shown in JARVIS's window) makes a chat the owner's:
        "/pair 123456", "/start 123456" (from the t.me link), or the code with any other words around it."""
        codes = re.findall(r"(?<!\d)\d{6}(?!\d)", text)
        if self.owner is None and codes and self.bad_codes < 5:
            log.info("telegram: pairing attempt from an unpaired chat")
            if any(secrets.compare_digest(c, self.code) for c in codes[:2]):
                self.owner = chat
                write_json(STATE_FILE, {"owner": chat})
                log.info("Telegram paired")
                self.on_status("📱 Telegram paired: you can now control JARVIS from your phone.")
                self.send("Paired. I'm listening, sir: send me anything you'd say to me at the laptop, "
                          "as text or a voice note.", chat)
            else:
                self.bad_codes += 1
                self.send("That code isn't right. It's shown in JARVIS's window on the laptop.", chat)
            return
        if self.owner is None:
            log.info("telegram: message without a pairing code from an unpaired chat")
            self.send("This is a private assistant. To pair it with your laptop, send the 6-digit code shown in "
                      "JARVIS's window (like /pair 123456).", chat)
        elif text.startswith("/start"):
            self.send("This is a private assistant.", chat)

    def _voice_note(self, voice: dict) -> str | None:
        """Download a voice note and recognise it like a spoken command."""
        if not self.transcribe:
            return None
        info = self._api("getFile", {"file_id": voice["file_id"]})
        with urllib.request.urlopen(f"https://api.telegram.org/file/bot{TOKEN}/{info['file_path']}",
                                    timeout=60) as r:
            data = r.read()
        import av
        import numpy as np
        with av.open(io.BytesIO(data)) as c:
            res = av.AudioResampler(format="s16", layout="mono", rate=16000)
            pcm = [f.to_ndarray().ravel() for frame in c.decode(audio=0) for f in res.resample(frame)]
        if not pcm:
            return None
        return self.transcribe(np.concatenate(pcm).astype(np.int16).tobytes())
