"""Live interpreter: JARVIS listens continuously and says everything it hears in the other language, out loud, both
ways (English <-> Tamil, Hindi <-> English, Tamil <-> French...), for talking with someone who doesn't share a
language. The language of each sentence is detected automatically (Groq Whisper, or Whisper on this laptop
offline), translated by the AI, and spoken with a native voice. "Stop interpreting" (or Esc) ends it.
"""
from __future__ import annotations

import re
import time

import numpy as np

from settings import env, log

# name -> (Whisper language code, edge-tts voice ("" = JARVIS's own), how the AI should write it)
LANGS = {
    "english": ("en", "", "English"),
    "tamil": ("ta", "ta-IN-ValluvarNeural", "Tamil, in Tamil script"),
    "hindi": ("hi", "hi-IN-MadhurNeural", "Hindi, in Devanagari script"),
    "telugu": ("te", "te-IN-MohanNeural", "Telugu, in Telugu script"),
    "malayalam": ("ml", "ml-IN-MidhunNeural", "Malayalam, in Malayalam script"),
    "kannada": ("kn", "kn-IN-GaganNeural", "Kannada, in Kannada script"),
    "marathi": ("mr", "mr-IN-ManoharNeural", "Marathi, in Devanagari script"),
    "bengali": ("bn", "bn-IN-BashkarNeural", "Bengali, in Bengali script"),
    "gujarati": ("gu", "gu-IN-NiranjanNeural", "Gujarati, in Gujarati script"),
    "urdu": ("ur", "ur-IN-SalmanNeural", "Urdu, in Urdu script"),
    "french": ("fr", "fr-FR-HenriNeural", "French"),
    "spanish": ("es", "es-ES-AlvaroNeural", "Spanish"),
    "german": ("de", "de-DE-ConradNeural", "German"),
    "italian": ("it", "it-IT-DiegoNeural", "Italian"),
    "portuguese": ("pt", "pt-BR-AntonioNeural", "Portuguese"),
    "russian": ("ru", "ru-RU-DmitryNeural", "Russian, in Cyrillic"),
    "arabic": ("ar", "ar-SA-HamedNeural", "Arabic, in Arabic script"),
    "japanese": ("ja", "ja-JP-KeitaNeural", "Japanese"),
    "korean": ("ko", "ko-KR-InJoonNeural", "Korean, in Hangul"),
    "chinese": ("zh", "zh-CN-YunxiNeural", "Simplified Chinese"),
}
ALIASES = {"tamizh": "tamil", "thamizh": "tamil", "mandarin": "chinese", "bangla": "bengali", "farsi": None}
STOP = re.compile(r"^\W*(?:(?:hey\s+)?jarvis\W*)?(?:stop|end|exit|quit|cancel|finish)\W*"
                  r"(?:the\s+)?(?:interpret\w*|translat\w*|interpreter)?\W*(?:now|please|jarvis)?\W*$", re.I)
IDLE_MINUTES = float(env("JARVIS_INTERPRETER_IDLE_MINUTES", "10"))


def resolve(name: str) -> str | None:
    key = (name or "").strip().lower()
    key = ALIASES.get(key, key) or ""
    if key in LANGS:
        return key
    return next((n for n, v in LANGS.items() if v[0] == key), None)


