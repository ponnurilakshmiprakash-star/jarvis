"""Natural offline voice: a Piper neural voice (British male "alan" by default) run on this laptop.

Used whenever the online neural voice can't be (no internet), or always with JARVIS_TTS=piper. Much more natural
than the built-in Windows voice. The model (~63 MB) is downloaded once by setup.bat into data/piper from the Piper
project's voice library (huggingface.co/rhasspy/piper-voices).
"""
from __future__ import annotations

import re
import threading
import urllib.request
from pathlib import Path

from settings import DATA, env, log

VOICE = env("JARVIS_PIPER_VOICE", "en_GB-alan-medium")   # any voice from huggingface.co/rhasspy/piper-voices
SPEED = float(env("JARVIS_PIPER_SPEED", "1.0") or 1.0)    # >1 is faster
DIR = DATA / "piper"
URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/{lang}/{region}/{name}/{quality}/{voice}{ext}"
_voice = None
_lock = threading.Lock()


def _files() -> tuple[Path, Path]:
    return DIR / f"{VOICE}.onnx", DIR / f"{VOICE}.onnx.json"


def available() -> bool:
    try:
        import piper  # noqa: F401
    except ImportError:
        return False
    return all(p.exists() for p in _files())


def download() -> bool:
    """Fetch the voice model now (setup.bat), while there's internet."""
    if available():
        return True
    m = re.fullmatch(r"(([a-z]{2,3})_[A-Z]{2})-(\w+)-(x_low|low|medium|high)", VOICE)
    if not m:
        log.warning("offline voice: '%s' isn't a Piper voice name like en_GB-alan-medium", VOICE)
        return False
    region, lang, name, quality = m.groups()
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        for path, ext in zip(_files(), (".onnx", ".onnx.json")):
            if not path.exists():
                tmp = path.with_suffix(path.suffix + ".part")
                urllib.request.urlretrieve(URL.format(lang=lang, region=region, name=name, quality=quality,
                                                      voice=VOICE, ext=ext), tmp)
                tmp.replace(path)
        return available()
    except Exception as e:
        log.warning("couldn't download the offline voice: %s", e)
        return False


def _engine():
    global _voice
    if _voice is None:
        from piper import PiperVoice
        model, config = _files()
        _voice = PiperVoice.load(model, config_path=config)
        log.info("offline voice ready (%s)", VOICE)
    return _voice


def prewarm():
    if available():
        threading.Thread(target=lambda: synth("Ready."), name="piper-load", daemon=True).start()


def suits(text: str) -> bool:
    """The voice is English: other scripts (Tamil, Hindi...) go to another voice."""
    letters = re.findall(r"[^\W\d_]", text)
    return bool(letters) and sum(1 for c in letters if ord(c) < 0x250) / len(letters) > 0.8


def synth(text: str, speed: float | None = None) -> tuple[bytes, int]:
    """16-bit mono PCM and its sample rate. speed: >1 is faster (default JARVIS_PIPER_SPEED)."""
    from piper import SynthesisConfig
    with _lock:
        voice = _engine()
        scale = 1.0 / max(0.5, speed or SPEED)
        chunks = list(voice.synthesize(text, syn_config=SynthesisConfig(length_scale=scale)))
    rate = chunks[0].sample_rate if chunks else voice.config.sample_rate
    return b"".join(c.audio_int16_bytes for c in chunks), int(rate)
