"""Languages: talk to JARVIS in English, Tamil, Hindi and other Indian languages.

"Speak Tamil" / "Hindi mein baat karo" switches what JARVIS listens for, the voice it speaks with and the language
it answers in (remembered across restarts). Mixed speech (Tanglish, Hinglish) is fine. Any reply that contains
Tamil or Hindi script is spoken with a Tamil or Hindi voice automatically, even in English mode ("how do you say
thank you in Tamil?").
"""
from __future__ import annotations

import re

from settings import DATA, env, read_json, write_json

# name -> (speech recognition code, edge-tts voice, how the model should write)
LANGUAGES = {
    "english": ("", "", ""),
    "tamil": ("ta-IN", "ta-IN-ValluvarNeural", "Tamil, in Tamil script"),
    "hindi": ("hi-IN", "hi-IN-MadhurNeural", "Hindi, in Devanagari script"),
    "telugu": ("te-IN", "te-IN-MohanNeural", "Telugu, in Telugu script"),
    "malayalam": ("ml-IN", "ml-IN-MidhunNeural", "Malayalam, in Malayalam script"),
    "kannada": ("kn-IN", "kn-IN-GaganNeural", "Kannada, in Kannada script"),
    "marathi": ("mr-IN", "mr-IN-ManoharNeural", "Marathi, in Devanagari script"),
    "bengali": ("bn-IN", "bn-IN-BashkarNeural", "Bengali, in Bengali script"),
    "gujarati": ("gu-IN", "gu-IN-NiranjanNeural", "Gujarati, in Gujarati script"),
}
ALIASES = {"tamizh": "tamil", "thamizh": "tamil", "ta": "tamil", "hi": "hindi", "en": "english", "te": "telugu",
           "ml": "malayalam", "kn": "kannada", "mr": "marathi", "bn": "bengali", "bangla": "bengali", "gu": "gujarati"}

# Unicode blocks -> the voice that can read them
_SCRIPTS = [
    (re.compile("[஀-௿]"), "tamil"),
    (re.compile("[ఀ-౿]"), "telugu"),
    (re.compile("[ಀ-೿]"), "kannada"),
    (re.compile("[ഀ-ൿ]"), "malayalam"),
    (re.compile("[ঀ-৿]"), "bengali"),
    (re.compile("[઀-૿]"), "gujarati"),
    (re.compile("[ऀ-ॿ]"), "hindi"),
]
STATE = DATA / "language.json"
DEFAULT_STT = env("JARVIS_LANGUAGE", "en-IN")


def current() -> str:
    name = read_json(STATE, {}).get("language", "english")
    return name if name in LANGUAGES else "english"


def stt_code(name: str | None = None) -> str:
    return LANGUAGES[name or current()][0] or DEFAULT_STT


def resolve(language: str) -> str | None:
    key = language.strip().lower()
    key = ALIASES.get(key, key)
    if key in LANGUAGES:
        return key
    return next((n for n, (code, _, _) in LANGUAGES.items() if code and code.lower() == key), None)


def set_language(language: str) -> str:
    """Switch JARVIS's spoken language. Returns a note for the model."""
    import voice
    name = resolve(language)
    if not name:
        return f"I can't speak {language} yet. Available: {', '.join(n.title() for n in LANGUAGES)}."
    write_json(STATE, {"language": name})
    voice.LANGUAGE = stt_code(name)
    if name == "english":
        return "Switched back to English: listening for English and answering in English."
    return (f"Switched to {name.title()}: I now listen for {name.title()} (mixing in English is fine) and answer in "
            f"{name.title()} with a {name.title()} voice. Say 'speak English' to switch back.")


def reply_rule() -> str:
    name = current()
    if name == "english":
        return ""
    return (f"- The user has chosen {name.title()}: always reply in {LANGUAGES[name][2]}, simple and natural as "
            f"spoken; keep technical terms, app names and numbers in English where people would. The user may "
            f"mix {name.title()} and English.")


def voice_for(text: str, default: str) -> str:
    """The neural voice for a piece of text: its script decides (Tamil text gets a Tamil voice)."""
    for pattern, name in _SCRIPTS:
        if pattern.search(text):
            if name == "hindi" and current() == "marathi":
                return LANGUAGES["marathi"][1]
            return LANGUAGES[name][1]
    return default


def apply_saved():
    """At startup: listen in the language chosen last time."""
    import voice
    voice.LANGUAGE = stt_code()