class Interpreter:
    def __init__(self):
        self.active = False
        self.pair: tuple[str, str] = ("english", "tamil")
        self.last_heard = 0.0
        self.count = 0
        self._groq_client = None

    # ----- control -----
    def start(self, languages: list[str] | str | None = None) -> str:
        if isinstance(languages, str):
            languages = [x for x in re.split(r"[,/&]|\band\b|\bto\b", languages) if x.strip()]
        names = [resolve(x) for x in (languages or [])]
        unknown = [x for x, n in zip(languages or [], names) if not n]
        if unknown:
            return (f"I can't interpret {', '.join(unknown)}. Languages: {', '.join(n.title() for n in LANGS)}.")
        names = list(dict.fromkeys(n for n in names if n))
        if len(names) == 1:
            names = ["english", names[0]] if names[0] != "english" else ["english", "tamil"]
        if len(names) < 2:
            names = ["english", "tamil"]
        self.pair = (names[0], names[1])
        self.active = True
        self.last_heard = time.time()
        self.count = 0
        a, b = (n.title() for n in self.pair)
        return (f"Interpreter on: {a} ⇄ {b}. Tell the user, in one short sentence, to speak naturally a sentence "
                f"at a time and you'll say it in the other language; 'stop interpreting' ends it.")

    def stop(self) -> str:
        was = self.active
        self.active = False
        return (f"Interpreter off after {self.count} translation{'s' * (self.count != 1)}." if was
                else "The interpreter isn't on.")

    def status(self) -> str:
        if not self.active:
            return "The interpreter is off."
        return f"Interpreting {self.pair[0].title()} ⇄ {self.pair[1].title()} ({self.count} so far)."

    def idle(self) -> bool:
        return self.active and time.time() - self.last_heard > IDLE_MINUTES * 60

    # ----- hearing -----
    def transcribe(self, audio: bytes) -> str | None:
        """For voice.TRANSCRIBERS['interpret']: '<language>|<text>' with the language detected."""
        try:
            lang, text = self._detect(audio)
        except Exception as e:
            log.warning("interpreter: speech recognition failed: %s", e)
            return None
        return f"{lang}|{text}" if text else None

    def _detect(self, audio: bytes) -> tuple[str, str]:
        import voice
        if env("GROQ_API_KEY") and not voice.IS_OFFLINE():
            return self._groq(audio)
        return self._local(audio)

    def _groq(self, audio: bytes) -> tuple[str, str]:
        import io
        import wave

        import recorder
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(audio)
        if self._groq_client is None:
            self._groq_client = self._client()
        client = self._groq_client

        def ask(language: str | None):
            kw = {"language": language} if language else {}
            r = client.audio.transcriptions.create(model=env("JARVIS_WHISPER_MODEL", "whisper-large-v3-turbo"),
                                                   file=("speech.wav", buf.getvalue()), temperature=0,
                                                   response_format="verbose_json", **kw)
            segs = [s if isinstance(s, dict) else getattr(s, "__dict__", {}) for s in (r.segments or [])]
            prob = min((float(s.get("no_speech_prob") or 0) for s in segs), default=0.0)
            logp = sum(float(s.get("avg_logprob") or -1) for s in segs) / len(segs) if segs else -9.0
            return (getattr(r, "language", "") or "").lower(), (r.text or "").strip(), prob, logp

        lang, text, prob, _ = ask(None)
        if prob > 0.6 or text.lower().strip(" .!,") in recorder.JUNK:
            return "", ""
        name = resolve(lang) or lang
        if name not in self.pair:  # detected something else (accents confuse it): decide between the two
            tries = [(ask(LANGS[n][0]), n) for n in self.pair]
            (_, text, _, _), name = max(tries, key=lambda t: t[0][3])
        return name, text

    @staticmethod
    def _client():
        from openai import OpenAI
        return OpenAI(api_key=env("GROQ_API_KEY"), base_url="https://api.groq.com/openai/v1", timeout=30,
                      max_retries=1)

    def _local(self, audio: bytes) -> tuple[str, str]:
        import voice
        if not voice.offline_stt_available():
            raise RuntimeError("offline speech recognition isn't installed")
        samples = np.frombuffer(audio, np.int16).astype(np.float32) / 32768.0
        with voice._local_stt_lock:
            model = voice._local_model()
            try:
                found = model.detect_language(samples)  # (language, probability, [(language, probability)...])
                ranked = sorted(found[2] if len(found) > 2 else [found[:2]], key=lambda cp: -cp[1])
            except Exception:
                ranked = []
            codes = {LANGS[n][0]: n for n in self.pair}
            pick = next((codes[c] for c, _ in ranked if c in codes), self.pair[0])
            segments, _ = model.transcribe(samples, language=LANGS[pick][0], beam_size=1, temperature=0,
                                           condition_on_previous_text=False, without_timestamps=True)
            segments = list(segments)
        if segments and min(s.no_speech_prob for s in segments) > 0.6:
            return "", ""
        return pick, " ".join(s.text.strip() for s in segments).strip()

    # ----- translating -----
    def translate(self, heard: str) -> tuple[str, str, str, str] | None:
        """heard = '<language>|<text>' -> (from, to, text, translation); None to ignore it."""
        import brain
        lang, _, text = heard.partition("|")
        if not text.strip():
            return None
        self.last_heard = time.time()
        src = lang if lang in self.pair else self.pair[0]
        dst = self.pair[1] if src == self.pair[0] else self.pair[0]
        prompt = (f"You are a live interpreter between {src.title()} and {dst.title()} speakers. Translate what was "
                  f"just said from {src.title()} into natural spoken {LANGS[dst][2]}, keeping the meaning, tone and "
                  "politeness; statements stay statements and questions stay questions. Keep names and numbers as "
                  "they are. It was transcribed automatically, so fix obvious mishearings. "
                  f"Reply with only the {dst.title()} translation, nothing else.\n\nSaid: {text}")
        translation = brain.complete(prompt, max_tokens=600, timeout=30).strip().strip('"')
        self.count += 1
        return src, dst, text, translation

    def voice_for(self, language: str) -> str | None:
        return LANGS.get(language, ("", "", ""))[1] or None


INTERPRETER = Interpreter()
