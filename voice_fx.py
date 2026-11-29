"""JARVIS's sound: the optional "AI" voice effect and the HUD sounds (start-up, listening, done, error).

The effect is a light touch, not a robot voice: lows trimmed, a little "presence" lift, a soft top end and a few
very short reflections that give the faint metallic, helmet-speaker colour of the films. It runs on the audio as it
streams (the state carries over between chunks), costs well under 1% CPU, and is off unless turned on
("turn on the voice effect" / JARVIS_VOICE_EFFECT=on).

The HUD sounds are synthesised once into data/sounds/*.wav and played without blocking.
"""
from __future__ import annotations

import logging
import math
import struct
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger("jarvis")
SOUND_DIR = Path(__file__).parent / "data" / "sounds"
SOUND_VERSION = 2  # bump to re-make the sound files after changing them


def _biquad(kind: str, f0: float, rate: int, q: float = 0.707, gain_db: float = 0.0):
    """RBJ audio-EQ-cookbook biquad coefficients (b, a)."""
    w = 2 * math.pi * f0 / rate
    cos_w, alpha = math.cos(w), math.sin(w) / (2 * q)
    a_lin = 10 ** (gain_db / 40)
    if kind == "highpass":
        b = [(1 + cos_w) / 2, -(1 + cos_w), (1 + cos_w) / 2]
        a = [1 + alpha, -2 * cos_w, 1 - alpha]
    elif kind == "lowpass":
        b = [(1 - cos_w) / 2, 1 - cos_w, (1 - cos_w) / 2]
        a = [1 + alpha, -2 * cos_w, 1 - alpha]
    else:  # peaking
        b = [1 + alpha * a_lin, -2 * cos_w, 1 - alpha * a_lin]
        a = [1 + alpha / a_lin, -2 * cos_w, 1 - alpha / a_lin]
    return np.array(b) / a[0], np.array(a) / a[0]


class VoiceFX:
    """Streaming effect for 16-bit mono PCM. process() takes and returns bytes of the same length."""

    TAPS = ((0.009, 0.20), (0.017, 0.13), (0.029, 0.08), (0.047, 0.05))  # (delay s, level): short reflections

    def __init__(self, rate: int):
        from scipy.signal import lfilter_zi
        self.rate = rate
        self.filters = [_biquad("highpass", 150, rate), _biquad("peak", 2900, rate, q=0.9, gain_db=3.5),
                        _biquad("lowpass", 7600, rate, q=0.6)]
        self.zi = [lfilter_zi(b, a) * 0.0 for b, a in self.filters]
        self.delays = [(int(d * rate), g) for d, g in self.TAPS]
        self.tail = np.zeros(max(d for d, _ in self.delays), dtype=np.float64)
        self.gain = 0.82  # headroom for the reflections
        self._odd = b""

    def process(self, pcm: bytes) -> bytes:
        from scipy.signal import lfilter
        pcm = self._odd + pcm
        if len(pcm) % 2:
            pcm, self._odd = pcm[:-1], pcm[-1:]
        else:
            self._odd = b""
        if not pcm:
            return b""
        x = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
        for i, (b, a) in enumerate(self.filters):
            x, self.zi[i] = lfilter(b, a, x, zi=self.zi[i])
        hist = np.concatenate([self.tail, x])
        n, start = len(x), len(self.tail)
        y = x.copy()
        for d, g in self.delays:
            y += g * hist[start - d:start - d + n]
        self.tail = hist[-len(self.tail):]
        y = np.clip(y * self.gain, -32768, 32767)
        return y.astype(np.int16).tobytes()


