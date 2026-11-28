"""Wellbeing: screen-time reports, 20-20-20 eye-break reminders and posture checks.

- Screen time: every few seconds JARVIS notes which app is in front while you're using the laptop (or watching
  something). Only app names are kept, plus well-known sites by name (YouTube, Instagram...), never window titles,
  in data/screentime, for 60 days. "How much screen time today?", "...this week?". JARVIS_SCREEN_TIME=off stops it.
- Eye breaks (off until asked): after 20 minutes of continuous use, a reminder to look at something 20 feet away
  for 20 seconds. Skipped during focus sessions, recordings, the interpreter and quiet hours.
- Posture (off until asked; uses the webcam): every 30 seconds while you're at the laptop, a glance at where your
  face is compared with when you sat up straight; slouching or leaning in for a couple of minutes gets a reminder.
  On this laptop only, nothing saved.
"""
from __future__ import annotations

import ctypes
import datetime as _dt
import re
import threading
import time
from ctypes import wintypes
from typing import Callable

from settings import DATA, env, log, read_json, write_json

STATE = DATA / "wellbeing.json"
DIR = DATA / "screentime"
TRACK = env("JARVIS_SCREEN_TIME", "on").lower() not in ("off", "0", "no")
KEEP_DAYS = 60
TICK = 5
IDLE_LIMIT = 120          # seconds without input that stop counting (unless something is playing)
EYE_MINUTES = float(env("JARVIS_EYE_BREAK_MINUTES", "20") or 20)
POSTURE_EVERY = 30
SITES = [("youtube", "YouTube"), ("instagram", "Instagram"), ("facebook", "Facebook"), ("netflix", "Netflix"),
         ("prime video", "Prime Video"), ("hotstar", "Hotstar"), ("reddit", "Reddit"), ("twitter", "X / Twitter"),
         ("/ x", "X / Twitter"), ("whatsapp", "WhatsApp"), ("telegram", "Telegram"), ("chatgpt", "ChatGPT"),
         ("claude", "Claude"), ("gemini", "Gemini"), ("gmail", "Gmail"), ("google docs", "Google Docs"),
         ("linkedin", "LinkedIn"), ("spotify", "Spotify"), ("discord", "Discord"), ("github", "GitHub"),
         ("stack overflow", "Stack Overflow"), ("leetcode", "LeetCode"), ("wikipedia", "Wikipedia"),
         ("coursera", "Coursera"), ("udemy", "Udemy"), ("nptel", "NPTEL"), ("google meet", "Google Meet"),
         ("zoom", "Zoom"), ("teams", "Teams")]
BROWSERS = {"chrome", "msedge", "brave", "firefox", "opera", "vivaldi", "arc"}
NAMES = {"msedge": "Edge", "code": "VS Code", "explorer": "File Explorer", "winword": "Word", "excel": "Excel",
         "powerpnt": "PowerPoint", "onenote": "OneNote", "vlc": "VLC", "windowsterminal": "Terminal",
         "pythonw": "JARVIS", "acrobat": "Acrobat", "acrord32": "Acrobat Reader", "notepad": "Notepad",
         "whatsapp": "WhatsApp", "whatsapp.root": "WhatsApp", "spotify": "Spotify", "telegram": "Telegram",
         "claude": "Claude", "obs64": "OBS", "steam": "Steam", "zoom": "Zoom", "ms-teams": "Teams"}
SKIP = {"lockapp", "searchhost", "shellexperiencehost", "startmenuexperiencehost", "textinputhost", ""}


def _foreground() -> tuple[str, str]:
    """(process name without .exe, window title) of the window in front."""
    import psutil
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", ""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    try:
        name = psutil.Process(pid.value).name().lower().removesuffix(".exe")
    except Exception:
        name = ""
    return name, buf.value


def label(process: str, title: str) -> str:
    """What to count the time under: a known site by name, else the app's name (never the title itself)."""
    low = title.lower()
    if process in BROWSERS or process == "applicationframehost":
        for key, site in SITES:
            if key in low:
                return site
    if process == "applicationframehost":  # a Store app: its name is the last part of the title
        tail = title.rsplit(" - ", 1)[-1].strip()
        return tail[:30] if tail and len(tail) < 30 else "Store app"
    return NAMES.get(process) or process[:1].upper() + process[1:]


def _fmt(seconds: float) -> str:
    m = int(round(seconds / 60))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"


def _day_file(day: _dt.date):
    return DIR / f"{day.isoformat()}.json"


