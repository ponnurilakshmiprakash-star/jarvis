"""Voice ID: tell the owner's voice from anyone else's, entirely on this laptop.

Each spoken command is turned into a "voiceprint" (a CAM++ speaker embedding, run with sherpa-onnx) and compared
with the owner's. JARVIS_VOICE_ID picks what happens when the voice isn't the owner's:
  actions (default)  others may ask questions, but JARVIS won't do anything for them (no apps, files, messages,
                     calls, settings...) and won't share what it knows about the owner
  strict             others are ignored completely
  off                no voice check
Typed commands, routines and the paired Telegram chat are always the owner.

The voiceprint is built by the guided recording (voice_enroll.py: ~25 varied phrases, the most thorough), from the
voice check recordings (voice_check.py) or by saying "learn my voice" (the next few commands teach it), and it keeps
adapting to new microphones and rooms from commands it is sure about. It is stored in data/voiceid/profile.npz and
never leaves the laptop.
"""
from __future__ import annotations

import threading
import urllib.request
from pathlib import Path

import numpy as np

from settings import DATA, env, log

MODE = env("JARVIS_VOICE_ID", "actions").lower()           # actions | strict | off
THRESHOLD = float(env("JARVIS_VOICE_ID_THRESHOLD", "0.45"))  # owner scored ~0.7-0.8 in tests, others under 0.35
LEARN_ABOVE = 0.6       # commands this sure about keep the voiceprint up to date
MIN_SPEECH = 0.8        # seconds: shorter phrases ("stop", "yes") can't be judged reliably
ANCHORS, ADAPTED = 40, 30  # samples kept: from enrolment (voice_enroll.py records ~25 varied ones), from use
RATE = 16000

DIR = DATA / "voiceid"
MODEL = DIR / "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
             "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx")
PROFILE = DIR / "profile.npz"


def download_model() -> bool:
    if MODEL.exists():
        return True
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = MODEL.with_suffix(".part")
    try:
        urllib.request.urlretrieve(MODEL_URL, tmp)
        tmp.replace(MODEL)
        return True
    except Exception as e:
        log.warning("couldn't download the voice ID model: %s", e)
        tmp.unlink(missing_ok=True)
        return False


def speech_seconds(samples: np.ndarray) -> float:
    """Roughly how much of the clip is someone talking (30 ms frames clearly above the background)."""
    n = len(samples) // 480
    if not n:
        return 0.0
    rms = np.sqrt(np.mean(samples[:n * 480].reshape(n, 480).astype(np.float64) ** 2, axis=1))
    floor = max(np.percentile(rms, 20) * 3, 0.01)
    return float(np.sum(rms > floor)) * 0.03


