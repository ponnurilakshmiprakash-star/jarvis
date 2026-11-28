"""Presence: lock the PC when you walk away, and welcome you back with what you missed.

Off until you ask for it ("turn on auto-lock", "lock the laptop when I leave"); remembered across restarts.
- Auto-lock: only once nobody has touched the keyboard or mouse for a minute does JARVIS glance through the webcam
  (a few frames, every 20 seconds, nothing saved, all on this laptop). If nobody is in front of it for
  JARVIS_PRESENCE_LOCK_MINUTES (default 2), it locks Windows. If another app is using the camera (a video call),
  it assumes you're there.
- Welcome back: when you return after being away (locked, or no input for 5 minutes), it greets you and sums up
  the messages and alerts that came in meanwhile. That part needs no camera.
"""
from __future__ import annotations

import ctypes
import threading
import time
from typing import Callable

from settings import DATA, env, log, read_json, write_json

STATE = DATA / "presence.json"
MODEL = DATA / "presence" / "face_detection_yunet_2023mar.onnx"
MODEL_URL = "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
LOCK_MINUTES = float(env("JARVIS_PRESENCE_LOCK_MINUTES", "2"))
CHECK_AFTER_IDLE = 60      # seconds without input before the camera is used
CHECK_EVERY = 20           # seconds between camera checks while idle
AWAY_IDLE = 5 * 60         # no input for this long counts as away (for the welcome back)
TICK = 5                   # seconds between checks


def lock_workstation():
    ctypes.windll.user32.LockWorkStation()


def audio_playing() -> bool:
    """Is sound coming out of the speakers (a film, music, a call)? Then someone's probably there even without
    touching anything, and a dark room shouldn't get the laptop locked."""
    try:
        import comtypes
        comtypes.CoInitialize()
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
        from comtypes import CLSCTX_ALL
        dev = AudioUtilities.GetSpeakers()
        dev = getattr(dev, "_dev", dev)
        meter = dev.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None).QueryInterface(IAudioMeterInformation)
        return meter.GetPeakValue() > 0.001
    except Exception as e:
        log.debug("audio meter unavailable: %s", e)
        return False


def download_model() -> bool:
    if MODEL.exists():
        return True
    try:
        import urllib.request
        MODEL.parent.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(MODEL_URL, MODEL)
        return True
    except Exception as e:
        log.warning("couldn't download the face detector: %s", e)
        return False


def someone_there(camera: int = 0) -> bool | None:
    """Look through the webcam: True if a face is seen, False if not, None if the camera can't be used
    (busy in a call, blocked in privacy settings, or no camera)."""
    import cv2

    import camera as cam
    frames = cam.HUB.frames(6)  # the stream's newest frame if gestures/posture have it on, else a quick look
    if not frames:
        return None
    if not MODEL.exists() and not download_model():
        return None  # can't tell without the face model: never lock on a guess
    h, w = frames[-1].shape[:2]
    detector = cv2.FaceDetectorYN.create(str(MODEL), "", (w, h), score_threshold=0.6)
    for frame in frames[-3:]:
        _, faces = detector.detect(frame)
        if faces is not None and len(faces):
            return True
    return False


class Presence:
    def __init__(self, on_return: Callable[[float], None], on_lock: Callable[[], None] = lambda: None):
        """on_return(seconds away): the user is back. on_lock(): JARVIS just locked the PC."""
        self.on_return = on_return
        self.on_lock = on_lock
        state = read_json(STATE, {})
        self.auto_lock = bool(state.get("auto_lock", False))
        self.greet = bool(state.get("greet", True))
        self.away_since: float | None = None
        self._empty_since: float | None = None
        self._last_check = 0.0
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, name="presence", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _save(self):
        write_json(STATE, {"auto_lock": self.auto_lock, "greet": self.greet})

    def configure(self, action: str) -> str:
        if action in ("on", "auto_lock_on"):
            seen = someone_there()
            self.auto_lock = True
            self._save()
            camera = ("I can see you on the camera." if seen else
                      "I can't see a face right now: check the camera isn't covered." if seen is False else
                      "The camera isn't available right now (in use, or blocked in Settings > Privacy > Camera).")
            return (f"Auto-lock on: when you've left the laptop for {LOCK_MINUTES:g} minutes, I'll lock it. "
                    f"{camera}")
        if action in ("off", "auto_lock_off"):
            self.auto_lock = False
            self._save()
            return "Auto-lock off: I won't use the camera."
        if action == "greet_on":
            self.greet = True
            self._save()
            return "I'll welcome you back and tell you what you missed."
        if action == "greet_off":
            self.greet = False
            self._save()
            return "No more welcome-back summaries."
        return (f"Auto-lock is {'on' if self.auto_lock else 'off'}; welcome-back summaries are "
                f"{'on' if self.greet else 'off'}.")

    # ---------- loop ----------
    def _loop(self):
        from telegram_bot import idle_seconds, screen_locked
        while not self._stop.wait(TICK):
            try:
                locked, idle = screen_locked(), idle_seconds()
                now = time.time()
                if locked or idle >= AWAY_IDLE:
                    if self.away_since is None:
                        self.away_since = now - (0 if locked else idle)
                elif self.away_since is not None and idle < 10:  # input again: back
                    away = now - self.away_since
                    self.away_since = None
                    self._empty_since = None
                    if self.greet and away >= AWAY_IDLE:
                        self.on_return(away)
                if self.auto_lock and not locked and idle >= CHECK_AFTER_IDLE:
                    self._camera_step(now)
                else:
                    self._empty_since = None
            except Exception:
                log.exception("presence check failed")

    def _camera_step(self, now: float):
        if now - self._last_check < CHECK_EVERY:
            return
        self._last_check = now
        seen = None if audio_playing() else someone_there()
        if seen is not False:  # a face, sound playing, or the camera is busy (a call): someone's there
            self._empty_since = None
            return
        if self._empty_since is None:
            self._empty_since = now
            log.info("presence: nobody in front of the laptop")
        elif now - self._empty_since >= LOCK_MINUTES * 60:
            log.info("presence: locking the PC (nobody there for %.0f s)", now - self._empty_since)
            self._empty_since = None
            lock_workstation()
            self.on_lock()