class Wellbeing:
    def __init__(self, say: Callable[[str], None], busy: Callable[[], bool] = lambda: False):
        """say(text): remind the user. busy(): True while reminders should wait (focus session, recording...)."""
        self.say = say
        self.busy = busy
        state = read_json(STATE, {})
        self.eye_breaks = bool(state.get("eye_breaks", False))
        self.posture = bool(state.get("posture", False))
        self.baseline: dict | None = state.get("baseline")
        self._stop = threading.Event()
        self._today = _dt.date.today()
        self._usage: dict = read_json(_day_file(self._today), {"apps": {}, "hours": [0] * 24})
        self._dirty = 0
        self._session_start: float | None = None   # continuous use, for eye breaks
        self._last_eye = 0.0
        self._bad_posture = 0
        self._last_posture_check = 0.0
        self._last_posture_warn = 0.0

    def _save_state(self):
        write_json(STATE, {"eye_breaks": self.eye_breaks, "posture": self.posture, "baseline": self.baseline})

    def start(self):
        threading.Thread(target=self._loop, name="wellbeing", daemon=True).start()

    def stop(self):
        self._stop.set()
        self._flush()

    # ----- the loop -----
    def _loop(self):
        from telegram_bot import idle_seconds, screen_locked
        DIR.mkdir(parents=True, exist_ok=True)
        self._prune()
        while not self._stop.wait(TICK):
            try:
                now = time.time()
                idle = idle_seconds()
                locked = screen_locked()
                watching = False
                if not locked and idle >= IDLE_LIMIT:
                    from presence import audio_playing
                    watching = audio_playing()
                active = not locked and (idle < IDLE_LIMIT or watching)
                if TRACK and active:
                    self._count(TICK)
                self._eye_step(now, active, idle, locked)
                if self.posture and not locked and idle < 60 and now - self._last_posture_check >= POSTURE_EVERY:
                    self._last_posture_check = now
                    self._posture_step(now)
            except Exception:
                log.exception("wellbeing tick failed")

    def _count(self, seconds: float):
        today = _dt.date.today()
        if today != self._today:
            self._flush()
            self._today = today
            self._usage = {"apps": {}, "hours": [0] * 24}
        process, title = _foreground()
        if process in SKIP:
            return
        name = label(process, title)
        apps = self._usage["apps"]
        apps[name] = apps.get(name, 0) + seconds
        self._usage["hours"][_dt.datetime.now().hour] += seconds
        self._dirty += 1
        if self._dirty >= 12:  # about once a minute
            self._flush()

    def _flush(self):
        if self._dirty:
            try:
                DIR.mkdir(parents=True, exist_ok=True)
                write_json(_day_file(self._today), self._usage)
                self._dirty = 0
            except OSError as e:
                log.warning("screen time: couldn't save: %s", e)

    def _prune(self):
        cutoff = (_dt.date.today() - _dt.timedelta(days=KEEP_DAYS)).isoformat()
        for f in DIR.glob("*.json"):
            if f.stem < cutoff:
                f.unlink(missing_ok=True)

    # ----- eye breaks -----
    def _eye_step(self, now: float, active: bool, idle: float, locked: bool):
        if locked or idle >= 60:  # a minute away from the screen counts as a break
            self._session_start = None
            return
        if self._session_start is None:
            self._session_start = now
        if not self.eye_breaks or not active:
            return
        if now - self._session_start >= EYE_MINUTES * 60 and now - self._last_eye >= EYE_MINUTES * 60:
            self._last_eye = now
            self._session_start = now
            from monitor import in_quiet_hours
            if not self.busy() and not in_quiet_hours():
                self.say("Eye break: look at something about twenty feet away for twenty seconds.")

    # ----- posture -----
    def _face(self) -> dict | None:
        import cv2

        import camera
        from presence import MODEL, download_model
        frame = camera.HUB.snapshot(settle=0.6)
        if frame is None or float(frame.mean()) < 12:
            return None
        if not MODEL.exists() and not download_model():
            return None
        h, w = frame.shape[:2]
        det = cv2.FaceDetectorYN.create(str(MODEL), "", (w, h), score_threshold=0.6)
        _, faces = det.detect(frame)
        if faces is None or not len(faces):
            return None
        x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])[:4]
        return {"size": float(fw) / w, "cy": float(y + fh / 2) / h, "cx": float(x + fw / 2) / w}

    def _posture_step(self, now: float):
        if not self.baseline:
            return
        face = self._face()
        if face is None:
            return
        closer = face["size"] / self.baseline["size"]
        lower = face["cy"] - self.baseline["cy"]
        if closer > 1.3 or lower > 0.10:
            self._bad_posture += 1
        else:
            self._bad_posture = 0
        if self._bad_posture >= 4 and now - self._last_posture_warn > 15 * 60:  # ~2 minutes of it
            self._bad_posture = 0
            self._last_posture_warn = now
            if not self.busy():
                self.say("Posture check: you're " + ("leaning in close to the screen" if closer > 1.3 else "slouching")
                         + ". Sit back and straighten up.")

    # ----- the tool -----
    def configure(self, action: str, period: str = "today") -> str:
        if action == "screen_time":
            return self.report(period)
        if action == "eye_breaks_on":
            self.eye_breaks = True
            self._save_state()
            return (f"Eye-break reminders on: after every {EYE_MINUTES:g} minutes of continuous screen use I'll remind "
                    "them to look 20 feet away for 20 seconds.")
        if action == "eye_breaks_off":
            self.eye_breaks = False
            self._save_state()
            return "Eye-break reminders off."
        if action in ("posture_on", "calibrate"):
            face = self._face()
            if face is None:
                return ("Couldn't see their face through the webcam (in use by another app, covered, or too dark). "
                        "Posture checks need the camera.")
            self.baseline = face
            self.posture = True
            self._bad_posture = 0
            self._save_state()
            return ("Posture checks on: I noted how they're sitting now as good posture (they should sit up straight "
                    "when turning this on, or say 'recalibrate my posture'). Every 30 seconds while they're at the "
                    "laptop I glance through the webcam, nothing saved, and tell them if they slouch or lean in.")
        if action == "posture_off":
            self.posture = False
            self._save_state()
            return "Posture checks off; the camera isn't used for them any more."
        if action == "clear":
            for f in DIR.glob("*.json"):
                f.unlink(missing_ok=True)
            self._usage = {"apps": {}, "hours": [0] * 24}
            self._dirty = 0
            return "Deleted the screen-time history."
        parts = [f"Eye breaks {'on' if self.eye_breaks else 'off'}", f"posture checks {'on' if self.posture else 'off'}",
                 f"screen-time tracking {'on' if TRACK else 'off'}"]
        return ", ".join(parts) + "."

    def _days(self, period: str) -> tuple[list[_dt.date], str, list[_dt.date]]:
        today = _dt.date.today()
        p = (period or "today").lower()
        if p == "yesterday":
            d = today - _dt.timedelta(days=1)
            return [d], "yesterday", [d - _dt.timedelta(days=1)]
        if "week" in p or p in ("7 days", "last 7 days"):
            days = [today - _dt.timedelta(days=i) for i in range(7)]
            return days, "in the last 7 days", [today - _dt.timedelta(days=i) for i in range(7, 14)]
        m = re.fullmatch(r"\d{4}-\d{2}-\d{2}", p)
        if m:
            d = _dt.date.fromisoformat(p)
            return [d], d.strftime("on %a %d %b"), [d - _dt.timedelta(days=7)]
        return [today], "today", [today - _dt.timedelta(days=1)]

    def _load(self, days: list[_dt.date]) -> tuple[dict, list[float]]:
        self._flush()
        apps: dict[str, float] = {}
        hours = [0.0] * 24
        for d in days:
            data = self._usage if d == self._today else read_json(_day_file(d), {})
            for k, v in (data.get("apps") or {}).items():
                apps[k] = apps.get(k, 0) + v
            for i, v in enumerate((data.get("hours") or [0] * 24)[:24]):
                hours[i] += v
        return apps, hours

    def report(self, period: str = "today") -> str:
        if not TRACK:
            return "Screen-time tracking is off (JARVIS_SCREEN_TIME=off in .env)."
        days, when, before = self._days(period)
        apps, hours = self._load(days)
        total = sum(apps.values())
        if total < 60:
            return f"No screen time recorded {when} yet (tracking started when this feature was added)."
        prev, _ = self._load(before)
        prev_total = sum(prev.values())
        top = sorted(apps.items(), key=lambda kv: -kv[1])[:6]
        lines = [f"Screen time {when}: {_fmt(total)} in total, {_fmt(total / len(days))} a day on average."
                 if len(days) > 1 else f"Screen time {when}: {_fmt(total)}."]
        if prev_total >= 60:
            diff = total - prev_total
            lines.append(f"That's {_fmt(abs(diff))} {'more' if diff > 0 else 'less'} than the period before.")
        lines.append("Top: " + ", ".join(f"{name} {_fmt(sec)}" for name, sec in top) + ".")
        busiest = max(range(24), key=lambda i: hours[i])
        if hours[busiest] > 0:
            lines.append(f"Busiest hour: {busiest:02d}:00-{(busiest + 1) % 24:02d}:00.")
        return " ".join(lines)