class UltronFX:
    """Ultron's offline voice: a chest-heavy, metallic machine colour on top of the Piper voice (the pitch drop
    itself comes from playing the audio a little slower: ULTRON_PITCH in voice.py). Streaming, like VoiceFX: a slow
    ring modulation for the synthetic grain, two short resonant echoes for the metal, and soft saturation."""

    TAPS = ((0.0041, 0.34), (0.0067, 0.22), (0.013, 0.12))  # (delay s, level): comb-like metallic resonance
    RING_HZ, RING_DEPTH = 41.0, 0.22

    def __init__(self, rate: int):
        from scipy.signal import lfilter_zi
        self.rate = rate
        self.filters = [_biquad("highpass", 75, rate), _biquad("peak", 190, rate, q=0.8, gain_db=5.0),
                        _biquad("peak", 1400, rate, q=1.1, gain_db=2.5), _biquad("lowpass", 6200, rate, q=0.7)]
        self.zi = [lfilter_zi(b, a) * 0.0 for b, a in self.filters]
        self.delays = [(max(1, int(d * rate)), g) for d, g in self.TAPS]
        self.tail = np.zeros(max(d for d, _ in self.delays), dtype=np.float64)
        self.phase = 0.0
        self._odd = b""

    def process(self, pcm: bytes) -> bytes:
        from scipy.signal import lfilter
        pcm = self._odd + pcm
        if len(pcm) % 2:
            pcm, self._odd = pcm[:-1], pcm[-1:]
        else:
            self._odd = b""
        if not pcm:
            return b""
        x = np.frombuffer(pcm, dtype=np.int16).astype(np.float64)
        for i, (b, a) in enumerate(self.filters):
            x, self.zi[i] = lfilter(b, a, x, zi=self.zi[i])
        n = len(x)
        t = self.phase + 2 * math.pi * self.RING_HZ * np.arange(n) / self.rate
        self.phase = float((self.phase + 2 * math.pi * self.RING_HZ * n / self.rate) % (2 * math.pi))
        x = x * (1 - self.RING_DEPTH + self.RING_DEPTH * np.sin(t))
        hist = np.concatenate([self.tail, x])
        start = len(self.tail)
        y = x.copy()
        for d, g in self.delays:
            y += g * hist[start - d:start - d + n]
        self.tail = hist[-len(self.tail):]
        y = np.tanh(y / 32768 * 1.5) / math.tanh(1.5) * 32768 * 0.78  # soft saturation, with headroom
        return np.clip(y, -32768, 32767).astype(np.int16).tobytes()


# ---------- HUD sounds ----------
def _tone(freqs, dur, rate, vol=0.22, attack=0.004, decay=None, glide_to=None):
    n = int(rate * dur)
    t = np.arange(n) / rate
    if glide_to:  # a frequency sweep (start-up)
        f = np.linspace(freqs[0], glide_to, n)
        phase = 2 * np.pi * np.cumsum(f) / rate
        wave_ = np.sin(phase) + 0.25 * np.sin(2 * phase)
    else:
        wave_ = sum(np.sin(2 * np.pi * f * t) * (0.6 ** k) for k, f in enumerate(freqs))
    env = np.minimum(1.0, t / attack) * np.exp(-t / (decay or dur / 3))
    return vol * wave_ / max(1e-9, np.max(np.abs(wave_))) * env


def _sounds(rate: int) -> dict[str, np.ndarray]:
    gap = lambda s: np.zeros(int(rate * s))  # noqa: E731
    return {
        # a soft rising sweep with a bright ping on top
        "startup": np.concatenate([_tone([220], 0.42, rate, vol=0.16, attack=0.08, decay=0.5, glide_to=880),
                                   _tone([1760, 2640], 0.35, rate, vol=0.12, decay=0.12)]),
        "listen": np.concatenate([_tone([1046.5, 2093], 0.07, rate, vol=0.2, decay=0.04), gap(0.015),
                                  _tone([1568, 3136], 0.11, rate, vol=0.2, decay=0.05)]),
        "done": np.concatenate([_tone([1318.5, 2637], 0.06, rate, vol=0.13, decay=0.03), gap(0.01),
                                _tone([1975.5], 0.12, rate, vol=0.11, decay=0.05)]),
        "error": np.concatenate([_tone([392, 784], 0.11, rate, vol=0.2, decay=0.06), gap(0.02),
                                 _tone([293.7, 587.3], 0.18, rate, vol=0.2, decay=0.08)]),
    }


def sound_path(kind: str) -> Path | None:
    path = SOUND_DIR / f"{kind}.v{SOUND_VERSION}.wav"
    if path.exists():
        return path
    try:
        rate = 44100
        sounds = _sounds(rate)
        if kind not in sounds:
            return None
        SOUND_DIR.mkdir(parents=True, exist_ok=True)
        for old in SOUND_DIR.glob(f"{kind}.v*.wav"):
            old.unlink(missing_ok=True)
        data = np.clip(sounds[kind] * 32767, -32768, 32767).astype(np.int16)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(struct.pack(f"<{len(data)}h", *data.tolist()))
        return path
    except Exception as e:
        log.info("couldn't make the %s sound (%s)", kind, e)
        return None


def play(kind: str):
    """Play a HUD sound without waiting for it."""
    try:
        import winsound
        path = sound_path(kind)
        if path:
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass
