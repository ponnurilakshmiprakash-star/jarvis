"""Record what the laptop hears: the microphone, the laptop's own sound (anything playing: Google Meet, YouTube,
music), or both mixed into one 16 kHz mono track. Used by the lecture recorder and song recognition.

The laptop's own sound comes from WASAPI loopback (pyaudiowpatch). Windows only delivers loopback audio while
something is playing, so the mix runs on the wall clock and fills quiet gaps with silence.
"""
from __future__ import annotations

import collections
import threading
import time
from typing import Callable

import numpy as np

from settings import env, log

RATE = 16000


class Capture:
    def __init__(self, source: str = "both", on_audio: Callable[[np.ndarray], None] | None = None):
        """source: 'mic', 'system' or 'both'. on_audio(int16 samples) is called about 10 times a second."""
        self.source = source
        self.on_audio = on_audio
        self.have_mic = self.have_system = False
        self.system_heard = False  # any non-silent sound from the laptop itself so far
        self._mic: collections.deque[np.ndarray] = collections.deque()
        self._sys: collections.deque[np.ndarray] = collections.deque()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._streams = []
        self._pa = None
        self._resampler = None
        self._sys_rate = 0
        self.error = ""

    # ---------- streams ----------
    def start(self) -> "Capture":
        import pyaudiowpatch as pa
        self._pa = pa.PyAudio()
        if self.source in ("system", "both"):
            try:
                dev = self._pa.get_default_wasapi_loopback()
                ch = max(1, int(dev["maxInputChannels"]))
                self._sys_rate = int(dev["defaultSampleRate"])

                def sys_cb(data, frames, info, status, ch=ch):
                    x = np.frombuffer(data, dtype=np.int16)
                    if ch > 1:
                        x = x.reshape(-1, ch).mean(axis=1).astype(np.int16)
                    with self._lock:
                        self._sys.append(x)
                    return (None, pa.paContinue)

                self._streams.append(self._pa.open(format=pa.paInt16, channels=ch, rate=self._sys_rate, input=True,
                                                   input_device_index=dev["index"],
                                                   frames_per_buffer=self._sys_rate // 20, stream_callback=sys_cb))
                self.have_system = True
            except Exception as e:
                log.warning("capture: the laptop's own sound isn't available: %s", e)
                self.error = "I can't capture the laptop's own sound on this PC, so only the microphone is used."
        if self.source in ("mic", "both") or not self.have_system:
            try:
                kw = {}
                idx = env("JARVIS_MIC_INDEX")
                if idx.strip().isdigit():
                    kw["input_device_index"] = int(idx)

                def mic_cb(data, frames, info, status):
                    with self._lock:
                        self._mic.append(np.frombuffer(data, dtype=np.int16).copy())
                    return (None, pa.paContinue)

                self._streams.append(self._pa.open(format=pa.paInt16, channels=1, rate=RATE, input=True,
                                                   frames_per_buffer=RATE // 20, stream_callback=mic_cb, **kw))
                self.have_mic = True
            except Exception as e:
                log.warning("capture: microphone unavailable: %s", e)
                self.error = self.error or "The microphone isn't available."
        if not (self.have_mic or self.have_system):
            self.close()
            raise RuntimeError(self.error or "No audio source is available.")
        if self.have_system:
            import av
            self._resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        threading.Thread(target=self._mix_loop, name="capture-mix", daemon=True).start()
        return self

    def stop(self):
        self._stop.set()

    def close(self):
        for s in self._streams:
            try:
                s.stop_stream()
                s.close()
            except Exception:
                pass
        self._streams = []
        if self._pa:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None

    # ---------- mixing ----------
    def _resample(self, x: np.ndarray) -> np.ndarray:
        if self._sys_rate == RATE:
            return x
        import av
        frame = av.AudioFrame.from_ndarray(x.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = self._sys_rate
        out = [f.to_ndarray().ravel() for f in self._resampler.resample(frame)]
        return np.concatenate(out).astype(np.int16) if out else np.zeros(0, np.int16)

    @staticmethod
    def _take(buf: collections.deque, store: list, n: int) -> np.ndarray:
        """n samples from a source (its leftovers first), padded with silence when it delivered less."""
        while buf:
            store.append(buf.popleft())
        have = np.concatenate(store) if store else np.zeros(0, np.int16)
        out, rest = have[:n], have[n:]
        store.clear()
        if len(rest) > RATE:  # more than a second ahead (clock drift between devices): drop the excess
            rest = rest[-RATE // 2:]
        if len(rest):
            store.append(rest)
        return np.pad(out, (0, n - len(out))) if len(out) < n else out

    def _mix_loop(self):
        t0, made = time.time(), 0
        mic_left: list = []
        sys_left: list = []
        try:
            while not self._stop.wait(0.1):
                n = int((time.time() - t0) * RATE) - made
                if n <= 0:
                    continue
                with self._lock:
                    mic_raw = list(self._mic)
                    sys_raw = list(self._sys)
                    self._mic.clear()
                    self._sys.clear()
                parts = []
                if self.have_mic:
                    parts.append(self._take(collections.deque(mic_raw), mic_left, n).astype(np.int32))
                if self.have_system:
                    sys16 = [self._resample(x) for x in sys_raw]
                    s = self._take(collections.deque(sys16), sys_left, n)
                    if not self.system_heard and len(s) and np.abs(s).max() > 300:
                        self.system_heard = True
                    parts.append(s.astype(np.int32))
                mixed = np.clip(sum(parts), -32768, 32767).astype(np.int16)
                made += n
                if self.on_audio:
                    self.on_audio(mixed)
        except Exception:
            log.exception("audio capture failed")
        finally:
            self.close()


def record(seconds: float, source: str = "both") -> tuple[np.ndarray, Capture]:
    """Record for a few seconds and return the samples (and the capture, to see what it heard)."""
    chunks: list[np.ndarray] = []
    cap = Capture(source, chunks.append).start()
    time.sleep(seconds)
    cap.stop()
    time.sleep(0.25)
    return (np.concatenate(chunks) if chunks else np.zeros(0, np.int16)), cap


def wav_bytes(samples: np.ndarray, rate: int = RATE) -> bytes:
    import io
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.astype(np.int16).tobytes())
    return buf.getvalue()
