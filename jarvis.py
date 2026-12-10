"""JARVIS — a live, always-listening AI assistant that operates your Windows laptop.

Run:
  pythonw jarvis.py                     open the window
  pythonw jarvis.py --background        start hidden in the system tray (this is what runs at Windows login)
  pythonw jarvis.py --ask "open chrome" send a command to JARVIS (starts it if it isn't running)
"""
from __future__ import annotations

import argparse
import ctypes
import os
import queue
import re
import socket
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import messagebox, simpledialog, ttk

if sys.stdout is None:  # pythonw has no console; some libraries still print
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / ".env"
load_dotenv(ENV_FILE)

import messaging  # noqa: E402
import safety  # noqa: E402  (after load_dotenv so .env settings are read)
import settings  # noqa: E402
import tools  # noqa: E402
import voice  # noqa: E402
import voiceid  # noqa: E402
import telegram_bot  # noqa: E402
import mail_calendar  # noqa: E402
import focus  # noqa: E402
import watchers  # noqa: E402
import languages  # noqa: E402
import presence  # noqa: E402
import recorder  # noqa: E402
import gestures  # noqa: E402
import interpreter  # noqa: E402
import wellbeing  # noqa: E402
import clipboard_history  # noqa: E402
import deadlines  # noqa: E402
import briefing  # noqa: E402
import security  # noqa: E402
import file_index  # noqa: E402
import cloud  # noqa: E402
import answering  # noqa: E402
import holodesk  # noqa: E402
import market  # noqa: E402
import shortcuts  # noqa: E402
import phone  # noqa: E402
import phone_app  # noqa: E402
import playing  # noqa: E402
import marketing  # noqa: E402
import memory_keeper  # noqa: E402
import persona  # noqa: E402
import background as bg_jobs  # noqa: E402  (the app's own 'background' flag is a bool)
from memory import History, Memory  # noqa: E402
from monitor import Monitor, in_quiet_hours  # noqa: E402
from routines import Routines  # noqa: E402
from settings import log  # noqa: E402

BG, PANEL, GOLD, DIM, TEXT, STEEL, RED, ALERT = ("#05070d", "#0b0f17", "#ffb627", "#7a5212", "#f3e9d6",
                                                 "#7dd3fc", "#f87171", "#ff8a3d")
UI_BG, UI_SIDEBAR, UI_CARD = BG, "#090c12", PANEL
UI_TEXT, UI_MUTED, UI_ACCENT, UI_BORDER = TEXT, "#9a8763", GOLD, "#332712"
UI_SELECTED = "#15130d"
UI_ACCENT_DARK = "#934d2d"  # the accent colour while the mouse is over a button
UI_ORB_BG = BG
ULTRON_RED = "#ff2a1f"  # the offline persona's colour (persona.py)
IPC_PORT = int(settings.env("JARVIS_PORT", "47653"))
HOTKEY_TEXT = "Ctrl+Alt+J"
DESK_HOTKEY_TEXT = "Ctrl+Alt+H"

STOP_WORDS = re.compile(r"^\W*(stop|cancel|never\s*mind|shut up|be quiet|quiet|silence|enough|abort|stop it"
                        r"|நிறுத்து|போதும்|रुको|बस|बस करो|बंद करो)\W*$", re.I)
# Ends a voice conversation without asking the AI anything ("that's all", "no thanks", "thank you Jarvis", "bye").
DISMISS = re.compile(
    r"^\W*(?:(?:no|nope|nah|ok|okay|alright|thanks|thank you)[\s,.!]*)*"
    r"(?:that'?s (?:all|it|enough)|that is all|nothing(?: else)?|no thanks?|no thank you|thanks?|thank you|bye|"
    r"goodbye|good ?night|i'?m (?:done|good|fine)|all good|we'?re done|no|nope|nah|not now)"
    r"(?:[\s,.!]+(?:jarvis|sir|bye|for now|that'?s all|thanks|thank you(?: so much)?|a lot))*\W*$", re.I)
# Conversation mode (no wake word) ignores bits of talk that can't be a request: "so yeah", "you know", "I think that".
FILLER = re.compile(r"^\W*(?:(?:so|yeah|yea|ya|um+|uh+|hmm+|mm+|ah+|oh+|er+|like|well|anyway|and|but|that|you know|"
                    r"i mean|i think|i guess|okay so|actually|basically)\W*)+$", re.I)
SILENT = re.compile(r"^\W*<?\s*silent\s*>?\W*$", re.I)  # the AI's way of saying "that wasn't meant for me"


def talk_over_ignored(text: str | None, guest: bool) -> str:
    """Speech that cut JARVIS off mid-sentence: why it wasn't meant for JARVIS ("" = act on it).
    Other people talking, the TV or filler shouldn't stop JARVIS; the owner's voice, the name or "stop" always do."""
    if not text:
        return "nothing clear"
    if FILLER.match(text) or SILENT.match(text):
        return "filler"
    if guest and not STOP_WORDS.match(text) and not voice.WAKE_ANYWHERE.search(text):
        return "not the owner's voice"
    return ""


# "play lo-fi music", "Jarvis, put on the new MrBeast video", "resume the song": quiet starts before the sound does
PLAY_CMD = re.compile(r"^\W*(?:(?:hey|ok|okay)\s+)?(?:jarvis\W+)?(?:(?:please|can you|could you)\s+)?"
                      r"(?:play|put on|start playing|resume|watch)\b", re.I)
# "open the holo desk", "Jarvis, holo desk", "close the command centre": done at once, without asking the AI.
# (Speech recognition often hears "holo" as "hollow", "halo" or "holla".)
DESK_CMD = re.compile(
    r"^\W*(?:(?:hey|ok|okay)\s+)?(?:jarvis\W+)?(?:(?:please|can you|could you)\s+)?"
    r"(?:(open|show|launch|start|bring up|pull up|activate|engage|turn on|switch on|close|hide|exit|shut|dismiss|"
    r"turn off|switch off)(?:\s+up)?\s+)?(?:me\s+)?(?:the\s+|my\s+|your\s+)?"
    r"(?:(?:holo|hollow|halo|holla|hola|hello)[\s-]?(?:desk|deck)|holodesk|holodeck|holographic desk|"
    r"command (?:center|centre))"
    r"(?:\s+(?:mode|now|please|jarvis|sir|up|down))*\W*$", re.I)
_NO_WORDS = {"no", "nope", "nah", "don't", "dont", "not", "cancel", "stop", "negative", "abort", "wait", "never",
             "இல்லை", "இல்ல", "வேண்டாம்", "நிறுத்து", "नहीं", "नही", "मत", "रुको"}
# During the read-back of a message or call: these mean "go ahead now" (silence does too).
GO_AHEAD = re.compile(r"^\W*(?:(?:yes|yeah|yep|ok|okay|sure)[\s,.!]*)?(?:send(?: it)?|go(?: ahead)?|do it|call(?: (?:him|her|them))?"
                      r"|yes|yeah|yep|ok|okay|sure|correct|right)(?:[\s,.!]+(?:please|now|jarvis|sir))*\W*$", re.I)
_YES_KEYS = {"yes", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "proceed", "affirmative",
             "ahead", "ஆமா", "ஆம்", "சரி", "हाँ", "हां", "हा", "ठीक"}
_YES_FILLER = _YES_KEYS | {"go", "do", "it", "please", "hey", "jarvis", "absolutely", "definitely", "that's", "fine",
                           "right", "correct", "i", "confirm", "sir", "है", "जी", "பண்ணு", "செய்"}


def _words(text: str) -> list[str]:
    # Latin letters, plus Indian scripts (letters and their vowel signs) for Tamil/Hindi answers
    return re.findall(r"[a-z']+|[ऀ-ൿ]+", (text or "").lower())


def is_no(text: str) -> bool:
    return any(w in _NO_WORDS for w in _words(text))


def is_yes(text: str) -> bool:
    """Only a short, purely affirmative answer counts, so background chatter can't approve anything."""
    words = _words(text)
    return (0 < len(words) <= 6 and not is_no(text) and all(w in _YES_FILLER for w in words)
            and (any(w in _YES_KEYS for w in words) or " ".join(words) in ("do it", "go for it")))


