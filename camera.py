"""The webcam, shared by JARVIS's camera features (all off until the user asks for them).

Gesture control and posture checks keep it streaming while they're on; "look at this" and the presence check
take a frame from that stream, or open the camera for a moment when it isn't running. Frames stay in memory and
are never saved to disk.
"""
from __future__ import annotations

import threading
import time

from settings import env, log

INDEX = int(env("JARVIS_CAMERA_INDEX", "0") or 0)
WIDTH, HEIGHT = 1280, 720
UNAVAILABLE = ("I can't use the webcam: another app may be using it (a video call), it may be turned off in "
               "Windows Settings > Privacy > Camera, or there's no camera.")


def _open():
    import cv2
    cap = cv2.VideoCapture(INDEX, cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        return None
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, WIDTH)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, HEIGHT)
    return cap


class Hub:
    def __init__(self):
        self._users: set[str] = set()
        self._lock = threading.Lock()
        self._frame = None
        self._frame_t = 0.0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.error = ""

    # ----- streaming, for features that watch continuously -----
    def subscribe(self, name: str):
        with self._lock:
            self._users.add(name)
            if self._thread is None or not self._thread.is_alive() or self._stop.is_set():
                if self._thread is not None and self._thread.is_alive():
                    self._thread.join(timeout=3)
                self._stop = threading.Event()
                self._thread = threading.Thread(target=self._run, args=(self._stop,), name="camera", daemon=True)
                self._thread.start()

    def unsubscribe(self, name: str):
        with self._lock:
            self._users.discard(name)
            if not self._users:
                self._stop.set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def _run(self, stop: threading.Event):
        cap = None
        try:
            while not stop.is_set():
                if cap is None:
                    cap = _open()
                    if cap is None:
                        if not self.error:
                            log.info("camera: unavailable, retrying every 10 s")
                        self.error = UNAVAILABLE
                        stop.wait(10)  # e.g. a video call has it; try again later
                        continue
                    self.error = ""
                ok, frame = cap.read()
                if not ok or frame is None:
                    cap.release()
                    cap = None
                    stop.wait(2)
                    continue
                self._frame, self._frame_t = frame, time.time()
        except Exception:
            log.exception("camera stream failed")
        finally:
            if cap is not None:
                cap.release()
            self._frame = None

    def frame(self, max_age: float = 1.0):
        """The newest frame from the stream (None if it isn't running or is stale)."""
        f = self._frame
        return f if f is not None and time.time() - self._frame_t <= max_age else None

    # ----- one-off pictures -----
    def snapshot(self, settle: float = 0.9):
        """One well-exposed frame: from the stream if it's running, else by opening the camera briefly."""
        f = self.frame()
        if f is not None:
            return f.copy()
        cap = _open()
        if cap is None:
            return None
        try:
            frame, t0 = None, time.time()
            while time.time() - t0 < settle or frame is None:  # the first frames are dark while exposure adjusts
                ok, f = cap.read()
                if ok and f is not None:
                    frame = f
                elif time.time() - t0 > 4:
                    break
            return frame
        finally:
            cap.release()

    def frames(self, n: int = 6):
        """A few frames for a quick check (presence)."""
        f = self.frame(2.0)
        if f is not None:
            return [f]
        cap = _open()
        if cap is None:
            return []
        try:
            out = []
            for _ in range(n):
                ok, f = cap.read()
                if ok and f is not None:
                    out.append(f)
            return out
        finally:
            cap.release()


HUB = Hub()


def look(question: str = "") -> dict | str:
    """A photo from the webcam for the AI to look at ('what am I holding?', 'read this label')."""
    import base64

    import cv2
    frame = HUB.snapshot()
    if frame is None:
        return UNAVAILABLE
    if float(frame.mean()) < 12:
        return "The webcam picture is black: the lens may be covered (privacy shutter) or the room is too dark."
    h, w = frame.shape[:2]
    if w > 1280:
        frame = cv2.resize(frame, (1280, int(h * 1280 / w)))
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        return "Couldn't encode the webcam picture."
    log.info("camera: took a photo for the AI to look at (not saved)")
    return {"__image__": base64.b64encode(buf.tobytes()).decode(), "media_type": "image/jpeg",
            "note": "A photo just taken with the laptop's webcam (facing the user; not saved anywhere). Answer "
                    "what the user asked about it" + (f": {question}" if question else "."),
            "caption": "Here is the photo from the webcam:"}
