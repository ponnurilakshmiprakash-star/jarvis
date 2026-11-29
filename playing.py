"""Is the owner watching, listening to or playing something? While they are, JARVIS doesn't interrupt.

Counts as playing:
  * sound coming out of another app on the laptop for a couple of seconds or more (YouTube in a browser, Spotify,
    VLC, a game). JARVIS's own voice and Windows' system sounds don't count, and neither does a short notification
    ding. It keeps counting for HOLD seconds after the sound stops (a quiet scene, a gap between songs, a pause).
  * a full-screen app or game on the laptop, or presentation mode (Windows' own "busy" signal)
  * music or a video playing on the phone, or a game in front on the phone (when JARVIS is linked to it)
  * the owner just asked JARVIS to play something (the quiet starts before the sound does)

While it lasts, JARVIS keeps its own news for later (message announcements, background notices, briefings, break
reminders, routine results): it says them in one short catch-up when the playing stops. Replies to what the owner
asks still come at once, but JARVIS doesn't keep listening afterwards and ignores voices that aren't the owner's
(the video's), so it doesn't answer the TV. Incoming calls, reminders the owner set and critical alerts still speak.
JARVIS_QUIET_WHILE_PLAYING=off turns it off.
"""
from __future__ import annotations

import collections
import ctypes
import os
import re
import threading
import time
from typing import Callable

from settings import env, log

ENABLED = env("JARVIS_QUIET_WHILE_PLAYING", "on").lower() not in ("off", "0", "false", "no")
HOLD = 30.0          # seconds after the last sound that it still counts as playing
SUSTAINED = 2.0      # seconds of sound in the last few that make it "playing" (a notification ding is shorter)
TICK = 0.5           # seconds between sound checks
LOUD = 0.01          # peak level that counts as sound
PHONE_EVERY = 20.0   # seconds between checks of the phone
ASKED_TO_PLAY = 60.0  # seconds of quiet after the owner asks JARVIS to play something
_BUSY_STATES = {2: "a full-screen app", 3: "a full-screen game", 4: "presentation mode"}
# Phone apps that are games (Android doesn't say so to adb): by package or name
_PHONE_GAME = re.compile(r"\bgames?\b|\.game\.|garena|miniclip|supercell|ludo|chess|pubg|krafton|activision|"
                         r"king\.com|rovio|kiloo|playrix|gameloft|playakor|jetstartgames|freefire|bgmi|carrom|"
                         r"mojang|minecraft|roblox|nianticlabs|pokemon", re.I)


def notification_state() -> int:
    """Windows' own idea of whether to interrupt (SHQueryUserNotificationState): 2-4 mean full screen/presenting."""
    state = ctypes.c_int(0)
    try:
        ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
    except Exception:
        return 0
    return state.value


_mgr = None          # the speakers' audio session manager: finding it is the slow part (~20 ms), so it's kept
_mgr_at = 0.0
_names: dict[int, str] = {}
MGR_REFRESH = 30.0   # seconds before it's found again (headphones plugged in, Bluetooth: another default device)


def loud_apps(skip_pids: set[int]) -> list[str]:
    """Names of the apps making sound right now (not JARVIS, not Windows' system sounds). About 1 ms a look.
    Call it from one thread (the manager belongs to the thread that made it)."""
    global _mgr, _mgr_at
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation, IAudioSessionControl2
    if _mgr is None or time.time() - _mgr_at > MGR_REFRESH:
        _mgr, _mgr_at = AudioUtilities.GetAudioSessionManager(), time.time()
        _names.clear()  # (process ids get reused)
    if _mgr is None:
        return []
    try:
        sessions = _mgr.GetSessionEnumerator()
        count = sessions.GetCount()
    except Exception:
        _mgr = None  # the device went away: find it again next time
        raise
    out = []
    for i in range(count):
        try:
            ctl = sessions.GetSession(i).QueryInterface(IAudioSessionControl2)
            pid = ctl.GetProcessId()
            if not pid or pid in skip_pids:  # (0: Windows' system sounds)
                continue
            if ctl.QueryInterface(IAudioMeterInformation).GetPeakValue() > LOUD:
                if pid not in _names:
                    import psutil
                    _names[pid] = psutil.Process(pid).name()
                out.append(_names[pid])
        except Exception:
            continue
    return out


