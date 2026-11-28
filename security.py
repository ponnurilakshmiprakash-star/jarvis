"""Laptop security: the intruder alert and "find my laptop".

Intruder alert (off until you say "turn on intruder alert"):
  Windows only lets administrators read its failed-password log, so JARVIS watches for activity instead: if someone
  uses the keyboard or mouse while the laptop is locked and it isn't unlocked within 40 seconds (you'd unlock it
  straight away), JARVIS takes a webcam photo at that moment and sends it to your phone through your Telegram bot.
  The camera is opened only when that happens; photos you don't need are thrown away, and the ones sent are not
  kept on the laptop. At most one alert every 10 minutes.

Find my laptop (ask your Telegram bot "where's my laptop?"):
  locate: its position from Windows location services (Wi-Fi based, if location is turned on in Windows
  Settings), else a rough city from its internet address (ipinfo.io). The map link goes straight to your
  Telegram; the AI model only hears that it was sent and how accurate it is, never the coordinates.
  photo: a webcam photo and a screenshot to your phone; lock: locks Windows; alarm: full volume siren and a spoken
  warning for 30 seconds.
"""
from __future__ import annotations

import ctypes
import datetime as _dt
import json
import subprocess
import threading
import time
import urllib.request

from settings import DATA, env, log, read_json, write_json

STATE = DATA / "security.json"
UNLOCK_GRACE = int(env("JARVIS_INTRUDER_GRACE_SECONDS", "40") or 40)
ALERT_GAP = 600


def _idle() -> float:
    import telegram_bot
    return telegram_bot.idle_seconds()


def _locked() -> bool:
    import telegram_bot
    return telegram_bot.screen_locked()


def _jpeg(frame, quality: int = 85) -> bytes | None:
    import cv2
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


def _best_face_frame(frames):
    """The frame with the biggest face (or the brightest one, if no face is found)."""
    if not frames:
        return None
    try:
        import cv2
        import presence
        if presence.MODEL.exists():
            best, best_area = None, 0
            for f in frames:
                h, w = f.shape[:2]
                det = cv2.FaceDetectorYN.create(str(presence.MODEL), "", (w, h), score_threshold=0.6)
                _, faces = det.detect(f)
                if faces is not None:
                    area = max(float(x[2] * x[3]) for x in faces)
                    if area > best_area:
                        best, best_area = f, area
            if best is not None:
                return best
    except Exception:
        pass
    return max(frames, key=lambda f: float(f.mean()))


def photo() -> bytes | None:
    import camera
    frames = camera.HUB.frames(8)
    best = _best_face_frame(frames[2:] or frames)  # the first frames are dark while exposure adjusts
    return _jpeg(best) if best is not None else None


class IntruderAlert:
    def __init__(self, send_photo, send_text):
        self.send_photo, self.send_text = send_photo, send_text
        self.on = bool(read_json(STATE, {}).get("intruder", False))
        self._stop = threading.Event()
        self._last_alert = 0.0
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="intruder", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def set(self, on: bool) -> str:
        self.on = on
        st = read_json(STATE, {})
        st["intruder"] = on
        write_json(STATE, st)
        if not on:
            return "Intruder alert off."
        return ("Intruder alert on: if someone uses the laptop while it's locked and doesn't unlock it within "
                f"{UNLOCK_GRACE} seconds, I'll send a webcam photo to your phone.")

    def _run(self):
        was_locked, locked_idle = False, 0.0
        while not self._stop.wait(1.0):
            if not self.on:
                was_locked = False
                continue
            try:
                locked = _locked()
                idle = _idle()
            except Exception:
                continue
            if locked and not was_locked:
                locked_idle = idle
            # activity on the lock screen: input happened after the lock (idle went down)
            if (locked and was_locked and idle < 3 and locked_idle > 5
                    and time.time() - self._last_alert > ALERT_GAP):
                self._check()
                locked_idle = _idle() + 10
            elif locked:
                locked_idle = max(locked_idle, idle)
            was_locked = locked

    def _check(self):
        when = _dt.datetime.now()
        shot = photo()  # take it now, while they're in front of the camera
        end = time.time() + UNLOCK_GRACE
        while time.time() < end:
            if self._stop.wait(1.0):
                return
            if not _locked():
                log.info("intruder alert: unlocked in time (the owner); photo discarded")
                return
        self._last_alert = time.time()
        log.info("intruder alert: lock-screen activity without an unlock; alerting the owner")
        caption = (f"⚠ Someone used your laptop at {when:%I:%M %p} while it was locked and didn't unlock it.")
        if shot:
            self.send_photo(shot, caption)
        else:
            self.send_text(caption + " (I couldn't take a photo: the camera wasn't available.)")