# ======================================================================================================
# Windows plumbing: single instance, autostart, global hotkey, tray
# ======================================================================================================
def claim_single_instance() -> socket.socket | None:
    """Bind a localhost port; if another JARVIS already holds it, return None."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", IPC_PORT))
        s.listen(4)
        return s
    except OSError:
        s.close()
        return None


def send_to_running(message: str) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", IPC_PORT), timeout=3) as c:
            c.sendall(message.encode("utf-8"))
        return True
    except OSError:
        return False


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command() -> str:
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" "{HERE / "jarvis.py"}" --background'


STARTUP_TASK = "JARVIS (start at sign-in)"


def set_autostart(on: bool) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, "JARVIS", 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(key, "JARVIS")
            except FileNotFoundError:
                pass
    # Windows sometimes skips the Run entry at sign-in (seen 2026-11-28), so a logon task starts JARVIS too (a second
    # start only tells the running one 'noop'). Follow the same setting; nothing happens if the task isn't there.
    threading.Thread(target=_startup_task, args=(on,), name="startup-task", daemon=True).start()


def _startup_task(on: bool) -> None:
    import subprocess
    try:
        subprocess.run(["schtasks", "/Change", "/TN", STARTUP_TASK, "/ENABLE" if on else "/DISABLE"],
                       capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("startup task update failed: %s", e)


def hotkey_loop(on_press, on_desk=None) -> None:
    """Ctrl+Alt+J anywhere in Windows -> talk to JARVIS (and interrupt it if it's speaking).
    Ctrl+Alt+H -> open or close the holo desk."""
    user32 = ctypes.windll.user32
    MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, WM_HOTKEY = 0x1, 0x2, 0x4000, 0x0312
    talk_ok = user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("J"))
    if not talk_ok:
        log.warning("couldn't register %s (another app may own it)", HOTKEY_TEXT)
    desk_ok = on_desk is not None and user32.RegisterHotKey(None, 2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, ord("H"))
    if on_desk is not None and not desk_ok:
        log.warning("couldn't register %s (another app may own it)", DESK_HOTKEY_TEXT)
    if not (talk_ok or desk_ok):
        return
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY:
            (on_desk if msg.wParam == 2 and on_desk is not None else on_press)()


def tray_image():
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, 62, 62), outline=(255, 182, 39, 255), width=5)
    d.ellipse((16, 16, 48, 48), outline=(255, 200, 90, 255), width=3)
    d.ellipse((25, 25, 39, 39), fill=(255, 236, 180, 255))
    return img


class OrbRenderer:
    """Renders the golden orb on a background thread so the window never stutters.

    The UI thread sets `target` = (which, state, level) each tick -- "main", "overlay" or None (nothing visible,
    so nothing is rendered and no CPU is spent) -- and collects finished frames with take(). When the floating
    orb is pinned, both orbs are drawn on each tick (`both`).
    """

    def __init__(self, main_size: int, overlay_size: int):
        import hud
        self.orbs = {"main": hud.Orb(main_size, grain=False),  # clean rings, no dust, drawn near screen size
                     "overlay": hud.Orb(overlay_size, quality=0.7, seed=11)}
        self.target: tuple[str, str, float] | None = None
        self.both = False  # the floating orb is pinned over the desktop: draw it too while the window is open
        self._frames: dict = {}
        self._lock = threading.Lock()
        threading.Thread(target=self._loop, name="orb", daemon=True).start()

    def take(self) -> dict:
        """The newest finished frame of each orb, by name ("main", "overlay")."""
        with self._lock:
            frames, self._frames = self._frames, {}
        return frames

    def _loop(self):
        while True:
            target = self.target
            if target is None:
                time.sleep(0.15)
                continue
            start = time.time()
            which, state, level = target
            try:
                names = [which, "overlay"] if self.both and which == "main" else [which]
                for name in names:
                    img = self.orbs[name].render(state, level, transparent=name == "overlay")
                    with self._lock:
                        self._frames[name] = img
            except Exception:
                log.exception("orb render failed")
                time.sleep(1)
            # calm and cheap when idle, fluid when active; the page hologram is drawn big, so it runs slower
            fps = (10 if state == "idle" else 14) if which == "main" else (18 if state == "idle" else 30)
            time.sleep(max(0.005, 1 / fps - (time.time() - start)))


# ======================================================================================================
# The app
# ======================================================================================================
class StageText:
    """Text drawn on the holo canvas that still answers config() like a label does."""

    def __init__(self, canvas, **options):
        self.canvas = canvas
        self.item = canvas.create_text(0, 0, **options)

    def config(self, **options):
        if "fg" in options:
            options["fill"] = options.pop("fg")
        options.pop("bg", None)
        self.canvas.itemconfigure(self.item, **options)

    configure = config


class CanvasLog:
    """The conversation, written straight on the page hologram: no box and no background, so the orb shows
    through the words. The mouse wheel scrolls back through the last messages."""

    STYLES = {  # tag: (name colour, name font, body colour, body font)
        "you": (STEEL, ("Segoe UI", 10, "bold"), UI_TEXT, ("Segoe UI", 10)),
        "jarvis": (UI_ACCENT, ("Segoe UI", 10, "bold"), UI_TEXT, ("Segoe UI", 10)),
        "tool": (UI_MUTED, ("Segoe UI", 10, "bold"), UI_MUTED, ("Consolas", 9)),
        "alert": (UI_ACCENT, ("Segoe UI", 10, "bold"), UI_ACCENT, ("Segoe UI", 10)),
        "err": (RED, ("Segoe UI", 10, "bold"), RED, ("Segoe UI", 10)),
    }

    def __init__(self, canvas, keep: int = 150):
        self.canvas = canvas
        self.keep = keep
        self.entries: list[tuple[str, str, str]] = []
        self.styles = {tag: list(style) for tag, style in self.STYLES.items()}
        self.x, self.top, self.width, self.bottom = 46, 200, 700, 600
        self.offset = 0.0  # pixels scrolled back from the newest message
        self.height = 0.0
        canvas.bind("<MouseWheel>", self._wheel, add="+")

    # -- the part of the Text widget's interface that the rest of JARVIS uses --
    def insert(self, _index, text: str, tag: str | None = None):
        self.message("", text, tag or "tool")

    def delete(self, *_args):
        self.entries.clear()
        self.offset = 0.0
        self._draw()

    def see(self, *_args):
        if self.offset:
            self.offset = 0.0
            self._draw()

    def configure(self, **_options):
        return None

    define = configure

    def tag_config(self, tag: str, foreground: str | None = None, **_options):
        style = self.styles.get(tag)
        if style is not None and foreground:
            style[0] = style[2] = foreground
            self._draw()

    # -- drawing --
    def message(self, who: str, text: str, tag: str = "tool"):
        if tag not in self.styles:
            tag = "tool"
        self.entries.append((who or "", text, tag))
        del self.entries[:-self.keep]
        self.offset = 0.0
        self._draw()

    def place(self, x: int, top: int, width: int, bottom: int):
        self.x, self.top, self.width, self.bottom = int(x), int(top), max(160, int(width)), int(bottom)
        self._draw()

    def _draw(self):
        canvas = self.canvas
        canvas.delete("log")
        y = float(self.top)
        for who, text, tag in self.entries:
            name_colour, name_font, body_colour, body_font = self.styles[tag]
            if who:
                item = canvas.create_text(self.x, y, text=who, fill=name_colour, font=name_font, anchor="nw",
                                          tags=("log",))
                y = self._bottom(item, y) + 3
            for line in (text or "").splitlines():
                if not line.strip():
                    y += 7
                    continue
                item = canvas.create_text(self.x, y, text=line, fill=body_colour, font=body_font, anchor="nw",
                                          width=self.width, tags=("log",))
                y = self._bottom(item, y) + 4
            y += 8
        self.height = y - self.top
        view = max(60, self.bottom - self.top)
        self.offset = max(0.0, min(self.offset, max(0.0, self.height - view)))
        if self.height <= view:
            shift = 0.0  # short conversation: it starts at the top, under its heading
        else:
            shift = (self.bottom - self.offset) - (self.top + self.height)  # newest words at the bottom
        for item in canvas.find_withtag("log"):
            canvas.move(item, 0, shift)
            box = canvas.bbox(item)
            inside = bool(box) and box[3] > self.top and box[1] < self.bottom
            canvas.itemconfigure(item, state="normal" if inside else "hidden")

    def _bottom(self, item, y: float) -> float:
        box = self.canvas.bbox(item)
        return float(box[3]) if box else y + 18

    def _wheel(self, event):
        if self.height <= self.bottom - self.top:
            return
        self.offset += (event.delta / 120) * 60
        self._draw()


class JarvisApp:
    def __init__(self, root: tk.Tk, server: socket.socket | None, background: bool, smoke: float = 0,
                 first_command: str = ""):
        self.root = root
        self.smoke = smoke
        self.ui_q: queue.Queue = queue.Queue()
        self.jobs: queue.Queue = queue.Queue()
        self.busy = False
        self.state = "idle"
        self.follow_up_pending = False
        self.owner_follow_up: str | None = None  # the last words heard without the wake word in the owner's voice
        self.confirm_listen_pending = False
        self.pending_confirm = None  # callable(bool) while a yes/no dialog is open
        self.pending_last_chance = None  # callable(bool) while a message/call is read back before it happens
        self.last_chance_listen = False
        self.last_chance_id = 0
        self.last_chance_deadline = 0.0
        self.queued_messages: list = []  # new messages to announce once JARVIS is free
        self.queued_info: list = []  # background "done" notices to say once JARVIS is free
        self.work_gen = 0  # bumped when the owner's new request drops the task JARVIS was doing
        self.confirm_dialog = None
        self.confirm_id = 0
        self.hidden_hint_shown = False
        self.tray = None

        first = settings.first_run()
        self.cfg = settings.load()
        if smoke:  # self-test: no sound, never open the microphone, don't touch settings or startup
            self.cfg.update(speak=False, wake_word=False)
            voice.MIC_OK = False
        else:
            settings.save(self.cfg)

        # --- components ---
        self.speaker = voice.Speaker()
        self.speaker.enabled = self.cfg["speak"]
        self.memory = Memory()
        self.history = History()
        self.routines = Routines(on_fire=lambda r, late: self.ui_q.put(("routine", (r, late))))
        tools.MEMORY, tools.ROUTINES = self.memory, self.routines
        if not smoke:
            memory_keeper.start(self.memory)  # learns facts and day summaries from the archive while idle
        safety.confirm = self.confirm_from_worker
        messaging.LAST_CHANCE = self.last_chance_from_worker
        messaging.MEMORY = self.memory
        languages.apply_saved()  # listen in the language chosen last time
        self.voice_id = voiceid.VoiceID()
        voice.SPEAKER_CHECK = self.voice_id.check
        tools.VOICE_ID = self.voice_id
        if not smoke:
            threading.Thread(target=self._prepare_voice_id, name="voice-id", daemon=True).start()
        self.desk = holodesk.HoloDesk(self)  # serves nothing until it is first opened
        tools.DESK = self.desk

        self._build_ui()
        self.brain = None
        self.ensure_api_key()
        threading.Thread(target=self._worker, name="brain", daemon=True).start()

        self.ears = voice.Ears(on_wake=lambda: self.ui_q.put(("wake", None)),
                               on_heard=lambda text, tag, speaker=None: self.ui_q.put(("heard", (text, tag, speaker))),
                               on_error=lambda m: self.ui_q.put(("error", m)),
                               is_speaking=lambda: self.speaker.busy,
                               on_barge=lambda: self.ui_q.put(("barge", None)))
        self.ears.set_wake(self.cfg["wake_word"])
        self.monitor = Monitor(alert=lambda m, crit: self.ui_q.put(("alert", (m, crit))),
                               probe_host=self.brain.base_url, on_network=self._network_changed)
        self.brain.online = lambda: self.monitor.online
        voice.IS_OFFLINE = self.brain.offline  # offline: local speech recognition and the built-in voice
        persona.on_change(lambda mode: self.ui_q.put(("persona", mode)))  # Ultron re-themes the window
        self.monitor.start()
        self.routines.start()
        self.message_watcher = messaging.MessageWatcher(on_new=self._on_new_messages)
        self.current_origin = ""  # where the request being worked on came from (typed, voice, telegram...)
        self.telegram = telegram_bot.TelegramBot(on_command=lambda t: self.ui_q.put(("telegram", t)),
                                                 on_status=lambda t: self.ui_q.put(("note", t)),
                                                 transcribe=voice.transcribe)
        tools.TELEGRAM = self.telegram
        self.focus = focus.FocusMode(say=lambda t: self.ui_q.put(("focus_say", t)),
                                     on_end=lambda: self.ui_q.put(("focus_end", None)))
        self.focus_held: list = []  # messages that arrived during a focus session
        tools.FOCUS = self.focus
        # Watching a video, listening to music or playing a game: JARVIS keeps its own news until it stops
        self.playing = playing.Playing(on_change=lambda on: self.ui_q.put(("playing", on)), check_phone=not smoke)
        self.playing_held: list = []  # messages that arrived meanwhile
        self.playing_info: list = []  # notices JARVIS would have said meanwhile
        self.watchers = watchers.Watchers(alert=lambda m: self.ui_q.put(("alert", (m, False))),
                                          resolve=tools._resolve,
                                          fetch_text=lambda url: tools.read_webpage(url, max_chars=20000))
        tools.WATCHERS = self.watchers
        self._last_gesture_note = 0.0
        self.events_log: list[tuple[float, str, str]] = []  # (time, kind, text) of what happened, for "welcome back"
        self.presence = presence.Presence(on_return=lambda s: self.ui_q.put(("welcome", s)),
                                          on_lock=lambda: self.ui_q.put(("note", "🔒 Locked the PC: nobody was at it.")))
        tools.PRESENCE = self.presence
        tools.NOTIFY = lambda m: self.ui_q.put(("info", m))
        self.recorder = recorder.Recorder(notify=tools.NOTIFY)
        tools.RECORDER = self.recorder
        self.gestures = gestures.Gestures(on_gesture=lambda a: self.ui_q.put(("gesture", a)))
        tools.GESTURES = self.gestures
        self.interpreter = interpreter.INTERPRETER
        voice.TRANSCRIBERS["interpret"] = self.interpreter.transcribe  # hears several languages
        self.interp_wait = False   # an interpreter recording is being recognised
        self.translating = False   # ...or translated and spoken
        self.wellbeing = wellbeing.Wellbeing(
            say=lambda t: self.ui_q.put(("care", t)),
            busy=lambda: self.focus.active or self.recorder.session is not None or self.interpreter.active)
        tools.WELLBEING = self.wellbeing
        self.deadlines = deadlines.DEADLINES
        self.deadlines.say = lambda t: self.ui_q.put(("info", t))
        self.calendar_alerts = mail_calendar.CalendarAlerts(alert=lambda m: self.ui_q.put(("alert", (m, False))))
        tools.SPEAKER = self.speaker
        self.proactive = briefing.Proactive(
            say=lambda t: self.ui_q.put(("briefing", t)), idle_seconds=telegram_bot.idle_seconds,
            locked=telegram_bot.screen_locked,
            busy=lambda: self.focus.active or self.recorder.session is not None or self.interpreter.active)
        tools.PROACTIVE = self.proactive
        self.intruder = security.IntruderAlert(send_photo=lambda b, c: self.telegram.send_photo(b, c),
                                               send_text=lambda t: self.telegram.send(t))
        tools.INTRUDER = self.intruder
        # answering mode: replies to messages and answers calls for the owner, only after they turn it on by voice
        answering.AGENT = answering.Answerer(notify=lambda t: self.ui_q.put(("answered", t)),
                                             idle_seconds=telegram_bot.idle_seconds,
                                             on_call_change=lambda on: self.ui_q.put(("on_call", on)),
                                             busy=lambda: (self.busy or self.ears.listening or self.speaker.busy
                                                           or bool(self.pending_confirm or self.pending_last_chance)
                                                           or bool(self.playing.screen)))  # (no WhatsApp over a
                                                                                           # full-screen film/game)
        bg_jobs.JOBS = bg_jobs.Jobs(notify=lambda t: self.ui_q.put(("info", t)))
        market.ALERT = lambda m: self.ui_q.put(("alert", (m, False)))     # price alerts
        marketing.NOTIFY = lambda t: self.ui_q.put(("info", t))           # follow-ups due
        self.on_call = False
        if not smoke:
            market.start()      # only checks prices while there are alerts
            marketing.start()   # a nudge when lead follow-ups are due
            answering.AGENT.start()
            cloud.CLOUD.start()  # heartbeat to JARVIS Cloud (if set up), before Telegram takes the bot back
            self.message_watcher.start()
            self.playing.start()
            self.telegram.start()
            self.calendar_alerts.start()
            self.presence.start()
            self.recorder.recover()  # finish a recording that was cut short last time
            self.gestures.start()  # only if the user turned gesture control on
            self.wellbeing.start()  # screen time; eye breaks and posture only if turned on
            clipboard_history.HISTORY.start()  # in memory only
            self.deadlines.start()  # reminders; the daily email check only if turned on
            self.proactive.start()  # morning briefing, two-hour break nudge
            self.intruder.start()  # does nothing until the user turns it on
            file_index.INDEX.start()  # file search by content (slowly, in the background)
            try:  # the day's YouTube Shorts, made and uploaded by themselves (only if JARVIS_STUDIO_AUTOPILOT=on)
                import youtube_studio
                youtube_studio.AUTOPILOT.start()
            except Exception:
                log.exception("YouTube autopilot didn't start")

        self._start_tray()
        if not smoke:
            threading.Thread(target=hotkey_loop, args=(lambda: self.ui_q.put(("hotkey", None)),
                                                       lambda: self.ui_q.put(("desk_toggle", None))),
                             name="hotkey", daemon=True).start()
            try:
                set_autostart(self.cfg["start_with_windows"])
            except OSError as e:
                log.warning("autostart update failed: %s", e)
        if server:
            threading.Thread(target=self._ipc_loop, args=(server,), name="ipc", daemon=True).start()

        if background:
            root.withdraw()
        self.animate()
        self.pump()
        self.greet(first)
        if first_command:
            self.handle(first_command, "typed")
        if smoke:
            root.after(int(smoke * 1000), self.quit)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = self.root
        root.title("J.A.R.V.I.S.")
        try:  # text at 100% of the screen's own scale (120 dpi here; it was capped to 96 dpi, so 80% of this)
            root.tk.call("tk", "scaling", float(root.winfo_fpixels("1i")) / 72.0)
        except (ValueError, tk.TclError):
            pass
        # Fit the screen: 1440x900 does not fit a 1536x864 laptop, and the composer ended up below the
        # bottom edge.
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w, h = min(1440, sw - 40), min(900, sh - 80)
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")
        root.configure(bg=UI_BG)
        root.minsize(min(920, w), min(640, h))
        root.protocol("WM_DELETE_WINDOW", self.hide_window)
        root.bind("<Escape>", lambda e: self.stop_all())
        root.report_callback_exception = lambda *a: log.error("Tk callback error", exc_info=a)

        from PIL import Image, ImageTk
        scale = max(1.0, root.winfo_fpixels("1i") / 96)
        self.orb_size = int(min(300, max(200, 250 * scale)))  # the floating orb keeps its own small window
        overlay_size = int(self.orb_size * 0.62)
        # The page hologram is drawn at 1.2x the screen height, so it fills the page without a big, blurry
        # stretch: a 1080p screen renders it at 1296 px instead of the old 520 px.
        holo_size = int(min(1400, max(900, sh * 1.2)))
        self.overlay_photo = ImageTk.PhotoImage(Image.new("RGB", (overlay_size, overlay_size), (0, 0, 0)))
        self.back_photo = ImageTk.PhotoImage(Image.new("RGB", (w, h), BG))
        self._page_size = (w, h)
        self._page_black = Image.new("RGB", (w, h), (0, 0, 0))
        self._page_bg = Image.new("RGB", (w, h), BG)
        self.renderer = OrbRenderer(holo_size, overlay_size)

        root.grid_rowconfigure(0, weight=1)
        root.grid_columnconfigure(1, weight=1)
        self.sidebar = tk.Frame(root, bg=UI_SIDEBAR, width=260, padx=18, pady=20)
        self.sidebar.grid(row=0, column=0, sticky="ns")
        self.sidebar.grid_propagate(False)
        self.sidebar_visible = True

        # The page is one canvas: the hologram fills it, and the top bar, the title and the conversation are
        # written straight on it with nothing behind them, so the orb shows through the words.
        self.stage = tk.Canvas(root, bg=BG, highlightthickness=0, bd=0, width=1, height=1)
        self.stage.grid(row=0, column=1, sticky="nsew")
        self.holo = self.stage.create_image(0, 0, image=self.back_photo, anchor="nw", tags=("holo",))
        self.stage.tag_bind("holo", "<Button-1>", lambda e: self.talk())

        brand = tk.Frame(self.sidebar, bg=UI_SIDEBAR)
        brand.pack(fill="x", pady=(0, 28))
        tk.Label(brand, text="◉", fg=UI_ACCENT, bg=UI_SIDEBAR,
                 font=("Segoe UI Symbol", 22, "bold")).pack(side="left", padx=(0, 10))
        tk.Label(brand, text="J.A.R.V.I.S.", fg=UI_TEXT, bg=UI_SIDEBAR,
                 font=("Segoe UI", 15, "bold")).pack(side="left")

        new_chat = tk.Button(self.sidebar, text="＋  New chat", command=self.new_chat,
                             bg=UI_ACCENT, fg="#ffffff", activebackground=UI_ACCENT_DARK,
                             activeforeground="#ffffff", relief="flat", bd=0,
                             font=("Segoe UI", 11, "bold"), padx=12, pady=11, cursor="hand2")
        new_chat.pack(fill="x", pady=(0, 28))
        tk.Label(self.sidebar, text="YOUR SPACE", fg=UI_MUTED, bg=UI_SIDEBAR,
                 font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 9))
        self.current_chat = tk.Label(self.sidebar, text="●  Current conversation",
                                     fg=UI_TEXT, bg=UI_SELECTED, anchor="w",
                                     font=("Segoe UI", 10), padx=11, pady=10)
        self.current_chat.pack(fill="x")
        tk.Label(self.sidebar, text="JARVIS assistant", fg=UI_MUTED, bg=UI_SIDEBAR,
                 font=("Segoe UI", 9), padx=29).pack(anchor="w", pady=(3, 18))
        self._sidebar_button(self.sidebar, "Holo desk", self.open_desk)
        self._sidebar_button(self.sidebar, "Routines", self.show_routines)

        prefs = tk.Frame(self.sidebar, bg=UI_SIDEBAR)
        prefs.pack(side="bottom", fill="x", pady=(18, 0))
        tk.Label(prefs, text="PREFERENCES", fg=UI_MUTED, bg=UI_SIDEBAR,
                 font=("Segoe UI", 9, "bold")).pack(anchor="w", pady=(0, 8))
        self.vars = {}
        for key, label in (("wake_word", "Wake word"), ("speak", "Speak replies"),
                           ("start_with_windows", "Start with Windows")):
            var = tk.BooleanVar(value=self.cfg[key])
            self.vars[key] = var
            tk.Checkbutton(prefs, text=label, variable=var, command=lambda k=key: self.set_option(k),
                           bg=UI_SIDEBAR, fg=UI_TEXT, selectcolor=UI_CARD, activebackground=UI_SIDEBAR,
                           activeforeground=UI_ACCENT, font=("Segoe UI", 9), anchor="w",
                           padx=0).pack(fill="x", pady=3)

        # top bar, drawn on the page: the menu, the name, the status and Restart
        self.stage.create_text(26, 34, text="☰", fill=UI_MUTED, font=("Segoe UI", 15), anchor="w",
                               tags=("menu",))
        self.stage.tag_bind("menu", "<Button-1>", lambda e: self.toggle_sidebar())
        self.stage.create_text(64, 34, text="JARVIS", fill=UI_TEXT, font=("Segoe UI", 11, "bold"), anchor="w",
                               tags=("brand",))
        self.status_lbl = StageText(self.stage, text="ONLINE", fill=UI_ACCENT, font=("Segoe UI", 9, "bold"),
                                    anchor="ne")
        self.stage.create_text(0, 0, text="Restart", fill=UI_ACCENT, font=("Segoe UI", 9, "bold"),
                               anchor="se", tags=("restart",))
        self.stage.tag_bind("restart", "<Button-1>", lambda e: self.restart())

        self.title_lbl = StageText(self.stage, text="J . A . R . V . I . S", fill=UI_ACCENT,
                                   font=("Segoe UI", 21, "bold"), anchor="center")
        self.stage.create_text(0, 0, text="Your personal assistant, ready when you are.", fill=UI_MUTED,
                               font=("Segoe UI", 10), anchor="center", tags=("subtitle",))
        self.stage.create_text(0, 0, text="Conversation", fill=UI_TEXT, font=("Segoe UI", 11, "bold"),
                               anchor="w", tags=("convo",))
        self.log = CanvasLog(self.stage)

        # The input bar is placed by _layout at the bottom of the page, so it never falls off the window.
        self.bottom = tk.Frame(self.stage, bg=UI_BG)
        composer = tk.Frame(self.bottom, bg=UI_CARD, padx=12, pady=10, highlightthickness=1,
                            highlightbackground=UI_BORDER)
        composer.grid_columnconfigure(0, weight=1)
        self.entry = tk.Text(composer, bg=UI_CARD, fg=UI_TEXT, insertbackground=UI_ACCENT, relief="flat",
                             font=("Segoe UI", 11), wrap="word", height=3, padx=3, pady=3)
        self.entry.grid(row=0, column=0, sticky="ew", padx=(2, 12))
        self.input_placeholder = "Message JARVIS...  (Enter to send · Shift+Enter for newline)"
        self.entry.insert("1.0", self.input_placeholder)
        self.entry.configure(fg=UI_MUTED)
        self.entry.bind("<FocusIn>", self._clear_input_hint)
        self.entry.bind("<FocusOut>", self._restore_input_hint)
        self.entry.bind("<Return>", self.submit_text)
        self.entry.bind("<KP_Enter>", self.submit_text)
        self.entry.bind("<Shift-Return>", self.insert_line_break)
        self.entry.bind("<Shift-KP_Enter>", self.insert_line_break)
        self.entry.bind("<Control-Return>", self.submit_text)
        self.entry.bind("<Control-KP_Enter>", self.submit_text)

        buttons = tk.Frame(composer, bg=UI_CARD)
        buttons.grid(row=0, column=1, sticky="se")
        self._composer_button(buttons, "🎤", self.talk).pack(side="left", padx=3)
        self._composer_button(buttons, "■", self.stop_all).pack(side="left", padx=3)
        send_button = tk.Button(buttons, text="➤", command=self.submit_text, bg=UI_ACCENT, fg="#ffffff",
                                activebackground=UI_ACCENT_DARK, activeforeground="#ffffff", relief="flat", bd=0,
                                font=("Segoe UI Symbol", 14, "bold"), width=3, height=1, cursor="hand2")
        send_button.pack(side="left", padx=(3, 0))

        composer_footer = tk.Frame(self.bottom, bg=UI_BG)
        model_row = tk.Frame(composer_footer, bg=UI_BG)
        model_row.pack(side="left")
        tk.Label(model_row, text="MODEL", fg=UI_MUTED, bg=UI_BG,
                 font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 8))
        self.model_var = tk.StringVar(value="Auto (recommended)")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("Jarvis.TCombobox", fieldbackground=UI_CARD, background=UI_CARD,
                        foreground=UI_TEXT, bordercolor=UI_BORDER, arrowcolor=UI_MUTED, arrowsize=12, padding=5)
        style.map("Jarvis.TCombobox", fieldbackground=[("readonly", UI_CARD)],
                  foreground=[("readonly", UI_TEXT)], background=[("active", UI_SIDEBAR)])
        self.model_select = ttk.Combobox(model_row, textvariable=self.model_var, state="readonly",
                                         width=31, style="Jarvis.TCombobox")
        self.model_select["values"] = ("Auto (recommended)",)
        self.model_select.pack(side="left")
        self.model_select.bind("<<ComboboxSelected>>", self._set_model_preference)
        self.model_note = tk.Label(model_row, text="Auto backups",
                                   fg=UI_MUTED, bg=UI_BG, font=("Segoe UI", 8))
        self.model_note.pack(side="left", padx=(8, 0))

        self.hint = tk.Label(composer_footer, text="", fg=UI_MUTED, bg=UI_BG,
                             font=("Segoe UI", 8), anchor="e", justify="right", wraplength=360)
        self.hint.pack(side="right", padx=(10, 0))

        composer.pack(side="top", fill="x")
        composer_footer.pack(side="top", fill="x", pady=(8, 0))
        self.bottom_item = self.stage.create_window(w // 2, h - 22, window=self.bottom, anchor="s")
        self.stage.bind("<Configure>", self._on_stage_resize)
        self._build_overlay(overlay_size)

    def _on_stage_resize(self, _event=None):
        job = getattr(self, "_layout_job", None)
        if job:
            self.root.after_cancel(job)
        self._layout_job = self.root.after(80, self._layout)

    def _layout(self):
        """Place the page parts on the canvas: the top bar, the title, the conversation and the input bar."""
        self._layout_job = None
        w = max(360, self.stage.winfo_width())
        h = max(360, self.stage.winfo_height())
        pad = 46
        self.stage.coords("menu", 26, 34)
        self.stage.coords("brand", 64, 34)
        self.stage.coords(self.status_lbl.item, w - 26, 18)
        self.stage.coords("restart", w - 26, 58)
        # The title block is stacked from the real text heights, so it still fits at any display scale.
        self.stage.update_idletasks()
        title_h, sub_h, convo_h = (self._text_height(self.title_lbl.item), self._text_height("subtitle"),
                                   self._text_height("convo"))
        y = 66.0
        self.stage.coords(self.title_lbl.item, w / 2, y + title_h / 2)
        y += title_h + round(title_h * 0.22)
        self.stage.coords("subtitle", w / 2, y + sub_h / 2)
        y += sub_h + round(sub_h * 1.4)
        self.stage.coords("convo", pad, y + convo_h / 2)
        y += convo_h + round(convo_h * 0.5)
        self.stage.coords(self.bottom_item, w / 2, h - 22)
        self.stage.itemconfigure(self.bottom_item, width=max(320, w - 2 * pad))
        self.stage.update_idletasks()
        box = self.stage.bbox(self.bottom_item)
        bar_top = box[1] if box else h - 150
        self.log.place(pad, int(y), w - 2 * pad, bar_top - 12)

    def _text_height(self, item) -> float:
        """The drawn height of a canvas text item, so the page stacks its words from real sizes."""
        box = self.stage.bbox(item)
        return float(box[3] - box[1]) if box else 20.0

    def _sidebar_button(self, parent, text: str, command):
        tk.Button(parent, text=text, command=command, bg=UI_SIDEBAR, fg=UI_TEXT,
                  activebackground=UI_SELECTED, activeforeground=UI_ACCENT, relief="flat", bd=0,
                  font=("Segoe UI", 10), anchor="w", padx=10, pady=8, cursor="hand2").pack(fill="x", pady=2)

    def _composer_button(self, parent, text: str, command):
        return tk.Button(parent, text=text, command=command, bg=UI_CARD, fg=UI_ACCENT,
                         activebackground=UI_SIDEBAR, activeforeground=UI_ACCENT, relief="flat",
                         font=("Segoe UI", 12), width=3, height=1, cursor="hand2", bd=0)

    def _clear_input_hint(self, _event=None):
        if self.entry.get("1.0", "end-1c") == self.input_placeholder:
            self.entry.delete("1.0", "end")
            self.entry.configure(fg=UI_TEXT)

    def _restore_input_hint(self, _event=None):
        if not self.entry.get("1.0", "end-1c").strip():
            self.entry.delete("1.0", "end")
            self.entry.insert("1.0", self.input_placeholder)
            self.entry.configure(fg=UI_MUTED)

    def toggle_sidebar(self):
        if self.sidebar_visible:
            self.sidebar.grid_remove()
        else:
            self.sidebar.grid()
        self.sidebar_visible = not self.sidebar_visible

    def restart(self):
        import subprocess
        try:
            subprocess.Popen([sys.executable, str(HERE / "jarvis.py"), "--restart"], cwd=HERE,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            log.exception("couldn't restart JARVIS")
            messagebox.showerror("JARVIS", f"Couldn't restart JARVIS: {e}", parent=self.root)
            return
        self.quit()

    def refresh_model_options(self):
        routes = getattr(self.brain, "routes", [])
        values = ("Auto (recommended)", *(route.label for route in routes))
        self.model_select["values"] = values
        preferred = getattr(self.brain, "preferred_route", None)
        self.model_var.set(preferred if preferred in values else values[0])

    def _set_model_preference(self, _event=None):
        if self.brain is None:
            return
        selected = self.model_var.get()
        self.brain.preferred_route = None if selected == "Auto (recommended)" else selected
        self.model_note.config(text=("Auto backups" if self.brain.preferred_route is None
                                     else "Preferred · backups on"))

    def _build_overlay(self, size: int):
        """A frameless, see-through golden orb that floats over the desktop and over other windows. Drag it with
        the mouse to any place on the screen; a click without a drag opens JARVIS. The place is remembered."""
        ov = tk.Toplevel(self.root, bg="#000000")
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.attributes("-transparentcolor", "#000000")
        self.overlay_orb = tk.Label(ov, image=self.overlay_photo, bg="#000000", bd=0, cursor="hand2")
        self.overlay_orb.pack()
        self.caption = tk.Label(ov, text="", fg=GOLD, bg=PANEL, font=("Segoe UI", 10), wraplength=320,
                                justify="center", padx=10, pady=6)
        for w in (self.overlay_orb, self.caption):
            w.bind("<ButtonPress-1>", self._overlay_press)
            w.bind("<B1-Motion>", self._overlay_drag)
            w.bind("<ButtonRelease-1>", self._overlay_release)
        ov.withdraw()
        self.overlay = ov
        self.overlay_visible = False
        self.overlay_idle_since = 0.0
        self.overlay_size = size
        self.overlay_pos = self._saved_orb_pos()
        self._orb_drag = None

    def _saved_orb_pos(self):
        """Where the user last dropped the floating orb, if that place is still on the screen."""
        pos = self.cfg.get("orb_pos")
        try:
            x, y = int(pos[0]), int(pos[1])
        except (TypeError, ValueError, IndexError):
            return None
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        if -self.overlay_size < x < sw - 40 and 0 <= y < sh - 40:
            return x, y
        return None

    def _overlay_press(self, event):
        self._orb_drag = (event.x_root, event.y_root, self.overlay.winfo_x(), self.overlay.winfo_y())
        return "break"

    def _overlay_drag(self, event):
        """Move the floating orb with the mouse, over any window, but keep it on the screen."""
        if self._orb_drag is None:
            return "break"
        sx, sy, ox, oy = self._orb_drag
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x = max(0, min(ox + event.x_root - sx, sw - 60))
        y = max(0, min(oy + event.y_root - sy, sh - 60))
        self.overlay.geometry(f"+{x}+{y}")
        return "break"

    def _overlay_release(self, event):
        if self._orb_drag is None:
            return "break"
        sx, sy = self._orb_drag[0], self._orb_drag[1]
        self._orb_drag = None
        if abs(event.x_root - sx) + abs(event.y_root - sy) <= 6:  # a click, not a drag: open the window
            self.show_window()
            return "break"
        self.overlay_pos = (self.overlay.winfo_x(), self.overlay.winfo_y())
        self.cfg["orb_pos"] = list(self.overlay_pos)
        if not self.smoke:
            settings.save(self.cfg)
        return "break"

    def set_caption(self, text: str):
        text = " ".join((text or "").split())
        self.caption.config(text=text[:180] + ("…" if len(text) > 180 else ""))
        if text:
            self.caption.pack(pady=(4, 0))
        else:
            self.caption.pack_forget()
        if getattr(self, "overlay_visible", False):
            self._place_overlay()  # keep it anchored above the taskbar as the caption grows

    def _place_overlay(self):
        if getattr(self, "overlay_pos", None):  # where the user dropped it: stay there
            self.overlay.geometry(f"+{self.overlay_pos[0]}+{self.overlay_pos[1]}")
            return
        self.overlay.update_idletasks()
        w = max(self.overlay.winfo_reqwidth(), self.overlay_size)
        h = self.overlay.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self.overlay.geometry(f"+{sw - w - 28}+{sh - h - 70}")

    def _update_overlay(self, shown: str):
        """Show the floating orb when JARVIS is active while its window is hidden; hide it a moment after."""
        main_visible = self.root.winfo_viewable()
        active = shown != "idle" or self.pending_confirm is not None
        now = time.time()
        if active:
            self.overlay_idle_since = now
        want = self.cfg["orb_pinned"] or (not main_visible and (active or now - self.overlay_idle_since < 4.0))
        if want and not self.overlay_visible:
            self.overlay.deiconify()
            self.overlay.attributes("-topmost", True)  # before placing: re-asserting topmost resets the position
            self._place_overlay()
            self.overlay_visible = True
        elif not want and self.overlay_visible:
            self.overlay.withdraw()
            self.overlay_visible = False
            self.set_caption("")

    def write(self, who: str, text: str, tag: str):
        if who == "JARVIS" and persona.is_ultron():
            who = "ULTRON"
        self.desk.note(who, text, tag)  # the holo desk's conversation panel (memory only)
        self.log.message(who, text, tag)

    def say(self, text: str):
        self.write("JARVIS", text, "jarvis")
        self.set_caption(text)
        self.speaker.say(text)

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def hide_window(self):
        self.root.withdraw()
        if not self.hidden_hint_shown:
            self.hidden_hint_shown = True
            self.notify(f"Still here in the tray. Say \"Hey Jarvis\" or press {HOTKEY_TEXT}.")

    def notify(self, message: str, title: str = "J.A.R.V.I.S."):
        try:
            if self.tray is not None:
                self.tray.notify(message[:250], title)
        except Exception:
            log.exception("tray notification failed")

    # ------------------------------------------------------------------ setup
    def _prepare_voice_id(self):
        """Get the voice ID model, and learn the owner's voice from their voice check recordings if it can."""
        if voiceid.MODE == "off" or not voiceid.download_model() or self.voice_id.active:
            return
        added = self.voice_id.enroll_files(voiceid.voice_check_recordings())
        if added:
            log.info("voice ID: learnt the owner's voice from %d voice check recordings", added)
        if not self.voice_id.active:
            log.info("voice ID: owner's voice not known yet (say 'learn my voice')")

    def _network_changed(self, up: bool) -> str | None:
        """The internet dropped or came back (monitor thread). Offline: load the local brain and the offline
        speech recognition now, so the next command doesn't wait for them."""
        if not up:
            voice.prewarm_offline_stt()
        return self.brain.network_changed(up)

    def ensure_api_key(self):
        has_key = any(os.environ.get(k) for k in ("JARVIS_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"))
        if not has_key:
            self.root.deiconify()
            key = simpledialog.askstring(
                "Google Gemini API key",
                "Paste your free Google Gemini API key.\n"
                "Get one at https://aistudio.google.com/apikey (no credit card).\n"
                "It will be saved in .env next to jarvis.py.",
                parent=self.root, show="*")
            if not key:
                messagebox.showerror("JARVIS", "An API key is required. Add JARVIS_API_KEY to .env and restart.")
                self.root.destroy()
                raise SystemExit
            key = key.strip()
            with open(ENV_FILE, "a", encoding="utf-8") as f:
                f.write(f"\nJARVIS_API_KEY={key}\n")
            os.environ["JARVIS_API_KEY"] = key
        from brain import Brain
        self.brain = Brain(memory=self.memory, history=self.history, routines=self.routines,
                           on_status=lambda s: self.ui_q.put(("state", s)),
                           on_tool=lambda t: self.ui_q.put(("tool", t)),
                           on_say=lambda s: self.ui_q.put(("interim", s)))
        self.refresh_model_options()
        shortcuts.prepare()  # the Start menu's apps, for instant "open Discord"
        phone.ON_STEP = lambda t: self.ui_q.put(("tool", f"📱 {t}"))
        # JARVIS on the phone: the app's page, reached from the phone through the debugging link
        self.phone_app = phone_app.PhoneApp(submit=lambda text, origin: self.ui_q.put(("phone_request", (text, origin))))
        if not phone.available() and not self.smoke and self.phone_app.start():
            phone.keep_link(phone_app.PORT, on_alert=lambda t: self.ui_q.put(("info", t)))

    def _start_tray(self):
        try:
            import pystray
        except ImportError:
            log.warning("pystray missing: no tray icon")
            return
        post = lambda kind: (lambda: self.ui_q.put((kind, None)))  # noqa: E731
        menu = pystray.Menu(
            pystray.MenuItem("Show JARVIS", post("show"), default=True),
            pystray.MenuItem(f"Talk now ({HOTKEY_TEXT})", post("hotkey")),
            pystray.MenuItem(f"Holo desk ({DESK_HOTKEY_TEXT})", post("desk")),
            pystray.MenuItem("Stop", post("stop")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Wake word", post("toggle_wake_word"), checked=lambda item: self.cfg["wake_word"]),
            pystray.MenuItem("Speak replies", post("toggle_speak"), checked=lambda item: self.cfg["speak"]),
            pystray.MenuItem("Floating orb", post("toggle_orb"), checked=lambda item: self.cfg["orb_pinned"]),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit JARVIS", post("quit")),
        )
        self.tray = pystray.Icon("JARVIS", tray_image(), "J.A.R.V.I.S.", menu)
        threading.Thread(target=self.tray.run, name="tray", daemon=True).start()

    def _ipc_loop(self, server: socket.socket):
        while True:
            try:
                conn, _ = server.accept()
                with conn:
                    conn.settimeout(3)
                    data = conn.recv(65536).decode("utf-8", errors="replace").strip()
            except OSError:
                continue
            if data == "show":
                self.ui_q.put(("show", None))
            elif data == "desk":
                self.ui_q.put(("desk", None))
            elif data.startswith("ask:"):
                self.ui_q.put(("ask", data[4:]))
            elif data == "mic:pause":  # voice_check.py borrows the microphone
                self.ears.set_wake(False)
            elif data == "mic:resume":
                self.ears.set_wake(self.cfg["wake_word"])
            elif data == "voiceid:reload":  # voice_enroll.py made a new voiceprint
                self.voice_id.reload()
            elif data == "quit":  # jarvis.py --quit: a clean shutdown (hands Telegram to JARVIS Cloud), for restarts
                self.ui_q.put(("quit", None))

    def greet(self, first: bool):
        hour = time.localtime().tm_hour
        part = "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
        name = f", {settings.ADDRESS}" if settings.ADDRESS else ""
        for f in [] if name else self.memory.facts:
            m = re.search(r"(?:call(?:ed)?|address(?:ed)?(?: as)?|name is)\s+['\"]?([A-Z][\w.]*(?:\s[A-Z][\w.]*)?)", f["text"])
            if m:
                name = ", " + m.group(1)
                break
        if not self.smoke:
            voice.sound("startup")
        if not first and not self.smoke and self.proactive.due():  # first start of the morning: the briefing
            self.proactive.mark_done()
            threading.Thread(target=lambda: self.ui_q.put(("briefing", briefing.compose())), name="briefing",
                             daemon=True).start()
            return
        line = f"Good {part}{name}. All systems online."
        if first:
            line += " Say 'Hey Jarvis' whenever you need me, or press Control Alt J."
        self.say(line)

    def _update_hint(self):
        self._hint_engine = self.ears.engine
        engine = {"openwakeword": "offline wake word", "speech": "online wake word", "loading": "loading…"}.get(
            self.ears.engine, "no microphone")
        self.hint.config(text=f"Say \"Hey Jarvis\" ({engine}) · {HOTKEY_TEXT} to talk · Esc to stop · "
                              f"permissions: {safety.MODE}")

    # ------------------------------------------------------------------ input
    def submit_text(self, _event=None):
        text = self.entry.get("1.0", "end-1c").strip()
        if text and text != self.input_placeholder:
            self.entry.delete("1.0", "end")
            self.entry.configure(fg=UI_TEXT)
            self.handle(text, "typed")
        return "break"

    def insert_line_break(self, _event=None):
        self.entry.insert("insert", "\n")
        return "break"

    def handle(self, text: str, origin: str):
        """origin: typed | voice | guest (a voice that isn't the owner's) | routine | telegram"""
        if origin != "routine":
            self.write({"guest": "GUEST", "telegram": "📱 YOU"}.get(origin, "YOU"), text, "you")
            self.set_caption(f"“{text}”")
            if origin != "telegram":  # from the phone: don't cut off what JARVIS is saying in the room
                self.speaker.stop()
        if STOP_WORDS.match(text):
            self.stop_all()
            return
        if origin in ("voice", "typed", "follow_up") and PLAY_CMD.match(text):
            self.playing.asked_to_play()
        desk = DESK_CMD.match(text) if origin != "guest" else None  # (not for voices that aren't the owner's)
        if desk:  # at once, without the AI, and without dropping the task JARVIS is doing
            verb = (desk.group(1) or "").lower()
            reply = self.desk.close() if verb in ("close", "hide", "exit", "shut", "dismiss", "turn off",
                                                  "switch off") else self.desk.open()
            if reply == "Holo desk online." and settings.ADDRESS:
                reply = f"Holo desk online, {settings.ADDRESS}."
            if origin == "telegram":
                self.write("JARVIS", reply, "jarvis")
                threading.Thread(target=self.telegram.send, args=(reply,), daemon=True).start()
            else:
                self.say(reply)
            return
        quick = shortcuts.match(text) if origin in ("voice", "typed") else None
        if quick:  # an everyday command done at once, without the AI (and without dropping what it is doing)
            threading.Thread(target=self._shortcut, args=(quick, text, origin), name="shortcut", daemon=True).start()
            return
        self._queue_for_brain(text, origin)

    def _queue_for_brain(self, text: str, origin: str):
        later = []
        if ((self.busy or not self.jobs.empty()) and origin in ("voice", "follow_up", "typed")
                and not (self.pending_confirm or self.pending_last_chance)):  # (a yes/no question is answered first)
            # the owner's own words come first: drop what JARVIS was in the middle of and do this instead
            later = self._drop_current_work()
            self.write("", "  ■ dropped what I was doing; on this now.", "tool")
        elif self.busy or not self.jobs.empty():
            self.write("", "  … queued; I'll do that right after the current task (Esc or 'stop' cancels).", "tool")
        voice.prewarm()
        self.jobs.put((text, origin))
        for job in later:  # scheduled routines and requests from the phone still happen, after this one
            self.jobs.put(job)

    def _shortcut(self, quick, text: str, origin: str):
        """Run an instant shortcut (off the UI thread: opening an app can take a moment)."""
        started = time.time()
        result = shortcuts.run(quick)
        if result is None:  # it couldn't be done here: the AI takes the request, as before
            log.info("shortcut %s couldn't be done here; asking the AI", quick.kind)
            self.ui_q.put(("shortcut_fallback", (text, origin)))
            return
        log.info("shortcut %s in %.2f s: %s", quick.kind, time.time() - started, result.reply)
        self.brain.note_exchange(text, result.reply)
        self.ui_q.put(("shortcut", (result, origin)))

    def _drop_current_work(self) -> list:
        """Stop the task in progress (its answer is thrown away) and anything queued from the room. Returns the
        queued routines and phone requests, to run after the owner's new request."""
        keep = []
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                break
            if job[1] in ("routine", "telegram") or job[1].startswith("phone_app"):
                keep.append(job)
        self.work_gen += 1
        if self.busy and self.brain:
            self.brain.cancel()
        log.info("dropped the current task for a new request")
        return keep

    def talk(self):
        """Mic button / hotkey: interrupt speech and listen for one command."""
        if self.ears.engine == "none":
            self.write("", "Microphone support isn't installed — run setup.bat again.", "err")
            return
        self.speaker.stop()
        voice.chime()
        self.ears.listen_now(7.0, "command")

    def stop_all(self):
        self.speaker.stop()
        self.ears.cancel()
        if self.interpreter.active:
            self.write("", f"  {self.interpreter.stop()}", "tool")
            self.interp_wait = self.translating = False
        self.follow_up_pending = False
        if self.pending_last_chance:
            self.pending_last_chance(False)  # don't send / don't call
        while not self.jobs.empty():
            try:
                self.jobs.get_nowait()
            except queue.Empty:
                break
        phone.cancel()  # a phone task's own agent
        if self.busy and self.brain:
            self.brain.cancel()
            self.write("", "  ■ stopping…", "tool")

    def new_chat(self):
        if self.busy:
            return
        self.brain.reset()
        self.desk.clear()
        self.log.delete("1.0", "end")
        self.say("Fresh start. What do you need?")

    def show_routines(self):
        self.write("", self.routines.list_text(), "tool")
        self.write("", "", "tool")

    def toggle_orb(self):
        """Pin the floating orb on the desktop (over other windows), or let it come and go with JARVIS."""
        self.set_option("orb_pinned", not self.cfg["orb_pinned"])

    def open_desk(self):
        """The holo desk: a full-screen command centre in its own window (see holodesk.py)."""
        result = self.desk.open()
        if result.startswith("I couldn't"):
            self.write("", f"  {result}", "err")

    def set_option(self, key: str, value: bool | None = None):
        if value is None:
            value = self.vars[key].get()
        self.cfg[key] = value
        if key in self.vars:
            self.vars[key].set(value)
        if not self.smoke:
            settings.save(self.cfg)
        if key == "wake_word":
            self.ears.set_wake(value)
            self.write("", "  Wake word on: say \"Hey Jarvis …\" anytime." if value else "  Wake word off.", "tool")
        elif key == "speak":
            self.speaker.enabled = value
            if not value:
                self.speaker.stop()
        elif key == "start_with_windows" and not self.smoke:
            try:
                set_autostart(value)
            except OSError as e:
                self.write("", f"Couldn't change startup setting: {e}", "err")
        elif key == "orb_pinned":
            self._update_overlay(self.shown_state)
            self.write("", "  Floating orb pinned on the desktop: drag it where you like." if value
                       else "  Floating orb unpinned.", "tool")
        if self.tray is not None:
            self.tray.update_menu()

    # ------------------------------------------------------------------ worker
    def _worker(self):
        while True:
            text, origin = self.jobs.get()
            gen = self.work_gen
            self.busy = True
            self.current_origin = origin
            try:
                reply = self.brain.ask(text, origin=origin if origin in ("routine", "guest", "telegram", "follow_up")
                                       else "phone_app" if origin.startswith("phone_app") else "user",
                                       owner_voice=origin == "follow_up" and text == self.owner_follow_up)
            except Exception as e:  # never let the worker die
                log.exception("brain failed")
                reply = f"Something went wrong: {type(e).__name__}: {e}"
            self.busy = False
            self.current_origin = ""
            if gen != self.work_gen:  # the owner asked for something else meanwhile: this answer is dropped
                continue
            self.ui_q.put(("reply", (reply, origin)))

    # ------------------------------------------------------------------ confirmations (from the worker)
    def confirm_from_worker(self, msg: str) -> bool:
        if self.current_origin == "telegram" and self.telegram.ready:  # asked from the phone: answer there
            answer = self.telegram.ask(msg + "\n\nReply yes or no.", 120)
            return bool(answer and is_yes(answer))
        if self.current_origin.startswith("phone_app:"):  # asked in the phone app: Yes/No buttons there
            return bool(self.phone_app.ask(self.current_origin.split(":", 1)[1], msg, "yesno", 120))
        done, answer = threading.Event(), [False]

        def finish(value: bool):
            if done.is_set():
                return
            answer[0] = value
            done.set()
            self.ui_q.put(("confirm_done", None))

        self.ui_q.put(("confirm", (msg, finish)))
        if not done.wait(120):
            finish(False)
        return answer[0]

    def last_chance_from_worker(self, summary: str) -> bool:
        """Before a message is sent or a call placed: read it back, then go ahead unless the user says stop."""
        if self.current_origin == "telegram" and self.telegram.ready:  # asked from the phone: check there
            answer = self.telegram.ask(summary + "\nReply stop within 15 seconds to cancel (or 'send it' now).", 15)
            return answer is None or bool(GO_AHEAD.match(answer))
        if self.current_origin.startswith("phone_app:"):  # asked in the phone app: a Stop button there
            return self.phone_app.ask(self.current_origin.split(":", 1)[1], summary, "last_chance", 15) is not False
        done, answer = threading.Event(), [False]

        def finish(value: bool):
            if done.is_set():
                return
            answer[0] = value
            done.set()
            self.ui_q.put(("last_chance_done", value))

        self.ui_q.put(("last_chance", (summary, finish)))
        if not done.wait(60):
            finish(False)
        return answer[0]

    def _answer_last_chance(self, text: str | None, tag: str, speaker: str | None = None):
        finish = self.pending_last_chance
        if not text:
            if tag.startswith("lastchance:"):
                finish(True)  # nobody objected
            else:
                self.last_chance_listen = True  # a noise interrupted the read-back: listen once more
            return
        if GO_AHEAD.match(text):
            self.write("YOU", text, "you")
            finish(True)
        else:  # "stop", "no", "wait"... or a change ("make it 9 instead"): don't do it, and handle what was said
            finish(False)
            if STOP_WORDS.match(text) or is_no(text):
                self.write("YOU", text, "you")
            else:
                self.handle(text, "guest" if speaker == "guest" else "voice")

    def _open_confirm(self, msg: str, finish):
        self.show_window()
        dlg = tk.Toplevel(self.root, bg=PANEL)
        dlg.title("JARVIS needs a yes")
        dlg.attributes("-topmost", True)
        dlg.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        tk.Label(dlg, text=msg, bg=PANEL, fg=TEXT, font=("Segoe UI", 10), justify="left", wraplength=520,
                 padx=16, pady=14).pack()
        row = tk.Frame(dlg, bg=PANEL)
        row.pack(pady=(0, 14))
        tk.Button(row, text="Yes, do it", command=lambda: finish(True), bg=DIM, fg=TEXT, relief="flat",
                  font=("Segoe UI", 10, "bold"), padx=14).pack(side="left", padx=6)
        tk.Button(row, text="No", command=lambda: finish(False), bg=BG, fg=TEXT, relief="flat",
                  font=("Segoe UI", 10), padx=14).pack(side="left", padx=6)
        self.confirm_dialog = dlg
        self.pending_confirm = finish
        self.confirm_id += 1
        why = re.search(r"because (.+?)\. Go ahead", msg, re.S)
        self.speaker.stop()
        self.say(f"I need a yes before I do this, because {why.group(1) if why else 'it can’t be undone'}. "
                 "Shall I go ahead?")
        self.confirm_listen_pending = True

    def _close_confirm(self):
        if self.confirm_dialog is not None:
            try:
                self.confirm_dialog.destroy()
            except tk.TclError:
                pass
        self.confirm_dialog = None
        self.pending_confirm = None
        if (self.ears.recording_tag or "").startswith("confirm:"):
            self.ears.cancel()  # stop recording an answer nobody needs any more
        self.confirm_listen_pending = False

    # ------------------------------------------------------------------ event pump (UI thread)
    def pump(self):
        try:
            while True:
                kind, val = self.ui_q.get_nowait()
                self._on_event(kind, val)
        except queue.Empty:
            pass
        except Exception:
            log.exception("UI event failed")

        if not self.speaker.busy:
            if self.pending_last_chance:
                if self.last_chance_listen and not self.ears.listening:
                    self.last_chance_listen = False
                    if self.ears.engine == "none":  # no microphone: Esc / the stop button can still cancel
                        self.last_chance_deadline = time.time() + 3
                    else:
                        self.ears.listen_now(3.5, f"lastchance:{self.last_chance_id}")
                elif self.last_chance_deadline and time.time() > self.last_chance_deadline:
                    self.last_chance_deadline = 0.0
                    self.pending_last_chance(True)
            elif self.confirm_listen_pending and self.pending_confirm:
                self.confirm_listen_pending = False
                self.ears.listen_now(8.0, f"confirm:{self.confirm_id}")
            elif ((self.playing_held or self.playing_info) and not self.playing.active and not self.busy
                  and not self.ears.listening and not self.pending_confirm and not self.on_call):
                self._catch_up_after_playing()  # the video, music or game stopped: what came meanwhile, once
            elif (self.queued_messages and not self.busy and not self.ears.listening and not self.pending_confirm
                  and not self.playing.active):
                msgs, self.queued_messages = self.queued_messages, []
                self.announce_messages(msgs)
            elif (self.queued_info and not self.busy and not self.ears.listening and not self.pending_confirm
                  and not self.on_call and not self.playing.active):
                infos, self.queued_info = self.queued_info, []
                if self.cfg["speak"] and not in_quiet_hours():
                    self.speaker.say(" ".join(infos[-3:]))
            elif (self.interpreter.active and not self.busy and self.jobs.empty() and not self.ears.listening
                  and not self.interp_wait and not self.translating and not self.pending_confirm):
                self.follow_up_pending = False
                if self.interpreter.idle():
                    self.interpreter.stop()
                    self.say("I've stopped interpreting: nobody has spoken for a while.")
                else:
                    self.interp_wait = True
                    self.ears.listen_now(30.0, "interpret")
            elif self.follow_up_pending and not self.busy and self.jobs.empty():
                self.follow_up_pending = False  # conversation mode: listen for the next command, no wake word
                voice.chime()
                self.ears.listen_now(8.0, "follow_up")
                voice.prewarm()

        if self.ears.listening:
            shown = "listening"
        elif self.busy:
            shown = self.state if self.state in ("thinking", "working", "retrying") else "thinking"
        elif self.speaker.busy:
            shown = "speaking"
        else:
            shown = "idle"
        self.shown_state = shown
        if getattr(self, "_hint_engine", None) != self.ears.engine:
            self._update_hint()
        label = {"idle": "ONLINE", "thinking": "THINKING…", "working": "EXECUTING…", "listening": "LISTENING…",
                 "speaking": "SPEAKING", "retrying": "SWITCHING BRAINS…"}
        text, modes = label.get(shown, shown.upper()), self._modes()
        self.status_lbl.config(text=f"{text}   ·   {modes}" if modes else text,
                               fg=UI_ACCENT if shown != "idle" or modes else UI_MUTED)
        self._update_overlay(shown)
        self.renderer.both = self.cfg["orb_pinned"]
        level = self.ears.level
        if self.root.winfo_viewable():
            self.renderer.target = ("main", shown, level)
        elif self.overlay_visible:
            self.renderer.target = ("overlay", shown, level)
        else:
            self.renderer.target = None  # nothing on screen: don't spend CPU drawing
        self.root.after(60, self.pump)

    def _apply_persona(self, mode: str):
        """Ultron (offline) or JARVIS: the orb's colours, the title and how replies are labelled."""
        import hud
        ultron = mode == persona.ULTRON
        hud.THEME = mode
        colour = ULTRON_RED if ultron else UI_ACCENT
        self.title_lbl.configure(text="U . L . T . R . O . N" if ultron else "J . A . R . V . I . S", fg=colour)
        self.root.title(persona.NAMES[mode])
        self.log.tag_config("jarvis", foreground=colour)
        self.caption.configure(fg=colour)

    def _on_event(self, kind, val):
        if kind == "persona":  # the internet dropped (Ultron) or came back (JARVIS)
            self._apply_persona(val)
        elif kind == "phone_request":  # from the JARVIS app on the phone: the answer goes back there
            text, origin = val
            self.write("📱 YOU", text, "you")
            self._queue_for_brain(text, origin)
        elif kind == "reply" and val[1].startswith("phone_app:"):
            reply, origin = val
            self.state = "idle"
            reply = "" if SILENT.match(reply or "") else reply
            if reply:
                self.write("JARVIS", reply, "jarvis")
            self.phone_app.deliver(origin.split(":", 1)[1], reply)
        elif kind == "reply":
            reply, origin = val
            self.state = "idle"
            self.desk.refresh()  # a routine, deadline or expense may have changed (only works while it's open)
            if SILENT.match(reply or ""):  # the brain judged the words weren't meant for JARVIS (room chatter)
                log.info("%s: the words weren't meant for JARVIS; stayed quiet", origin)
                self.write("", "  (that didn't sound meant for me, so I stayed quiet)", "tool")
                return
            if origin != "telegram":  # HUD sound: done after an action, a low tone when it didn't work
                if getattr(self.brain, "last_failed", False):
                    voice.sound("error")
                elif getattr(self.brain, "_used", None):
                    voice.sound("done")
            if origin == "telegram":  # answer on the phone, not out loud in an empty room
                self.write("JARVIS", reply, "jarvis")
                threading.Thread(target=self.telegram.send, args=(reply,), daemon=True).start()
                return
            if origin == "routine" and self.playing.active:  # a scheduled job's result: in the catch-up afterwards
                self.write("JARVIS", reply, "jarvis")
                self._phone_alert(f"⏰ {reply}")
                self.playing_info.append(messaging._short(reply, 240))
                return
            self.say(reply)
            if origin == "routine":
                self.telegram.alert(f"⏰ {reply}")
            if origin in ("voice", "follow_up") and self.cfg["follow_up"] and not self.playing.active:
                self.follow_up_pending = True  # keep the conversation going (not over a video: it'd hear the video)
            if origin == "routine" or (not self.root.winfo_viewable() and not self.cfg["speak"]):
                self.notify(reply)
        elif kind == "interim":
            self.say(val)
        elif kind == "shortcut":
            result, origin = val
            if result.speak:
                self.say(result.reply)
                if origin == "voice" and self.cfg["follow_up"] and not self.playing.active:
                    self.follow_up_pending = True  # keep the conversation going, as after a reply
            else:  # media keys and mute: a sound, not words over the music
                self.write("JARVIS", result.reply, "jarvis")
                voice.sound("done")
        elif kind == "shortcut_fallback":
            self._queue_for_brain(*val)
        elif kind == "tool":
            self.write("", f"  ⚙ {val}", "tool")
        elif kind == "state":
            self.state = val
        elif kind == "wake":
            self.speaker.stop()
            voice.chime()
            voice.prewarm()  # open the voice connection now, so the answer can be spoken without delay
        elif kind == "barge":  # the user talked over JARVIS: go quiet and listen (it is already recording)
            self.speaker.stop()
            voice.prewarm()
            self.follow_up_pending = False
        elif kind == "heard":
            text, tag, speaker = (*val, None)[:3]
            if tag == "interpret":
                self._interpret(text)
                return
            if speaker == "echo":  # talking over JARVIS turned out to be its own voice: carry on speaking
                self.write("", "  (that was my own voice coming back; carrying on)", "tool")
                if not self.speaker.resume_cut() and tag == "follow_up":
                    self.follow_up_pending = True
                return
            log.info("heard (%s%s): %s", tag, f", {speaker}" if speaker else "", text)
            guest = speaker == "guest"
            if (text and self.playing.active and not (self.pending_confirm or self.pending_last_chance)
                    and (guest or (speaker == "unsure" and tag != "command")) and not STOP_WORDS.match(text)):
                # a video or game is playing: voices that aren't clearly the owner's are the video's, not a request
                log.info("ignored a voice that isn't the owner's while %s plays", self.playing.reason())
                self.write("", "  (something's playing and that didn't sound like my owner, so I left it; say "
                           "\"Jarvis\" to ask me)", "tool")
                if tag == "barge":
                    self.speaker.resume_cut(max_age=45)
                return
            if tag == "barge":  # someone talked over JARVIS while it was speaking
                why = "" if (self.pending_confirm or self.pending_last_chance) else talk_over_ignored(text, guest)
                if why:
                    log.info("talk-over ignored (%s); carrying on", why)
                    self.write("", "  (that didn't sound meant for me, so I carried on; say \"Jarvis\" or \"stop\" "
                               "to cut in)", "tool")
                    self.speaker.resume_cut(max_age=45)  # (the talk-over may have gone on for a while)
                    return
                tag = "command"
            if guest and text and (self.pending_confirm or self.pending_last_chance) \
                    and (is_yes(text) or GO_AHEAD.match(text)):
                self.write("", "  (that wasn't my owner's voice, so it doesn't count as a yes)", "tool")
                return
            if tag.startswith("lastchance:") and tag != f"lastchance:{self.last_chance_id}":
                return  # a late answer about a message that was already sent or cancelled
            if self.pending_last_chance and not tag.startswith("confirm:"):
                self._answer_last_chance(text, tag, speaker)
                return
            if tag.startswith("lastchance:"):
                return
            if tag.startswith("confirm:") and tag != f"confirm:{self.confirm_id}":
                return  # a late answer meant for an earlier question
            if self.pending_confirm:
                if text and is_no(text):
                    self.write("YOU", text, "you")
                    self.pending_confirm(False)
                elif text and is_yes(text):
                    self.write("YOU", text, "you")
                    self.pending_confirm(True)
                elif text or tag.startswith("confirm:"):
                    self.write("", "  (I need a clear \"yes\" or \"no\" — or use the buttons)", "tool")
                return
            if tag.startswith("confirm:"):
                return
            if not text:
                if tag == "command":
                    self.write("", "  (didn't catch that)", "tool")
                elif tag == "follow_up":
                    self.write("", "  (listening ended: say \"Hey Jarvis\" when you need me)", "tool")
                return
            if tag == "follow_up" and DISMISS.match(text):
                self.write("YOU", text, "you")
                self.say(f"Very good{', ' + settings.ADDRESS if settings.ADDRESS else ''}.")
                return
            if tag == "follow_up" and FILLER.match(text):
                log.info("conversation mode: ignored filler")
                self.write("", "  (sounded like room talk; say \"Hey Jarvis\" when you need me)", "tool")
                return
            if tag == "follow_up" and guest:
                log.info("conversation mode: ignored a voice that isn't the owner's")
                self.write("", "  (that didn't sound like my owner, so I left it; say \"Hey Jarvis\" to ask me)",
                           "tool")
                return
            if guest and voiceid.MODE == "strict" and not STOP_WORDS.match(text):
                self.write("GUEST", text, "you")
                self.say("Sorry, I only take orders from my owner.")
                return
            self.owner_follow_up = text if tag == "follow_up" and speaker == "owner" else None
            self.handle(text, "guest" if guest else "follow_up" if tag == "follow_up" else "voice")
        elif kind == "hotkey":
            self.talk()
        elif kind == "routine":
            routine, late = val
            note = f" (this was due {late} minutes ago)" if late >= 2 else ""
            if routine["kind"] == "reminder":
                self._log_event("reminder", routine["text"])
                self.say(f"Reminder{', ' + settings.ADDRESS if settings.ADDRESS else ''}: {routine['text']}{note}")
                self.telegram.alert(f"⏰ Reminder: {routine['text']}")
                self.notify(routine["text"], "⏰ JARVIS reminder")
            else:
                self.write("", f"  ⏰ routine #{routine['id']}: {routine['text']}{note}", "tool")
                self.jobs.put((routine["text"], "routine"))
        elif kind == "alert":
            message, critical = val
            self._log_event("alert", message)
            self.write("", f"  ⚠ {message}", "alert")
            if critical:
                self.telegram.alert(f"⚠ {message}")
            else:
                self._phone_alert(f"⚠ {message}")
            self.notify(message, "JARVIS alert")
            if not critical and self.playing.active:
                self.playing_info.append(message)  # said after the video or game
            elif critical or not in_quiet_hours():
                self.speaker.say(message)
        elif kind == "info":  # something JARVIS finished in the background (notes written, sign-in done...)
            self._log_event("alert", val)
            self.write("", f"  ✓ {val}", "alert")
            self._phone_alert(f"✓ {val}")
            self.notify(val, "JARVIS")
            if self.cfg["speak"] and not in_quiet_hours():
                if self.playing.active:
                    self.playing_info.append(val)  # said after the video or game
                elif (self.busy or self.ears.listening or self.on_call or self.pending_confirm
                        or self.pending_last_chance):
                    self.queued_info.append(val)  # less important than what's going on: say it once JARVIS is free
                else:
                    self.speaker.say(val)
        elif kind == "gesture":
            self.on_gesture(val)
        elif kind == "briefing":  # morning briefing / break nudge (JARVIS speaking first)
            self.write("JARVIS", val, "jarvis")
            if (self.cfg["speak"] and not in_quiet_hours() and not self.ears.listening
                    and not self.playing.active):
                self.speaker.say(val)
            else:
                self.notify(val, "JARVIS")
        elif kind == "care":  # eye break / posture reminder
            self.write("", f"  🌿 {val}", "alert")
            if self.playing.active:  # (not over a film or a game; it's in the window)
                return
            if self.cfg["speak"] and not self.ears.listening:
                self.speaker.say(val)
            else:
                self.notify(val, "JARVIS")
        elif kind == "interpreted":
            self.translating = False
            if val and self.interpreter.active:
                src, dst, said, translation = val
                self.write("", f"  🗣 ({src.title()}) {said}", "you")
                self.write("", f"  ⇄ ({dst.title()}) {translation}", "jarvis")
                self.speaker.say(translation, voice=self.interpreter.voice_for(dst))
        elif kind == "last_chance":
            summary, finish = val
            self.pending_last_chance = finish
            self.last_chance_id += 1
            self.last_chance_listen = True
            self.last_chance_deadline = 0.0
            self.speaker.stop()
            self.say(summary + ("" if summary.endswith((".", "!", "?")) else ".") + " Say stop to cancel.")
        elif kind == "last_chance_done":
            self.pending_last_chance = None
            self.last_chance_listen = False
            self.last_chance_deadline = 0.0
            if (self.ears.recording_tag or "").startswith("lastchance:"):
                self.ears.cancel()
            if val is False:
                self.speaker.stop()
        elif kind == "messages":
            for m in val:
                self._log_event("call" if m["call"] else "message", f"{m['sender']} in {m['app']}")
                log.info("new %s message (%s)", m["app"], "call" if m["call"] else "group" if m["group"]
                         else f"direct, {m.get('kind', '?')}")
                if m["call"]:
                    self.telegram.alert(f"📞 {m['sender']} is calling you on {m['app']}")
                elif not m["group"] or messaging.ANNOUNCE == "all":  # who wrote, not what: that stays here
                    self._phone_alert(f"💬 {m['sender']} in {m['app']}")
            if self.on_call or (answering.AGENT is not None and answering.AGENT.call is not None):
                val = [m for m in val if not m["call"]]  # JARVIS is answering that call: no announcement
                if not val:
                    return
            answer_state = answering.state()
            if answer_state["messages"]:  # JARVIS replies to these itself: not read out in the room
                val = [m for m in val if m["call"] or not answering.eligible(m, answer_state)]
                if not val:
                    return
            if self.focus.active:  # hold messages until the session ends; calls still come through
                self.focus_held.extend(m for m in val if not m["call"])
                val = [m for m in val if m["call"]]
                if not val:
                    return
            if self.playing.active:  # watching or playing something: one catch-up afterwards; calls come through
                self.playing_held.extend(m for m in val if not m["call"])
                val = [m for m in val if m["call"]]
                if not val:
                    return
            if self.busy or self.ears.listening or self.pending_confirm or self.pending_last_chance:
                self.queued_messages.extend(val)  # say it when JARVIS is free
            else:
                self.announce_messages(val)
        elif kind == "answered":  # answering mode replied to someone or handled a call
            self.write("", f"  🤖 {val}", "alert")
            self.telegram.alert(val, force=True)
            self.notify(val[:250], "JARVIS answered for you")
        elif kind == "on_call":  # JARVIS is talking on a call: keep its own ears and room voice out of it
            self.on_call = bool(val)
            if val:
                self.speaker.stop()
                self.speaker.enabled = False
                self.ears.set_wake(False)
                self.write("", "  📞 On a call for you. Say nothing near the laptop; I'll report when it ends.", "alert")
            else:
                self.speaker.enabled = self.cfg["speak"]
                self.ears.set_wake(self.cfg["wake_word"])
        elif kind == "confirm":
            self._open_confirm(*val)
        elif kind == "confirm_done":
            self._close_confirm()
        elif kind == "error":
            self.write("", val, "err")
        elif kind == "note":
            self.write("", f"  {val}", "alert")
            self.notify(val)
        elif kind == "telegram":
            self.handle(val, "telegram")
        elif kind == "welcome":
            self.welcome_back(val)
        elif kind == "focus_say":
            self.write("", f"  🎯 {val}", "alert")
            self.speaker.say(val)
        elif kind == "focus_end":
            held, self.focus_held = self.focus_held, []
            line = messaging.announcement(held, catch_up=True) if held else None
            if line:
                line = line.replace("While you were busy", "While you were focusing", 1)
                self.write("", f"  ✉ {line}", "alert")
                self.speaker.say(line)
        elif kind == "playing":
            pass  # (the status line shows it; the pump says what was held once it stops)
        elif kind == "show":
            self.show_window()
        elif kind == "ask":
            self.handle(val, "typed")
        elif kind == "stop":
            self.stop_all()
        elif kind == "toggle_wake_word":
            self.set_option("wake_word", not self.cfg["wake_word"])
        elif kind == "toggle_speak":
            self.set_option("speak", not self.cfg["speak"])
        elif kind == "toggle_orb":
            self.toggle_orb()
        elif kind == "desk":
            self.open_desk()
        elif kind == "desk_toggle":
            if self.desk.viewers:
                self.desk.close()
            else:
                self.open_desk()
        elif kind == "call":  # something the holo desk asked to run on the UI thread (e.g. a new chat)
            if callable(val):
                val()
        elif kind == "quit":
            self.quit()

    def _interpret(self, heard: str | None):
        """A sentence heard while the interpreter is on ('<language>|<text>'): translate it and say it."""
        self.interp_wait = False
        if not heard or not self.interpreter.active:
            return
        log.info("interpreter: heard %d chars", len(heard))
        said = heard.partition("|")[2]
        if interpreter.STOP.match(said):
            self.write("YOU", said, "you")
            self.say(self.interpreter.stop().replace("Interpreter off", "Interpreter off,"
                                                     + (f" {settings.ADDRESS}" if settings.ADDRESS else "")))
            return
        self.translating = True

        def work():
            try:
                result = self.interpreter.translate(heard)
            except Exception as e:
                log.warning("interpreter: translation failed: %s", e)
                result = None
                self.ui_q.put(("error", "  (couldn't translate that: no AI model answered)"))
            self.ui_q.put(("interpreted", result))
        threading.Thread(target=work, name="interpreter", daemon=True).start()

    def on_gesture(self, action: str):
        """A hand gesture seen through the webcam (gestures.py). Never answers a confirmation."""
        import pyautogui
        label = {"wake": "☝ listening", "palm": "✋ stop / pause", "volume_up": "👍 volume up",
                 "volume_down": "👎 volume down", "next": "✌ next track", "previous": "🤟 previous track",
                 "swipe_left": "👋 previous", "swipe_right": "👋 next"}.get(action, action)
        if action == "wake":
            if not self.ears.listening:
                self.talk()
        elif action == "palm":
            if self.speaker.busy or self.busy or self.ears.listening:
                self.stop_all()
                label = "✋ stop"
            else:
                tools.media_control("play_pause")
        elif action in ("volume_up", "volume_down"):
            pyautogui.press(action.replace("_", ""), presses=2)
        elif action in ("next", "previous"):
            tools.media_control(action)
        elif action in ("swipe_left", "swipe_right"):
            pyautogui.press("right" if action == "swipe_right" else "left")
        if action not in ("volume_up", "volume_down") or self._last_gesture_note < time.time() - 3:
            self.write("", f"  {label}", "tool")
            self._last_gesture_note = time.time()

    def _modes(self) -> str:
        """Ongoing things shown beside the status: recording, interpreter, gestures..."""
        parts = []
        rec = self.recorder
        if rec.session:
            s = int(rec.session.seconds)
            parts.append(f"● REC {s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600
                         else f"● REC {s // 60:02d}:{s % 60:02d}")
        elif rec.writing:
            parts.append("WRITING NOTES…")
        if self.gestures.enabled:
            parts.append("✋ GESTURES")
        if self.interpreter.active:
            a, b = self.interpreter.pair
            parts.append(f"⇄ {a.upper()} – {b.upper()}")
        if self.playing.active:
            parts.append("🔇 QUIET WHILE PLAYING")
        return "   ·   ".join(parts)

    def _on_new_messages(self, msgs: list):
        """From the message watcher's thread: answering mode first (so it can pick up a call at once), then the HUD."""
        if answering.AGENT is not None:
            try:
                answering.AGENT.on_messages(msgs)
            except Exception:
                log.exception("answering: couldn't take new messages")
        self.ui_q.put(("messages", msgs))

    def _log_event(self, kind: str, text: str):
        now = time.time()
        self.events_log = [e for e in self.events_log if now - e[0] < 24 * 3600][-200:] + [(now, kind, text)]

    def welcome_back(self, away_seconds: float):
        """The user is back at the laptop: greet them and sum up what they missed (names, not message text)."""
        since = time.time() - away_seconds
        missed = [e for e in self.events_log if e[0] >= since]
        address = f", {settings.ADDRESS}" if settings.ADDRESS else ""
        parts = []
        msgs = [t for _, k, t in missed if k == "message"]
        if msgs:
            who: dict[str, int] = {}
            for t in msgs:
                who[t] = who.get(t, 0) + 1
            names = [f"{n} from {k}" if n > 1 else k for k, n in list(who.items())[:3]]
            parts.append(f"{len(msgs)} message{'s' if len(msgs) > 1 else ''} ({', '.join(names)}"
                         f"{' and others' if len(who) > 3 else ''})")
        calls = [t for _, k, t in missed if k == "call"]
        if calls:
            parts.append(f"{len(calls)} call{'s' if len(calls) > 1 else ''} ({', '.join(dict.fromkeys(calls))})")
        reminders = [t for _, k, t in missed if k == "reminder"]
        if reminders:
            parts.append(f"a reminder: {reminders[-1]}" if len(reminders) == 1 else f"{len(reminders)} reminders")
        alerts = [t for _, k, t in missed if k == "alert"]
        if alerts:
            parts.append(f"{len(alerts)} alert{'s' if len(alerts) > 1 else ''}, the latest: {alerts[-1]}")
        line = f"Welcome back{address}." + (f" While you were away: {'; '.join(parts)}." if parts else "")
        self.write("", f"  👋 {line}", "alert")
        if self.cfg["speak"] and not in_quiet_hours():
            self.speaker.say(line)

    def announce_messages(self, msgs: list, catch_up: bool = False):
        line = messaging.announcement(msgs, catch_up=catch_up)
        if not line:
            return
        self.write("", f"  ✉ {line}", "alert")
        if in_quiet_hours() or not self.cfg["speak"]:
            return
        self.speaker.say(line)
        if self.cfg["follow_up"] and not any(m["call"] for m in msgs) and not self.playing.active:
            self.follow_up_pending = True  # listen for a reply ("tell her I'm on my way"), no wake word needed

    def _phone_alert(self, text: str):
        """A notice copied to Telegram when the owner seems away, but not while a video or game is on: they're here
        (just not touching the mouse), and a popup on the phone would interrupt a game there. Locked screen: sent."""
        if not self.playing.active or telegram_bot.screen_locked():
            self.telegram.alert(text)

    def _catch_up_after_playing(self):
        """The video, music or game stopped: the messages and notices held meanwhile, said once and short."""
        held, self.playing_held = self.playing_held, []
        infos, self.playing_info = self.playing_info, []
        if held:
            self.announce_messages(held, catch_up=True)
        if infos:
            self.queued_info.extend(infos[-2:])  # said by the pump right after (when the speaker is free)

    # ------------------------------------------------------------------ HUD
    def animate(self):
        """Show the newest frame the orb renderer finished (it draws on its own thread)."""
        for which, img in self.renderer.take().items():
            try:
                if which == "main":
                    self._backdrop(img)
                else:
                    self.overlay_photo.paste(img)
            except Exception:
                log.exception("orb paste failed")
        self.root.after(30, self.animate)

    def _backdrop(self, img):
        """Stretch the newest orb frame over the whole page, toned down so the words stay easy to read."""
        from PIL import Image, ImageOps, ImageTk
        w, h = self.stage.winfo_width(), self.stage.winfo_height()
        if w < 20 or h < 20:
            return
        if self._page_size != (w, h):
            self.back_photo = ImageTk.PhotoImage(Image.new("RGB", (w, h), BG))
            self.stage.itemconfigure(self.holo, image=self.back_photo)
            self._page_size = (w, h)
            self._page_black = Image.new("RGB", (w, h), (0, 0, 0))
            self._page_bg = Image.new("RGB", (w, h), BG)
        # The whole orb, in the free space under the title and above the input box, so no ring is cut by
        # the window edge or hidden behind the message box.
        box = self.stage.bbox(self.bottom_item)
        top = 150
        bottom = (box[1] if box else h - 200) - 8
        area = max(240, bottom - top)
        art = ImageOps.contain(img, (area, area), method=Image.LANCZOS)
        page = self._page_bg.copy()
        page.paste(art, ((w - art.width) // 2, top + (area - art.height) // 2))
        self.back_photo.paste(Image.blend(page, self._page_black, 0.38))

    # ------------------------------------------------------------------ shutdown
    def quit(self):
        log.info("quitting")
        self.speaker.stop()
        self.desk.stop()  # closes open desk windows
        if answering.AGENT is not None:
            answering.AGENT.stop()
        if bg_jobs.JOBS is not None:
            bg_jobs.JOBS.stop()
        self.monitor.stop()
        self.message_watcher.stop()
        self.playing.stop()
        self.telegram.stop()
        self.calendar_alerts.stop()
        self.watchers.stop()
        self.presence.stop()
        self.recorder.quit()  # the audio so far is kept and written up next time
        self.gestures.stop()
        self.wellbeing.stop()
        self.deadlines.stop()
        self.proactive.stop()
        self.intruder.stop()
        if not self.smoke:
            cloud.CLOUD.stop()  # tells JARVIS Cloud to take over Telegram now
        file_index.INDEX.stop()
        clipboard_history.HISTORY.stop()
        phone.shutdown()  # mobile-mcp
        if getattr(self, "phone_app", None) is not None:
            self.phone_app.stop()
        self.focus.stop(quiet=True)
        self.routines.stop()
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
        try:
            self.root.destroy()
        finally:
            logging_shutdown()
            os._exit(0)  # audio/tray threads block on native calls; end the process cleanly


def logging_shutdown():
    import logging
    logging.shutdown()


def _dpi_aware():
    """Draw in real pixels. At 125% Windows scaling a Tk window is drawn 1.25x too big and the input box falls
    off the bottom edge of the screen."""
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # system DPI aware (Windows 8.1+)
    except Exception:
        log.info("couldn't set DPI awareness")


def main():
    parser = argparse.ArgumentParser(description="J.A.R.V.I.S. desktop assistant")
    parser.add_argument("--background", action="store_true", help="start hidden in the system tray")
    parser.add_argument("--ask", default="", help="send a command to JARVIS")
    parser.add_argument("--desk", action="store_true", help="open the holo desk (starting JARVIS if needed)")
    parser.add_argument("--restart", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--smoke", type=float, default=0, help=argparse.SUPPRESS)  # self-test: run N seconds, no audio
    parser.add_argument("--quit", action="store_true", help="close the running JARVIS cleanly (e.g. to restart it)")
    parser.add_argument("--pair-phone", action="store_true", help="pair your Android phone (one time; see README)")
    parser.add_argument("--set-phone-pin", action="store_true", help="save your phone's PIN so JARVIS can unlock it")
    parser.add_argument("--phone-app", action="store_true", help="open the JARVIS app on your phone (to install it)")
    args = parser.parse_args()
    if args.quit:
        print("Asked JARVIS to quit." if send_to_running("quit") else "JARVIS isn't running.")
        return
    if args.pair_phone:
        phone.pair()
        return
    if args.set_phone_pin:
        phone.set_pin()
        return
    if args.phone_app:
        print(phone_app.open_on_phone())
        return

    server = claim_single_instance()
    if args.restart:
        deadline = time.monotonic() + 60
        while server is None and time.monotonic() < deadline:
            time.sleep(0.25)
            server = claim_single_instance()
        if server is None:
            log.error("timed out waiting for the previous JARVIS instance to stop")
            return
    if server is None and not args.smoke:
        send_to_running(f"ask:{args.ask}" if args.ask else "desk" if args.desk
                        else ("show" if not args.background else "noop"))
        return

    sys.excepthook = lambda *a: log.critical("unhandled error", exc_info=a)
    threading.excepthook = lambda a: log.critical("unhandled thread error in %s", a.thread,
                                                  exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    log.info("JARVIS starting (background=%s, permissions=%s)", args.background, safety.MODE)
    _dpi_aware()
    root = tk.Tk()
    try:
        root.iconphoto(True, tk.PhotoImage(data=_icon_png()))
    except Exception:
        pass
    app = JarvisApp(root, server, background=args.background or args.desk, smoke=args.smoke, first_command=args.ask)
    if args.desk:  # started for the holo desk: JARVIS waits in the tray and the desk opens
        root.after(600, app.open_desk)
    root.mainloop()


def _icon_png() -> bytes:
    import base64
    import io
    buf = io.BytesIO()
    tray_image().save(buf, format="PNG")
    return base64.b64encode(buf.getvalue())


if __name__ == "__main__":
    main()
