"""Focus mode for study and work: a timer (optionally Pomodoro), distractions minimised, messages held.

Only runs when you ask for it ("focus for 50 minutes", "start a pomodoro", "study mode until 6"). While it runs:
- distracting windows (YouTube, Instagram, Netflix, games... JARVIS_FOCUS_BLOCK, or what you name) are minimised
  with a short reminder ("allow YouTube" keeps it);
- message announcements wait until the session ends, then you get one summary (calls still come through);
- Pomodoro mode tells you when to take a break and when it's over.
"""
from __future__ import annotations

import ctypes
import threading
import time
from typing import Callable

from settings import env, log

DEFAULT_BLOCK = [w.strip().lower() for w in env(
    "JARVIS_FOCUS_BLOCK", "youtube, instagram, netflix, facebook, reddit, twitter, / x, prime video, hotstar, "
    "snapchat, discord, steam, epic games, valorant, minecraft, roblox").split(",") if w.strip()]


def _mins(n: float) -> str:
    n = max(1, round(n))
    return f"{n} minute{'s' if n != 1 else ''}"


def _foreground() -> tuple[int, str, str]:
    """(window handle, title, process name) of the window in front."""
    import psutil
    import win32gui
    import win32process
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return 0, "", ""
    title = win32gui.GetWindowText(hwnd)
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        name = psutil.Process(pid).name().lower()
    except Exception:
        name = ""
    return hwnd, title, name


class FocusMode:
    def __init__(self, say: Callable[[str], None], on_end: Callable[[], None] = lambda: None):
        """say(text): speak a line. on_end(): the session finished (to deliver held messages)."""
        self.say = say
        self.on_end = on_end
        self.active = False
        self.ends_at = 0.0
        self.started = 0.0
        self.pomodoro = False
        self.on_break = False
        self.block: list[str] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_nudge = 0.0

    def start(self, minutes: float = 25, pomodoro: bool = False, block: list[str] | None = None,
              allow: list[str] | None = None, work: float = 25, rest: float = 5) -> str:
        self.stop(quiet=True)
        minutes = max(1.0, min(float(minutes), 12 * 60))
        allow_words = [a.strip().lower() for a in (allow or []) if a.strip()]
        words = DEFAULT_BLOCK + [b.strip().lower() for b in (block or []) if b.strip()]
        self.block = [w for w in dict.fromkeys(words) if not any(a in w or w in a for a in allow_words)]
        self.pomodoro, self.on_break = pomodoro, False
        self.started = time.time()
        self.ends_at = self.started + minutes * 60
        self.active = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, args=(work * 60, rest * 60), name="focus", daemon=True)
        self._thread.start()
        log.info("focus mode for %.0f min (pomodoro=%s)", minutes, pomodoro)
        plan = f"{int(work)}-minute work blocks with {int(rest)}-minute breaks" if pomodoro else "no interruptions"
        return (f"Focus mode on for {_mins(minutes)} ({plan}) until "
                f"{time.strftime('%I:%M %p', time.localtime(self.ends_at)).lstrip('0')}. Message announcements are "
                f"held, and I'll minimise distractions: {', '.join(self.block[:8])}"
                + ("..." if len(self.block) > 8 else "") + ".")

    def stop(self, quiet: bool = False) -> str:
        if not self.active:
            return "Focus mode isn't on."
        self._stop.set()
        self.active = False
        spent = (time.time() - self.started) / 60
        log.info("focus mode stopped after %.0f min", spent)
        if not quiet:
            self.on_end()
        return f"Focus mode off after {_mins(spent)}."

    def status(self) -> str:
        if not self.active:
            return "Focus mode is off."
        left = max(0, (self.ends_at - time.time()) / 60)
        phase = " (on a break)" if self.on_break else ""
        return f"Focus mode on{phase}: {_mins(left)} left."

    # ---------- the session ----------
    def _run(self, work: float, rest: float):
        next_switch = self.started + work if self.pomodoro else float("inf")
        while not self._stop.wait(3):
            now = time.time()
            if now >= self.ends_at:
                self.active = False
                minutes = (self.ends_at - self.started) / 60
                self.say(f"Focus session complete: {_mins(minutes)}. Well done.")
                self.on_end()
                return
            if now >= next_switch:
                self.on_break = not self.on_break
                if self.on_break:
                    self.say(f"Time for a {rest / 60:.0f}-minute break. Stretch your legs.")
                    next_switch = now + rest
                else:
                    self.say("Break's over. Back to it.")
                    next_switch = now + work
            if not self.on_break:
                self._guard()

    def _guard(self):
        """Minimise a distracting window that's in front."""
        try:
            hwnd, title, proc = _foreground()
        except Exception:
            return
        text = f"{title.lower()} {proc}"
        hit = next((w for w in self.block if w in text), None)
        if not hwnd or not hit or "j.a.r.v.i.s" in text:
            return
        ctypes.windll.user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        log.info("focus mode minimised a distraction (%s)", hit)
        if time.time() - self._last_nudge > 60:
            self._last_nudge = time.time()
            left = _mins((self.ends_at - time.time()) / 60)
            self.say(f"Focus mode: {hit.strip(' /').title()} can wait another {left}.")
