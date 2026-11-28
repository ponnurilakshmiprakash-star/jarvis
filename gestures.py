"""Gesture control through the webcam (off until the user turns it on; remembered across restarts).

  ☝ index finger up (hold)     → JARVIS starts listening, like saying "Hey Jarvis"
  ✋ open palm (hold still)     → stop JARVIS talking, or pause / resume what's playing
  👍 / 👎 thumb up / down       → volume up / down (keeps going while held)
  ✌ victory                     → next track      🤟 "I love you" sign → previous track
  ✋ swipe left / right          → previous / next slide or page (arrow keys)

Gestures only do these harmless things: they never answer JARVIS's yes/no confirmations. Recognition runs on this
laptop with Google's MediaPipe gesture model; frames are never saved. It slows down to a few checks a second while
no hand is in view.
"""
from __future__ import annotations

import collections
import threading
import time
import urllib.request
from typing import Callable

from settings import DATA, log, read_json, write_json

STATE = DATA / "gestures.json"
MODEL = DATA / "gestures" / "gesture_recognizer.task"
MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/latest/"
             "gesture_recognizer.task")
HOLD = {"Pointing_Up": 0.5, "Open_Palm": 0.7, "Thumb_Up": 0.35, "Thumb_Down": 0.35, "Victory": 0.5,
        "ILoveYou": 0.5}  # seconds a gesture must be held
ACTIONS = {"Pointing_Up": "wake", "Open_Palm": "palm", "Thumb_Up": "volume_up", "Thumb_Down": "volume_down",
           "Victory": "next", "ILoveYou": "previous"}
REPEAT = {"volume_up", "volume_down"}  # repeat while held
COOLDOWN = 1.2
SWIPE_DIST = 0.28   # fraction of the frame's width
SWIPE_TIME = 0.45   # seconds


def download_model() -> bool:
    if MODEL.exists():
        return True
    try:
        MODEL.parent.mkdir(parents=True, exist_ok=True)
        tmp = MODEL.with_suffix(".part")
        urllib.request.urlretrieve(MODEL_URL, tmp)
        tmp.replace(MODEL)
        return True
    except Exception as e:
        log.warning("couldn't download the gesture model: %s", e)
        return False


class Gestures:
    def __init__(self, on_gesture: Callable[[str], None]):
        """on_gesture(action): wake | palm | volume_up | volume_down | next | previous | swipe_left | swipe_right"""
        self.on_gesture = on_gesture
        self.enabled = bool(read_json(STATE, {}).get("on", False))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.seen_hand = 0.0

    def start(self):
        if self.enabled:
            self._run_thread()

    def stop(self):
        self._stop.set()

    def configure(self, action: str) -> str:
        import camera
        if action == "on":
            if not MODEL.exists() and not download_model():
                return "Couldn't download the gesture model (no internet?). Try again later."
            self.enabled = True
            write_json(STATE, {"on": True})
            self._run_thread()
            time.sleep(2.5)
            if camera.HUB.error:
                return ("Gesture control is on, but the webcam isn't available right now (another app may be using "
                        "it, or it's blocked in Windows privacy settings). I'll keep trying.")
            return ("Gesture control is on. Index finger up = listen; open palm = stop talking or pause/play; thumb "
                    "up/down = volume; victory = next track; the 'I love you' sign = previous; swipe your hand "
                    "left/right = previous/next slide. Say 'turn off gestures' to stop using the camera.")
        if action == "off":
            self.enabled = False
            write_json(STATE, {"on": False})
            self._stop.set()
            return "Gesture control is off; the camera isn't used for it any more."
        if not self.enabled:
            return "Gesture control is off."
        return "Gesture control is on" + (", but the webcam isn't available right now." if camera.HUB.error else ".")

    def _run_thread(self):
        if self._thread and self._thread.is_alive() and not self._stop.is_set():
            return
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, args=(self._stop,), name="gestures", daemon=True)
        self._thread.start()

    def _loop(self, stop: threading.Event):
        import camera
        try:
            import cv2
            import mediapipe as mp
            from mediapipe.tasks.python import BaseOptions, vision
        except ImportError as e:
            log.warning("gestures unavailable: %s", e)
            return
        if not MODEL.exists() and not download_model():
            return
        options = vision.GestureRecognizerOptions(
            base_options=BaseOptions(model_asset_path=str(MODEL)), running_mode=vision.RunningMode.VIDEO,
            num_hands=1, min_hand_detection_confidence=0.6, min_hand_presence_confidence=0.6,
            min_tracking_confidence=0.5)
        camera.HUB.subscribe("gestures")
        log.info("gestures: on")
        current, since, last_action, last_fire = "", 0.0, 0.0, 0.0
        track: collections.deque = collections.deque()  # (time, x of the palm centre, mirrored)
        t0 = time.time()
        try:
            with vision.GestureRecognizer.create_from_options(options) as recognizer:
                while not stop.is_set():
                    now = time.time()
                    idle = now - self.seen_hand > 20
                    stop.wait(0.25 if idle else 0.06)  # a few checks a second until a hand shows up
                    frame = camera.HUB.frame(0.5)
                    if frame is None:
                        continue
                    small = cv2.resize(frame, (640, int(frame.shape[0] * 640 / frame.shape[1])))
                    image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
                    result = recognizer.recognize_for_video(image, int((time.time() - t0) * 1000))
                    now = time.time()
                    if not result.hand_landmarks:
                        current, track = "", collections.deque()
                        continue
                    self.seen_hand = now
                    marks = result.hand_landmarks[0]
                    x = 1.0 - (marks[0].x + marks[9].x) / 2  # mirrored: the user's right is right
                    track.append((now, x))
                    while track and now - track[0][0] > SWIPE_TIME:
                        track.popleft()
                    best = result.gestures[0][0] if result.gestures and result.gestures[0] else None
                    name = best.category_name if best is not None and best.score >= 0.6 else ""
                    # a swipe: the hand crossed a good part of the frame quickly
                    if len(track) >= 3 and now - last_action > COOLDOWN:
                        dx = track[-1][1] - track[0][1]
                        if abs(dx) >= SWIPE_DIST:
                            self._fire("swipe_right" if dx > 0 else "swipe_left")
                            last_action, current, track = now, "", collections.deque()
                            continue
                    if name != current:
                        current, since, last_fire = name, now, 0.0
                        continue
                    action = ACTIONS.get(name)
                    if not action or now - since < HOLD.get(name, 0.5):
                        continue
                    if name == "Open_Palm" and len(track) >= 2 and abs(track[-1][1] - track[0][1]) > 0.06:
                        continue  # moving: probably the start of a swipe, not a held palm
                    if action in REPEAT:
                        if now - last_fire >= 0.35:
                            self._fire(action)
                            last_fire = last_action = now
                    elif not last_fire and now - last_action > COOLDOWN:
                        self._fire(action)
                        last_fire = last_action = now
        except Exception:
            log.exception("gesture recognition failed")
        finally:
            camera.HUB.unsubscribe("gestures")
            log.info("gestures: off")

    def _fire(self, action: str):
        log.info("gesture: %s", action)
        try:
            self.on_gesture(action)
        except Exception:
            log.exception("gesture action failed")