class VoiceID:
    def __init__(self):
        self._lock = threading.Lock()
        self._extractor = None
        self.anchors = np.zeros((0, 0), np.float32)   # from enrolment
        self.adapted = np.zeros((0, 0), np.float32)   # learnt from confident commands since
        self.learning = 0                             # upcoming commands to learn as the owner, unconditionally
        try:
            data = np.load(PROFILE)
            self.anchors, self.adapted = data["anchors"], data["adapted"]
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("voice ID profile unreadable: %s", e)

    # ---------- state ----------
    @property
    def active(self) -> bool:
        """Checking voices: switched on, the model is here and the owner's voice is known."""
        return MODE != "off" and MODEL.exists() and len(self.anchors) >= 3

    def status(self) -> str:
        if MODE == "off":
            return "Voice ID is off (JARVIS_VOICE_ID=off)."
        if not MODEL.exists():
            return "Voice ID model isn't downloaded yet (run setup.bat)."
        if len(self.anchors) < 3:
            left = 3 - len(self.anchors)
            return (f"I don't know the owner's voice yet ({left} more spoken commands needed)."
                    if self.learning else "I don't know the owner's voice yet: say 'learn my voice'.")
        return (f"Voice ID is on ({MODE} mode): I know the owner's voice from {len(self.anchors)} samples, "
                f"plus {len(self.adapted)} recent commands.")

    # ---------- voiceprints ----------
    def _embed(self, samples: np.ndarray) -> np.ndarray | None:
        with self._lock:
            if self._extractor is None:
                import sherpa_onnx
                self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
                    sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODEL), num_threads=2))
            stream = self._extractor.create_stream()
            stream.accept_waveform(RATE, samples)
            stream.input_finished()
            e = np.asarray(self._extractor.compute(stream), dtype=np.float32)
        norm = np.linalg.norm(e)
        return e / norm if norm else None

    def _centroid(self) -> np.ndarray:
        both = self.anchors if not len(self.adapted) else np.vstack([self.anchors, self.adapted])
        c = both.mean(axis=0)
        return c / np.linalg.norm(c)

    def _add(self, e: np.ndarray, anchor: bool):
        if anchor:
            self.anchors = (np.vstack([self.anchors, e]) if len(self.anchors) else e[None])[-ANCHORS:]
        else:
            self.adapted = (np.vstack([self.adapted, e]) if len(self.adapted) else e[None])[-ADAPTED:]
        DIR.mkdir(parents=True, exist_ok=True)
        np.savez(PROFILE, anchors=self.anchors.astype(np.float32),
                 adapted=self.adapted.astype(np.float32) if len(self.adapted) else np.zeros((0, e.size), np.float32))

    def check(self, audio: bytes) -> str | None:
        """16 kHz int16 PCM of one spoken command -> "owner", "guest", "unsure" (too short to tell),
        or None (voice ID isn't active)."""
        if MODE == "off" or not MODEL.exists() or not audio:
            return None
        samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
        if speech_seconds(samples) < MIN_SPEECH:
            return "unsure" if self.active else None
        try:
            e = self._embed(samples)
        except Exception as ex:
            log.warning("voice ID failed: %s", ex)
            return None
        if e is None:
            return None
        if self.learning:
            self.learning -= 1
            self._add(e, anchor=True)
            log.info("voice ID: learnt a sample of the owner's voice (%d so far)", len(self.anchors))
            return "owner"
        if not self.active:
            return None
        score = float(e @ self._centroid())
        log.info("voice ID score %.2f", score)
        if score >= LEARN_ABOVE:
            self._add(e, anchor=False)
        return "owner" if score >= THRESHOLD else "guest"

    # ---------- enrolment ----------
    def learn(self, count: int = 5):
        """Treat the next `count` spoken commands as the owner's voice."""
        self.learning = count

    def reload(self) -> bool:
        """Read the voiceprint from disk again (voice_enroll.py just made a new one)."""
        try:
            with np.load(PROFILE) as data:
                anchors, adapted = data["anchors"], data["adapted"]
        except Exception as e:
            log.warning("voice ID profile unreadable: %s", e)
            return False
        self.anchors, self.adapted, self.learning = anchors, adapted, 0
        log.info("voice ID: new voiceprint loaded (%d samples)", len(anchors))
        return True

    def reset(self):
        self.anchors = np.zeros((0, 0), np.float32)
        self.adapted = np.zeros((0, 0), np.float32)
        self.learning = 0
        PROFILE.unlink(missing_ok=True)

    def enroll_files(self, paths: list[Path]) -> int:
        """Build the voiceprint from recordings of the owner (e.g. voice_check.py's)."""
        import wave
        added = 0
        for p in paths:
            try:
                with wave.open(str(p)) as w:
                    if w.getframerate() != RATE or w.getsampwidth() != 2 or w.getnchannels() != 1:
                        continue
                    samples = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
            except Exception:
                continue
            if speech_seconds(samples) < MIN_SPEECH:
                continue
            e = self._embed(samples)
            if e is not None:
                self._add(e, anchor=True)
                added += 1
        return added


def leave_one_out(embeddings: np.ndarray) -> np.ndarray:
    """For each sample: how well it matches a voiceprint made from all the other samples (the same score JARVIS
    gives a command). A sample far below the rest is a bad recording (noise, someone else, a cough)."""
    total = embeddings.sum(axis=0)
    out = []
    for e in embeddings:
        rest = total - e
        out.append(float(e @ (rest / np.linalg.norm(rest))))
    return np.array(out)


def save_profile(anchors: np.ndarray, adapted: np.ndarray | None = None):
    """Write a new voiceprint (the old one is kept as profile.old.npz)."""
    DIR.mkdir(parents=True, exist_ok=True)
    anchors = np.asarray(anchors, np.float32)[-ANCHORS:]
    adapted = np.zeros((0, anchors.shape[1]), np.float32) if adapted is None else np.asarray(adapted, np.float32)
    tmp = DIR / "profile.new.npz"
    with open(tmp, "wb") as f:
        np.savez(f, anchors=anchors, adapted=adapted)
    if PROFILE.exists():
        PROFILE.replace(DIR / "profile.old.npz")
    tmp.replace(PROFILE)


def voice_check_recordings() -> list[Path]:
    """The owner's own recordings from voice_check.py (commands and wake words, not the silent one)."""
    folder = DATA / "voice_check"
    return sorted(p for p in folder.glob("*.wav") if p.stem.startswith(("cmd", "wake")))