# ---------- find my laptop ----------
def _windows_location(timeout: int = 12) -> tuple[float, float, float] | None:
    """(lat, lon, accuracy m) from Windows location services, or None if it's off or unavailable."""
    script = ("Add-Type -AssemblyName System.Device; $w = New-Object System.Device.Location.GeoCoordinateWatcher; "
              "$w.Start(); $t = 0; while (($w.Status -ne 'Ready' -or $w.Position.Location.IsUnknown) -and $t -lt "
              f"{timeout * 10}) {{ Start-Sleep -Milliseconds 100; $t++ }}; $l = $w.Position.Location; "
              "if ($l.IsUnknown) { 'unknown' } else { '{0},{1},{2}' -f $l.Latitude, $l.Longitude, "
              "$l.HorizontalAccuracy }; $w.Stop()")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                             timeout=timeout + 10, creationflags=0x08000000).stdout.strip()
        if out and out != "unknown":
            lat, lon, acc = (float(x) for x in out.split(",")[:3])
            return lat, lon, acc
    except Exception as e:
        log.info("find my laptop: Windows location unavailable (%s)", type(e).__name__)
    return None


def _ip_location() -> tuple[float, float, str] | None:
    try:
        req = urllib.request.Request("https://ipinfo.io/json", headers={"User-Agent": "JARVIS-assistant"})
        data = json.loads(urllib.request.urlopen(req, timeout=8).read())
        lat, lon = (float(x) for x in data["loc"].split(","))
        place = ", ".join(x for x in (data.get("city"), data.get("region"), data.get("country")) if x)
        return lat, lon, place
    except Exception as e:
        log.info("find my laptop: IP location unavailable (%s)", type(e).__name__)
        return None


def locate() -> tuple[str, str]:
    """(message for the owner's phone with the map link, a note without the position for the AI model).
    The message is empty if the position couldn't be found."""
    loc = _windows_location()
    if loc:
        lat, lon, acc = loc
        return (f"📍 Your laptop is here: https://maps.google.com/?q={lat:.6f},{lon:.6f} "
                f"(Windows location, accurate to about {int(acc)} m).",
                f"from Windows location, accurate to about {int(acc)} m")
    ip = _ip_location()
    if ip:
        lat, lon, place = ip
        return (f"📍 Your laptop is roughly near {place}: https://maps.google.com/?q={lat:.4f},{lon:.4f} "
                "(from its internet connection, so only accurate to the city or area).",
                "only a rough area from its internet connection; turning on Location in Windows Settings > "
                "Privacy & security gives a precise position")
    return "", "I couldn't work out where the laptop is (Windows location is off and the IP lookup failed)."


def lock() -> str:
    ctypes.windll.user32.LockWorkStation()
    return "Locked the laptop."


def alarm(say=None, seconds: int = 30) -> str:
    import tools
    try:
        tools.set_volume(100)
    except Exception:
        pass

    def run():
        import numpy as np
        import winsound
        import wave
        path = DATA / "sounds" / "siren.wav"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            rate = 22050
            t = np.arange(int(rate * 2.0)) / rate
            f = 700 + 500 * (0.5 + 0.5 * np.sin(2 * np.pi * 1.0 * t))
            wave_ = 0.9 * np.sign(np.sin(2 * np.pi * np.cumsum(f) / rate)) * 0.5
            data = (wave_ * 32767).astype(np.int16)
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(data.tobytes())
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
        time.sleep(seconds)
        winsound.PlaySound(None, 0)
        if say:
            say("This laptop has been reported lost. Please contact its owner.")
    threading.Thread(target=run, name="alarm", daemon=True).start()
    return f"Sounding the alarm at full volume for {seconds} seconds."