def phone_busy() -> str:
    """'' or what's playing on the phone: media playing, or a game in front. Only when JARVIS is linked to it."""
    import phone
    if phone.available() or not phone._serial:
        return ""
    try:
        if phone._devices().get(phone._serial) != "device":  # (not linked now: don't start a reconnect from here)
            return ""
        if re.search(r"state=PlaybackState \{state=3\b", phone._shell("dumpsys", "media_session", timeout=8)):
            return "music or a video on the phone"
        if phone.screen_state() != "on":
            return ""
        pkg = phone.foreground_package()
        label = phone._apps_by_package().get(pkg, "")
        if pkg and (_PHONE_GAME.search(pkg) or (label and phone._GAME.search(label))):
            return f"{label or 'a game'} on the phone"
    except Exception as e:  # (the phone went away: not playing as far as JARVIS can tell)
        log.debug("phone playing check failed: %s", e)
    return ""


class Playing:
    """Watches in the background; reason() says what's playing ('' when nothing is). on_change(playing) is called
    when it starts and when it stops."""

    def __init__(self, on_change: Callable[[bool], None] | None = None, check_phone: bool = True):
        self.on_change = on_change
        self.check_phone = check_phone
        self.samples: collections.deque = collections.deque(maxlen=int(6 / TICK))  # (time, loud app or "")
        self.last_sound = 0.0
        self.sound_from = ""
        self.screen = ""
        self.phone = ""
        self.asked_until = 0.0
        self.was = False
        self.clock = time.time  # (tests set their own)
        self._stop = threading.Event()

    # ---------- what the rest of JARVIS asks
    def reason(self) -> str:
        if not ENABLED:
            return ""
        now = self.clock()
        if self.screen:
            return self.screen
        if self.last_sound and now - self.last_sound < HOLD:
            return f"sound from {self.sound_from}" if self.sound_from else "something playing"
        if self.phone:
            return self.phone
        if now < self.asked_until:
            return "what you asked me to play"
        return ""

    @property
    def active(self) -> bool:
        return bool(self.reason())

    def asked_to_play(self):
        """The owner asked JARVIS to play something: be quiet from now (the sound takes over once it starts)."""
        self.asked_until = self.clock() + ASKED_TO_PLAY
        self._changed()

    # ---------- the watching
    def start(self):
        if ENABLED:
            threading.Thread(target=self._loop, name="playing", daemon=True).start()

    def stop(self):
        self._stop.set()

    def note(self, loud: list[str], state: int, now: float | None = None):
        """One look: the apps making sound and Windows' notification state (separate from the loop, for tests)."""
        now = self.clock() if now is None else now
        self.samples.append((now, loud[0] if loud else ""))
        recent = [app for t, app in self.samples if now - t <= 4.0 and app]
        if len(recent) * TICK >= SUSTAINED:  # sound for a while, not just a ding
            self.last_sound, self.sound_from = now, collections.Counter(recent).most_common(1)[0][0]
        self.screen = _BUSY_STATES.get(state, "")
        self._changed()

    def _changed(self):
        now = self.active
        if now != self.was:
            self.was = now
            log.info("playing: %s", self.reason() or "stopped")
            if self.on_change:
                try:
                    self.on_change(now)
                except Exception:
                    log.exception("playing change handler failed")

    def _loop(self):
        import comtypes
        comtypes.CoInitialize()
        mine = {os.getpid()}
        next_phone = 0.0
        while not self._stop.wait(TICK):
            try:
                loud = loud_apps(mine)
            except Exception as e:
                log.debug("audio sessions unavailable: %s", e)
                loud = []
            if self.check_phone and time.time() >= next_phone:
                next_phone = time.time() + PHONE_EVERY
                self.phone = phone_busy()
            self.note(loud, notification_state())
