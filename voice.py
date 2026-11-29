"""JARVIS's ears and voice.

Ears:   one always-open microphone stream (16 kHz). An offline wake-word model (openWakeWord "hey jarvis")
        listens locally; nothing leaves the laptop until you say the wake word. Then Silero VAD records until
        you stop talking and Google speech recognition turns it into text.
        Fallback when openWakeWord isn't available: each spoken phrase is transcribed and checked for "Jarvis".
Voice:  Microsoft neural voices through edge-tts (natural, British "Ryan" by default), sentence by sentence so it
        starts talking quickly and can be interrupted. Falls back to the built-in Windows SAPI voice offline.
"""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import ctypes
import difflib
import math
import os
import queue
import re
import struct
import threading
import time
import uuid
import wave
from typing import Callable

import numpy as np

from settings import DATA, env, log

LANGUAGE = env("JARVIS_LANGUAGE", "en-IN")         # speech-recognition language/accent
VOICE = env("JARVIS_VOICE", "en-GB-RyanNeural")     # any edge-tts voice, e.g. en-US-GuyNeural, en-IN-PrabhatNeural
VOICE_RATE = env("JARVIS_VOICE_RATE", "+8%")
VOICE_PITCH = env("JARVIS_VOICE_PITCH", "+0Hz")    # e.g. -3Hz for a slightly deeper voice
VOICE_EFFECT = env("JARVIS_VOICE_EFFECT", "off").lower() in ("1", "on", "yes", "true")  # the subtle "AI" colour
SOUNDS = env("JARVIS_SOUNDS", "on").lower() not in ("0", "off", "no", "false")       # HUD sounds
TTS_ENGINE = env("JARVIS_TTS", "edge").lower()       # edge (online neural, Piper offline) | piper | sapi
WAKE_SENSITIVITY = float(env("JARVIS_WAKE_SENSITIVITY", "0.4"))  # lower = triggers more easily
MIC_INDEX = env("JARVIS_MIC_INDEX")
# A near-miss wake score at or above this is double-checked with speech recognition (catches accents and a plain
# "Jarvis, ..." without the "hey"). 0 turns the double-check off.
SOFT_WAKE = float(env("JARVIS_SOFT_WAKE", "0.05"))
# Who does that double-check: "local" (default) = the offline Whisper model on this laptop, so room talk that only
# sounds a bit like "Jarvis" never leaves the laptop (~94% of near-misses are just talk); a fairly confident score
# (0.2+) the local model rejects still gets a second opinion online. "cloud" = online speech recognition first.
WAKE_CHECK = env("JARVIS_WAKE_CHECK", "local").lower()
# Talk over JARVIS to interrupt it: your voice must be clearly louder than its own voice coming back from the
# speakers. Raise JARVIS_BARGE_LEVEL if it interrupts itself, lower it if it ignores you. 0 turns it off.
BARGE_LEVEL = float(env("JARVIS_BARGE_LEVEL", "2500"))
BARGE_RATIO = 2.5
# With the neural or Piper voice JARVIS knows how loud the audio it is playing is, and learns how much of it comes
# back into the mic, so a normal speaking voice is enough to talk over it. The quietest speech that counts, and how
# much louder than JARVIS's own voice (as the mic hears it) yours must be:
BARGE_MIN = float(env("JARVIS_BARGE_MIN", "600"))
BARGE_OVER = float(env("JARVIS_BARGE_OVER", "2.0"))
SENTENCE_GAP = 0.25  # a short breath between sentences: JARVIS listens in it, so the owner can cut in easily
_OUT_LEVELS: collections.deque = collections.deque(maxlen=400)  # (time, loudness) of audio JARVIS just played


def _note_out(chunk: bytes):
    """Remember how loud the audio JARVIS is handing to the speakers is (empty = silence)."""
    level = 0.0
    if len(chunk) >= 2:
        a = np.frombuffer(chunk[:len(chunk) // 2 * 2], dtype=np.int16).astype(np.float32)
        level = float(np.sqrt(np.mean(a * a)))
    _OUT_LEVELS.append((time.time(), level))


def _out_levels() -> tuple[np.ndarray, np.ndarray] | None:
    """(times, loudness) of what JARVIS played lately; None when it is playing by a route it can't measure (the
    Windows voice, an MP3 file)."""
    if not _OUT_LEVELS or time.time() - _OUT_LEVELS[-1][0] > 3.0:
        return None
    a = np.array(_OUT_LEVELS, dtype=np.float64)
    return a[:, 0], a[:, 1]


class _EchoModel:
    """How loud JARVIS's own voice should be on the mic right now, from what it played over the last moment (the
    sound takes about 0.1-0.3 s to come back through the speakers, the room and the mic), and how much of it comes
    back (learnt while only JARVIS is talking)."""

    def __init__(self):
        self.ratios: collections.deque = collections.deque(maxlen=300)  # mic level / expected, JARVIS alone

    @staticmethod
    def _peak(ts: np.ndarray, lv: np.ndarray, a: float, b: float) -> float:
        i = max(0, int(np.searchsorted(ts, a, "left")) - 1)  # (the chunk that started just before is still playing)
        j = int(np.searchsorted(ts, b, "right"))
        return float(lv[i:j].max()) if j > i else 0.0

    @staticmethod
    def expected(t: float, levels) -> float:
        ts, lv = levels
        return max(_EchoModel._peak(ts, lv, t - 0.4, t),               # what is coming back now
                   0.3 * _EchoModel._peak(ts, lv, t - 0.65, t - 0.4))  # and a late echo of just before

    def learn(self, rms: float, expected: float):
        if expected > 300:
            self.ratios.append(rms / expected)

    @staticmethod
    def silent_for(t: float, levels) -> float:
        """Seconds since JARVIS last played anything audible."""
        ts, lv = levels
        loud = np.nonzero(lv >= 150)[0]
        return t - float(ts[loud[-1]]) if loud.size else 99.0


# End of a spoken command (80 ms frames of quiet): start recognising early, answer as soon as the words look
# finished, and give an unfinished-sounding sentence ("open ...", "remind me to ...") more time.
GUESS_SILENCE, END_SILENCE, MAX_SILENCE = 6, 15, 25
_DANGLING = set("""a an the to and or but of in on at for with from by about into onto my your his her their our
this these those some any open play close launch start search find show tell set turn put make create write type
send call remind give get check what's whats what how where when who which why is are was were can could would will
should please um uh so then also like me i i'm let's jarvis than as if because""".split())


def looks_complete(text: str | None) -> bool:
    words = re.findall(r"[a-z']+", (text or "").lower())
    return bool(words) and words[-1] not in _DANGLING

_NAMES = r"jarvis|jervis|jarves|charvis|javis|jaarvis|jarviz|jarwis|jarvi"
# One or more wake phrases at the start ("Hey Jarvis", "Jarvis Jarvis", "ok jarvis, ...").
WAKE_PREFIX = re.compile(rf"^(?:\W*(?:(?:hey|hi|ok|okay|hello|yo)[\s,]+)?(?:{_NAMES}|travis|service)\b[\s,.!?:-]*)+",
                         re.I)
WAKE_ANYWHERE = re.compile(rf"\b({_NAMES})\b", re.I)
GREETINGS = {"", "hey", "hi", "ok", "okay", "hello", "yo", "oh"}

RATE = 16000
FRAME = 1280  # 80 ms

# What JARVIS said and when ({"start", "end" (None while speaking), "text"}), to recognise its own voice coming back
# through the microphone when it is mistaken for someone talking over it.
_SAID: collections.deque = collections.deque(maxlen=12)


def _echo_words(text: str) -> list[str]:
    """Words for echo matching. Numbers stand apart from letters, so the "7:19 PM" JARVIS said and the "7.19pm" the
    recogniser wrote down are the same words."""
    return re.findall(r"[a-z']+|[0-9]+", (text or "").lower().replace("\u2019", "'"))


def own_echo(heard: str, window: tuple[float, float]) -> bool:
    """The heard words are what JARVIS itself was saying while this was being recorded (window = start, end)."""
    words = _echo_words(heard)
    if len(words) < 2:  # one word ("stop", "yes") is never treated as an echo
        return False
    start, end = window
    for entry in list(_SAID):
        if entry["start"] > end or (entry["end"] is not None and entry["end"] < start - 0.5):
            continue  # JARVIS wasn't speaking while this was recorded
        said = _echo_words(entry["text"])
        m = difflib.SequenceMatcher(None, words, said, autojunk=False)
        longest = m.find_longest_match(0, len(words), 0, len(said)).size
        matched = sum(b.size for b in m.get_matching_blocks())
        if longest >= max(2, math.ceil(0.7 * len(words))) or (len(words) >= 3 and matched >= 0.85 * len(words)):
            return True
    return False

try:
    import miniaudio  # plays the neural voice while it is still downloading
except Exception:
    miniaudio = None

try:
    import pyaudio
    import speech_recognition as sr
    MIC_OK = True
except Exception:  # PyAudio / SpeechRecognition missing
    MIC_OK = False

# ---------- voice style chosen by voice ("use the Thomas voice", "turn on the voice effect") ----------
STYLE_FILE = DATA / "voice_style.json"
# Voices that suit JARVIS (all free Microsoft neural voices), with a short description for "which voices are there?"
VOICES = {
    "ryan": ("en-GB-RyanNeural", "British, warm and composed (the default)"),
    "thomas": ("en-GB-ThomasNeural", "British, crisper and more formal"),
    "connor": ("en-IE-ConnorNeural", "Irish, soft and friendly"),
    "christopher": ("en-US-ChristopherNeural", "American, deep and authoritative"),
    "andrew": ("en-US-AndrewNeural", "American, warm and confident"),
    "william": ("en-AU-WilliamMultilingualNeural", "Australian, relaxed"),
}


def _load_style():
    global VOICE, VOICE_RATE, VOICE_PITCH, VOICE_EFFECT, SOUNDS
    try:
        import json
        st = json.loads(STYLE_FILE.read_text(encoding="utf-8")) if STYLE_FILE.exists() else {}
    except Exception:
        st = {}
    VOICE = st.get("voice") or VOICE
    VOICE_RATE = st.get("rate") or VOICE_RATE
    VOICE_PITCH = st.get("pitch") or VOICE_PITCH
    VOICE_EFFECT = bool(st.get("effect", VOICE_EFFECT))
    SOUNDS = bool(st.get("sounds", SOUNDS))


def set_style(**changes) -> dict:
    """Save and apply voice / rate / pitch / effect / sounds (only the ones given)."""
    import json
    try:
        st = json.loads(STYLE_FILE.read_text(encoding="utf-8")) if STYLE_FILE.exists() else {}
    except Exception:
        st = {}
    st.update({k: v for k, v in changes.items() if v is not None})
    STYLE_FILE.write_text(json.dumps(st, indent=1), encoding="utf-8")
    _load_style()
    return style()


def style() -> dict:
    name = next((k for k, (v, _) in VOICES.items() if v == VOICE), VOICE)
    return {"voice": name, "rate": VOICE_RATE, "pitch": VOICE_PITCH, "effect": VOICE_EFFECT, "sounds": SOUNDS}


def sound(kind: str):
    """A HUD sound: startup, listen, done or error (unless sounds are turned off)."""
    if SOUNDS:
        import voice_fx
        voice_fx.play(kind)


ULTRON_PITCH = 0.86  # Ultron's audio plays at 86% speed: about 2.6 semitones deeper...
ULTRON_SPEED = 1.12  # ...and Piper speaks 12% faster, so his pace stays close to normal


def _ultron() -> bool:
    import persona
    return persona.is_ultron()


def _ultron_fx(rate: int):
    try:
        import voice_fx
        return voice_fx.UltronFX(rate)
    except Exception as e:
        log.info("Ultron's voice effect unavailable (%s)", e)
        return None


def _fx(rate: int):
    if not VOICE_EFFECT:
        return None
    try:
        import voice_fx
        return voice_fx.VoiceFX(rate)
    except Exception as e:
        log.info("voice effect unavailable (%s)", e)
        return None


_load_style()

TTS_DIR = DATA / "tts"
TTS_DIR.mkdir(exist_ok=True)
for _old in TTS_DIR.glob("*"):
    try:
        _old.unlink()
    except OSError:
        pass


def strip_wake(text: str) -> str:
    return WAKE_PREFIX.sub("", text or "", count=1).strip()


def command_after_name(text: str | None) -> str | None:
    """Text from a double-checked wake phrase -> the command ("" = just the name), or None if the user was only
    mentioning JARVIS mid-sentence ("I told Jarvis yesterday...") rather than talking to it."""
    match = WAKE_ANYWHERE.search(text or "")
    if not match:
        return None
    before = text[:match.start()].strip(" ,.!?")
    after = strip_wake(text[match.start():])
    if before.lower() in GREETINGS:          # "Jarvis, open Notepad" / "hey Jarvis"
        return after
    if not WAKE_ANYWHERE.sub("", after).strip(" ,.!?"):  # "what's the time, Jarvis"
        return before
    return None


# ======================================================================================================
# Ears
# ======================================================================================================
class Ears:
    def __init__(self, on_wake: Callable[[], None], on_heard: Callable[[str | None, str], None],
                 on_error: Callable[[str], None], is_speaking: Callable[[], bool],
                 on_barge: Callable[[], None] = lambda: None):
        self.on_wake = on_wake
        self.on_barge = on_barge          # the user started talking over JARVIS
        self.on_heard = on_heard          # (text or None, tag, speaker: "owner" | "guest" | "unsure" | None)
        self.on_error = on_error
        self.is_speaking = is_speaking
        self.wake_enabled = False
        self.level = 0.0                  # 0..1 mic loudness, for the HUD
        self.mode = "off"                 # off | wake | record
        self.engine = "loading"           # openwakeword | speech | loading | none
        self._req: tuple[float, str, int] | None = None   # (timeout, tag, frames of pre-roll to include)
        self._kick = threading.Event()
        self._lock = threading.Lock()
        self._rec: dict | None = None
        self._oww = None
        self._vad = None
        self._noise = 300.0
        self._phrase: list[bytes] = []    # fallback wake detection
        self._phrase_silence = 0
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=25)  # last 2 s
        self._cand: dict | None = None    # a near-miss wake phrase being collected for double-checking
        self._count = 0                   # frames processed (to know how much pre-roll a late request needs)
        self._carry = ""                  # start of a command heard with the wake word ("Jarvis, open ...")
        self._echo = 400.0                # loudness of JARVIS's own voice on the mic while it speaks
        self._barge = 0                   # consecutive frames of the user talking over JARVIS
        self._was_speaking = False
        self._model = _EchoModel()       # JARVIS's own voice as the mic hears it
        self._floors: collections.deque = collections.deque(maxlen=60)  # mic level while JARVIS is quiet
        self._echo_gone = False           # in a pause, its own voice has died away on the mic
        self._near = 0.0                  # loudest other sound while JARVIS spoke, in multiples of its echo
        if MIC_OK:
            threading.Thread(target=self._run, name="ears", daemon=True).start()
        else:
            self.engine = "none"

    # ---------- control (any thread) ----------
    def set_wake(self, on: bool):
        self.wake_enabled = on
        self._kick.set()

    def listen_now(self, timeout: float = 7.0, tag: str = "command", since: int | None = None):
        """Record one utterance right away (push-to-talk, follow-up questions, yes/no confirmations).
        `since` (a frame count) also keeps the audio heard after that point, so nothing said meanwhile is lost."""
        preroll = 0 if since is None else max(0, min(25, self._count - since))
        with self._lock:
            self._req = (timeout, tag, preroll)
        self._kick.set()

    def cancel(self):
        with self._lock:
            self._req = None
            if self._rec:
                self._rec["cancel"] = True

    @property
    def listening(self) -> bool:
        return self.mode == "record"

    @property
    def recording_tag(self) -> str | None:
        rec = self._rec
        return rec["tag"] if rec else None

    # ---------- audio thread ----------
    def _load_models(self):
        try:
            import openwakeword
            import openwakeword.utils
            from openwakeword.model import Model
            from openwakeword.vad import VAD
            models = (openwakeword.MODELS["hey_jarvis"]["model_path"].replace(".tflite", ".onnx"),
                      openwakeword.VAD_MODELS["silero_vad"]["model_path"])
            if not all(os.path.exists(m) for m in models):
                openwakeword.utils.download_models(["hey_jarvis_v0.1"])
            self._oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
            self._vad = VAD()
            self.engine = "openwakeword"
        except Exception as e:
            log.warning("openWakeWord unavailable, using speech-based wake word: %s", e)
            self._oww = None
            self.engine = "speech"
            try:
                from openwakeword.vad import VAD
                self._vad = VAD()
            except Exception:
                self._vad = None

    def _run(self):
        self._load_models()
        if SOFT_WAKE and local_wake_check():  # near-miss wake checks run on this laptop: have the model ready
            threading.Thread(target=lambda: _local_whisper(None), name="stt-load", daemon=True).start()
        pa = pyaudio.PyAudio()
        stream = None
        failures = 0
        while True:
            with self._lock:
                need = self.wake_enabled or self._req is not None or self._rec is not None
            if not need:
                if stream is not None:
                    stream.stop_stream()
                    stream.close()
                    stream = None
                self.mode, self.level = "off", 0.0
                self._kick.wait()
                self._kick.clear()
                continue
            if stream is None:
                try:
                    kwargs = {"input_device_index": int(MIC_INDEX)} if MIC_INDEX.isdigit() else {}
                    stream = pa.open(format=pyaudio.paInt16, channels=1, rate=RATE, input=True,
                                     frames_per_buffer=FRAME, **kwargs)
                    failures = 0
                    self.mode = "wake"
                    if self._oww:
                        self._oww.reset()
                except Exception as e:
                    failures += 1
                    if failures == 1:
                        self.on_error(f"I can't open the microphone ({e}). I'll keep trying.")
                    log.warning("mic open failed: %s", e)
                    with self._lock:
                        if self._req:
                            self._req = None
                            self.on_heard(None, "error", None)
                    self._kick.wait(10)
                    self._kick.clear()
                    continue
            try:
                data = stream.read(FRAME, exception_on_overflow=False)
            except Exception as e:
                log.warning("mic read failed: %s", e)
                try:
                    stream.close()
                except Exception:
                    pass
                stream = None
                time.sleep(1)
                continue
            try:
                self._process(data)
            except Exception:
                log.exception("audio processing error")

    def _process(self, data: bytes):
        self._count += 1
        samples = np.frombuffer(data, dtype=np.int16)
        rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) if samples.size else 0.0
        self.level = min(1.0, rms / 4000)

        with self._lock:
            req, self._req = self._req, None
        if req:
            self._cand = None
            self._start_record(timeout=req[0], tag=req[1], preroll=req[2])

        if self._rec is not None:
            self._record_step(data, samples, rms)
            return

        self.mode = "wake"
        speaking = self.is_speaking()
        if not speaking:
            self._floors.append(rms)  # (the room's quiet level, for telling when JARVIS's echo has gone)
        if not self.wake_enabled:
            return
        if self._barge_step(data, samples, rms, speaking):
            return
        if self._oww is not None:
            score = float(self._oww.predict(samples)["hey_jarvis"])
            threshold = min(0.95, WAKE_SENSITIVITY + (0.1 if speaking else 0.0))
            if score >= threshold:
                log.info("wake word (score %.2f)", score)
                self._cand = None
                self._oww.reset()
                self.on_wake()
                self._start_record(timeout=6.0, tag="command", preroll=3)
                return
            if self._cand is not None:
                self._cand_step(data, samples, rms, score)
            elif SOFT_WAKE and score >= SOFT_WAKE and not speaking:
                if self._vad is not None:
                    self._vad.reset_states()
                self._cand = {"frames": list(self._preroll)[-20:] + [data], "quiet": 0, "best": score}
            self._preroll.append(data)
            return
        # Fallback: transcribe each phrase and look for the name.
        if speaking:
            self._phrase, self._phrase_silence = [], 0
            return
        if self._is_speech(samples, rms):
            self._phrase.append(data)
            self._phrase_silence = 0
        elif self._phrase:
            self._phrase.append(data)
            self._phrase_silence += 1
            if self._phrase_silence >= 8 or len(self._phrase) > 150:
                audio, self._phrase, self._phrase_silence = b"".join(self._phrase), [], 0
                if len(audio) > FRAME * 2 * 5:
                    threading.Thread(target=self._fallback_wake, args=(audio,), daemon=True).start()
        else:
            self._noise = 0.95 * self._noise + 0.05 * max(rms, 50)

    def _barge_step(self, data: bytes, samples: np.ndarray, rms: float, speaking: bool) -> bool:
        """While JARVIS speaks: if the user talks over it, stop it and record what they're saying. JARVIS compares
        what the mic hears with what it is playing, so talking normally is enough (no need to shout over it)."""
        if not speaking or not BARGE_LEVEL:
            if self._was_speaking and self._near >= 1.4:  # for tuning: a sound that nearly counted (levels only)
                log.info("talk-over check: loudest other sound %.1fx JARVIS's own voice (%.1fx needed)",
                         self._near, BARGE_OVER)
            self._was_speaking, self._near = False, 0.0
            return False
        if not self._was_speaking:  # JARVIS just started talking: learn how loud its own voice is
            self._was_speaking, self._echo, self._barge, self._near = True, 400.0, 0, 0.0
            self._echo_gone = False
        levels, now, over = _out_levels(), time.time(), 0.0
        model = self._model
        expected = model.expected(now, levels) if levels is not None else 0.0
        measured = levels is not None and len(model.ratios) >= 25
        silent = _EchoModel.silent_for(now, levels) if levels is not None else 0.0
        if silent < 0.1:  # it's playing sound: its echo is (or will be) on the mic
            self._echo_gone = False
        elif not self._echo_gone:  # a pause: its echo has gone once the mic drops to the room's quiet level
            floor = float(np.percentile(self._floors, 20)) if len(self._floors) >= 10 else 200.0
            self._echo_gone = rms < max(300.0, 2.0 * floor) or silent >= 0.45
        pause = self._echo_gone
        if pause:  # between its sentences, with its own voice gone from the mic: any clear speech is the owner
            over = 3.0 * BARGE_OVER if rms > BARGE_MIN else 0.0
            loud = rms > BARGE_MIN
            measured = True
        elif measured:
            echo = float(np.percentile(model.ratios, 95)) * expected  # its own voice on the mic right now
            over = rms / max(echo, 1.0)
            loud = rms > BARGE_MIN and over > BARGE_OVER
            if rms > BARGE_MIN:
                self._near = max(self._near, min(over, 99.0))
        else:  # playing by a route it can't measure (or still learning its echo): the older, stricter rule
            loud = rms > max(BARGE_LEVEL, BARGE_RATIO * self._echo)
        if levels is not None and not pause and (not measured or (over < 1.2 and self._barge == 0)):
            model.learn(rms, expected)  # (once it knows its echo: only while nobody seems to be talking over it)
        if loud and self._is_speech(samples, rms):
            # clearer speech counts more; in a pause with its echo gone, one clear moment of speech is enough
            self._barge += 4.0 if pause else min(over / BARGE_OVER, 3.0) if measured else 1
        else:
            self._barge = max(0.0, self._barge - 0.5)  # tolerate dips mid-word and JARVIS's own loud syllables
            if not loud:
                self._echo = max(self._echo * 0.97, rms)  # follows the level of JARVIS's own voice
        if self._barge < (4 if measured else 3):  # ~0.3 s of clear speech
            return False
        log.info("barge-in (level %.0f, JARVIS's own voice %.0f%s)", rms, self._echo,
                 f", {over:.1f}x its echo" if measured else "")
        self._was_speaking, self._barge, self._cand, self._near = False, 0, None, 0.0
        self.on_barge()
        # tag "barge": the app checks it was meant for JARVIS (the owner's voice, the name or "stop") before acting
        self._start_record(timeout=6.0, tag="barge", preroll=5)
        self._rec["frames"].append(data)
        self._rec["speech"] = 3
        if self._oww is not None:
            self._oww.reset()
        return True

    def _cand_step(self, data: bytes, samples: np.ndarray, rms: float, score: float):
        c = self._cand
        c["frames"].append(data)
        c["best"] = max(c["best"], score)
        c["quiet"] = 0 if self._is_speech(samples, rms) else c["quiet"] + 1
        if c["quiet"] >= GUESS_SILENCE or len(c["frames"]) > 100:  # ~0.5 s of quiet after the phrase, or 8 s max
            self._cand = None
            threading.Thread(target=self._verify_wake, args=(b"".join(c["frames"]), c["best"], self._count),
                             name="wake-check", daemon=True).start()

    def _verify_wake(self, audio: bytes, best: float, ended: int):
        """Near-miss wake score: ask speech recognition whether the name was really said."""
        local = local_wake_check()
        text = _local_whisper(audio) if local else transcribe(audio)
        command = command_after_name(text)
        if command is None and best >= 0.2 and not IS_OFFLINE():
            # a fairly confident score: get a second opinion online ("Tejas" -> "Hey Jarvis")
            second = transcribe(audio) if local else \
                _whisper_or_none(audio) if env("JARVIS_STT", "auto").lower() == "auto" else None
            if second and second != text:
                text, command = f"{text} / {second}", command_after_name(second)
        if command is None:
            log.info("near-miss wake (score %.2f) ignored: %r", best, text)
            return
        log.info("wake word confirmed by speech recognition (score %.2f): %r", best, text)
        self.on_wake()
        if command and looks_complete(command):
            self.on_heard(command, "command", _speaker(audio))
        else:  # just the name, or "Jarvis, open ...": keep listening, keeping anything said while we checked
            self._carry = command
            self.listen_now(6.0, "command", since=ended)

    def _fallback_wake(self, audio: bytes):
        command = command_after_name(transcribe(audio))
        if command is None:
            return
        self.on_wake()
        if command:
            self.on_heard(command, "command", _speaker(audio))
        else:
            self.listen_now(6.0, "command")

    def _is_speech(self, samples: np.ndarray, rms: float) -> bool:
        if self._vad is not None:
            try:
                return float(self._vad.predict(samples, frame_size=640)) >= 0.5
            except Exception:
                pass
        return rms > max(self._noise * 3, 450)

    def _start_record(self, timeout: float, tag: str, preroll: int):
        if self._vad is not None:
            self._vad.reset_states()
        frames = list(self._preroll)[-preroll:] if preroll else []
        self._preroll.clear()
        self._rec = {"tag": tag, "frames": frames, "t0": time.time(), "timeout": timeout, "speech": 0,
                     "silence": 0, "cancel": False, "guess": None, "preroll_frames": tuple(frames)}
        self.mode = "record"

    def _record_step(self, data: bytes, samples: np.ndarray, rms: float):
        rec = self._rec
        rec["frames"].append(data)
        if rec["cancel"]:
            self._finish(None)
            return
        if self._is_speech(samples, rms):
            rec["speech"] += 1
            rec["silence"] = 0
            rec["guess"] = None  # still talking: an early guess is out of date
        else:
            rec["silence"] += 1
            if not rec["speech"]:
                rec["frames"] = rec["frames"][-4:]  # keep a little pre-roll only
        elapsed = time.time() - rec["t0"]
        if not rec["speech"]:
            if elapsed > rec["timeout"]:
                self._finish(None)
            return
        if elapsed > 20:
            self._finish(b"".join(rec["frames"]))
            return
        if rec["speech"] < 3:
            return
        guess = rec["guess"]
        if guess is None and rec["silence"] >= GUESS_SILENCE:  # a short pause: start recognising right away
            rec["guess"] = guess = _Guess(b"".join(rec["frames"]), _stt(rec["tag"]))
        if guess is not None and guess.done.is_set():
            text = guess.text
            limit = END_SILENCE if text is None else GUESS_SILENCE if looks_complete(text) else MAX_SILENCE
            if rec["silence"] >= limit:  # finished-sounding words are answered now; "open ..." waits a bit
                self._deliver(text)
        elif rec["silence"] >= MAX_SILENCE + 15:  # recogniser is slow or stuck: start over with all the audio
            self._finish(b"".join(rec["frames"]))

    def _finish(self, audio: bytes | None):
        if audio is None:
            self._deliver(None)
            return
        tag = self._end_recording()
        carry, self._carry = self._carry, ""
        window = self._last_window
        threading.Thread(target=lambda: self._hand_over(_stt(tag)(audio), tag, carry, audio, window), name="stt",
                         daemon=True).start()

    def _deliver(self, text: str | None):
        audio = b"".join(self._rec["frames"]) if self._rec and text else b""
        tag = self._end_recording()
        carry, self._carry = self._carry, ""
        window = self._last_window
        if audio and SPEAKER_CHECK:  # the voice check takes a moment: not on the audio thread
            threading.Thread(target=self._hand_over, args=(text, tag, carry, audio, window), name="voice-id",
                             daemon=True).start()
        else:
            self._hand_over(text, tag, carry, b"", window)

    def _end_recording(self) -> str:
        tag = self._rec["tag"]
        held = len(self._rec.get("preroll_frames") or ())
        self._last_window = (self._rec["t0"] - held * FRAME / RATE, time.time())
        self._rec = None
        self.mode = "wake"
        if self._oww is not None:
            self._oww.reset()
        return tag

    def _hand_over(self, text: str | None, tag: str, carry: str = "", audio: bytes = b"",
                   window: tuple[float, float] | None = None):
        if text:
            text = strip_wake(text)  # just "Hey Jarvis" with nothing after it is not a command
        if text and window and not tag.startswith(("confirm:", "lastchance:", "interpret")) \
                and own_echo(text, window):
            log.info("talk-over was JARVIS's own voice (%d words matched what it was saying); ignored",
                     len(_echo_words(text)))
            self.on_heard(None, tag, "echo")  # the app finishes what JARVIS was saying
            return
        if carry and tag == "command":  # "Jarvis, open" + "Chrome"
            text = f"{carry} {text}".strip() if text else carry
        self.on_heard(text or None, tag, _speaker(audio) if text else None)


# Voice ID (voiceid.py): the app sets this to a function that says whose voice a command was in.
SPEAKER_CHECK: Callable[[bytes], str | None] | None = None


def _speaker(audio: bytes) -> str | None:
    if not (SPEAKER_CHECK and audio):
        return None
    try:
        return SPEAKER_CHECK(audio)
    except Exception as e:
        log.warning("voice check failed: %s", e)
        return None


# Speech recognisers for particular kinds of listening, by tag (the interpreter hears several languages).
TRANSCRIBERS: dict[str, Callable[[bytes], str | None]] = {}


def _stt(tag: str) -> Callable[[bytes], str | None]:
    return TRANSCRIBERS.get(tag, transcribe)


class _Guess:
    """Speech recognition started early, while we wait to be sure the user has finished."""

    def __init__(self, audio: bytes, recognise: Callable[[bytes], str | None] | None = None):
        self.text: str | None = None
        self.done = threading.Event()
        self._recognise = recognise or transcribe
        threading.Thread(target=self._run, args=(audio,), name="stt", daemon=True).start()

    def _run(self, audio: bytes):
        try:
            self.text = self._recognise(audio)
        finally:
            self.done.set()


_WHISPER_JUNK = {"", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!", "bye", "bye.",
                 ".", "uh", "um", "hmm"}
_groq_client = None


def _groq_whisper(audio: bytes) -> str | None:
    """Groq's free Whisper large-v3-turbo: far more accurate with accents and noise. Needs GROQ_API_KEY."""
    global _groq_client
    key = env("GROQ_API_KEY")
    if not key:
        raise RuntimeError("no Groq key")
    if _groq_client is None:
        from openai import OpenAI
        _groq_client = OpenAI(api_key=key, base_url="https://api.groq.com/openai/v1", timeout=20, max_retries=0)
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(audio)
    # No prompt on purpose: Whisper tends to "hear" its prompt in pure noise.
    result = _groq_client.audio.transcriptions.create(
        model=env("JARVIS_WHISPER_MODEL", "whisper-large-v3-turbo"), file=("speech.wav", buf.getvalue()),
        language=LANGUAGE.split("-")[0], temperature=0, response_format="verbose_json")
    segments = getattr(result, "segments", None) or []
    probs = [s.get("no_speech_prob", 0) if isinstance(s, dict) else getattr(s, "no_speech_prob", 0) for s in segments]
    if probs and min(probs) > 0.5:  # Whisper itself thinks nobody was talking
        return None
    text = (result.text or "").strip()
    return None if text.lower().strip(" .!,") in _WHISPER_JUNK else text


def _google(audio: bytes) -> str | None:
    try:
        return _google_or_raise(audio)
    except sr.RequestError as e:
        log.warning("Google speech recognition unreachable: %s", e)
        return None


def _google_or_raise(audio: bytes) -> str | None:
    """Text, or None if nothing was made out. Raises sr.RequestError when Google can't be reached."""
    r = sr.Recognizer()
    r.operation_timeout = 8  # a half-dead connection mustn't hang the command
    try:
        return r.recognize_google(sr.AudioData(audio, RATE, 2), language=LANGUAGE)
    except sr.UnknownValueError:
        return None


# ---------- offline speech recognition (faster-whisper on the CPU, used while the internet is down) ----------
IS_OFFLINE: Callable[[], bool] = lambda: False  # noqa: E731  (the app wires this to the brain's offline state)
OFFLINE_STT = env("JARVIS_OFFLINE_STT", "small").lower()  # whisper size: tiny, base, small, medium; off = none
STT_DIR = DATA / "whisper"
_local_stt = None
_local_stt_lock = threading.Lock()


def offline_stt_available() -> bool:
    if OFFLINE_STT in ("off", "none", ""):
        return False
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def _local_model(download: bool = False):
    """Load the offline Whisper model (downloaded once by setup.bat into data/whisper)."""
    global _local_stt
    if _local_stt is None:
        from faster_whisper import WhisperModel
        t = time.time()
        _local_stt = WhisperModel(OFFLINE_STT, device="cpu", compute_type="int8",
                                  cpu_threads=max(2, min(8, (os.cpu_count() or 4) // 2)),
                                  download_root=str(STT_DIR), local_files_only=not download)
        log.info("offline speech recognition ready (whisper %s, %.1f s)", OFFLINE_STT, time.time() - t)
    return _local_stt


def download_offline_stt() -> bool:
    """For setup: fetch the offline speech model now, while there's internet."""
    if not offline_stt_available():
        return False
    with _local_stt_lock:
        _local_model(download=True)
    return True


def prewarm_offline_stt():
    """Load the offline models in the background (when the internet drops), so the next command is quick."""
    import piper_voice
    if TTS_ENGINE != "sapi":
        piper_voice.prewarm()
    if offline_stt_available():
        threading.Thread(target=lambda: _local_whisper(None), name="stt-load", daemon=True).start()


def local_wake_check() -> bool:
    """Near-miss wake phrases are double-checked on this laptop (JARVIS_WAKE_CHECK=local and the model is there)."""
    return WAKE_CHECK == "local" and offline_stt_available() and _local_model_files()


def _local_model_files() -> bool:
    """The offline Whisper model has been downloaded (setup.bat does it), so it can load without the internet."""
    return any(STT_DIR.glob(f"models--*--faster-whisper-{OFFLINE_STT}/snapshots/*/model.bin"))


def _local_whisper(audio: bytes | None) -> str | None:
    if not offline_stt_available():
        return None
    try:
        with _local_stt_lock:  # one at a time: they'd only slow each other down on the CPU
            model = _local_model()
            if audio is None:
                return None
            samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
            segments, _ = model.transcribe(samples, language=LANGUAGE.split("-")[0], beam_size=1, temperature=0,
                                           condition_on_previous_text=False, without_timestamps=True,
                                           hotwords="Jarvis")  # else it hears "Jairus"
            segments = list(segments)
    except Exception as e:
        log.warning("offline speech recognition failed: %s", e)
        return None
    if segments and min(s.no_speech_prob for s in segments) > 0.5:  # nobody was talking
        return None
    text = " ".join(s.text.strip() for s in segments).strip()
    return None if text.lower().strip(" .!,") in _WHISPER_JUNK else text


def _whisper_or_none(audio: bytes) -> str | None:
    if not env("GROQ_API_KEY"):
        return None
    try:
        return _groq_whisper(audio)
    except Exception as e:
        log.warning("Groq Whisper failed: %s", e)
        return None


def transcribe(audio: bytes) -> str | None:
    """16 kHz mono int16 PCM -> text.

    JARVIS_STT=auto (default): Google's recognizer for your accent (JARVIS_LANGUAGE, good with Indian names),
    and Groq Whisper as the backup when Google can't make it out or is unreachable.
    JARVIS_STT=whisper prefers Whisper; JARVIS_STT=google never uses Whisper; JARVIS_STT=local always uses the
    offline model. While the internet is down, the offline Whisper model (JARVIS_OFFLINE_STT) does it on this laptop.
    """
    mode = env("JARVIS_STT", "auto").lower()
    if mode == "local" or IS_OFFLINE():
        return _local_whisper(audio)
    if mode == "whisper":
        return _whisper_or_none(audio) or _google(audio)
    try:
        text, reached = _google_or_raise(audio), True
    except sr.RequestError as e:
        log.warning("Google speech recognition unreachable: %s", e)
        text, reached = None, False
    if text is None and mode != "google":
        text = _whisper_or_none(audio)
    if text is None and not reached:  # no internet (yet unnoticed): recognise it on this laptop
        text = _local_whisper(audio)
    return text


# ======================================================================================================
# Voice
# ======================================================================================================
_mci = ctypes.windll.winmm.mciSendStringW


def _mci_cmd(cmd: str) -> str:
    buf = ctypes.create_unicode_buffer(256)
    err = _mci(cmd, buf, 256, None)
    if err:
        raise OSError(f"MCI error {err} for: {cmd}")
    return buf.value


class Speaker:
    """Speaks on its own thread. stop() interrupts immediately and drops anything queued."""

    def __init__(self):
        self.q: queue.Queue[tuple[int, str]] = queue.Queue()
        self.enabled = True
        self.speaking = False
        self._pending = 0   # sentences queued or being spoken (no gap between "taken off the queue" and "speaking")
        self._plock = threading.Lock()
        self._gen = 0       # bumped by stop(); anything from an older generation is dropped
        self._active = 0
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="tts")
        self._edge_retry = 0.0  # after the neural voice fails, use the Windows voice until then
        self._sapi = None
        self._now_parts: list[str] | None = None  # sentences of what is being said, and which one is playing
        self._now_index = 0
        self.cut: tuple[float, list[str]] | None = None  # (when, the sentences left) of speech stop() cut off
        threading.Thread(target=self._loop, name="speaker", daemon=True).start()

    @property
    def busy(self) -> bool:
        return self._pending > 0

    def say(self, text: str, voice: str | None = None):
        """voice: an edge-tts voice for this utterance only (the interpreter speaking French, say)."""
        if self.enabled and text and text.strip():
            with self._plock:
                self._pending += 1
            self.q.put((self._gen, text, voice))

    def stop(self):
        if self.speaking and self._now_parts:
            self.cut = (time.time(), list(self._now_parts[self._now_index:]))
        self._gen += 1
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break
            with self._plock:
                self._pending -= 1

    def resume_cut(self, max_age: float = 20.0) -> bool:
        """Say again what stop() cut off (from the sentence that was playing), if it was cut off recently."""
        cut, self.cut = self.cut, None
        if not cut or time.time() - cut[0] > max_age or not cut[1]:
            return False
        self.say(" ".join(cut[1]))
        return True

    def _halted(self) -> bool:
        return self._active != self._gen or not self.enabled

    # ---------- worker ----------
    def _loop(self):
        global _FORCED_VOICE
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
        while True:
            gen, text, voice = self.q.get()
            try:
                if gen != self._gen or not self.enabled:
                    continue
                self._active = gen
                self.speaking = True
                _FORCED_VOICE = voice
                entry = {"start": time.time(), "end": None, "text": text}
                _SAID.append(entry)
                try:
                    self._speak(clean_for_speech(text))
                finally:
                    entry["end"] = time.time()
            except Exception:
                log.exception("speech failed")
            finally:
                _FORCED_VOICE = None
                self.speaking = False
                self._now_parts = None
                with self._plock:
                    self._pending -= 1

    def _edge_ok(self) -> bool:
        """The neural voice needs the internet: offline, the built-in Windows voice speaks instead."""
        return TTS_ENGINE == "edge" and time.time() >= self._edge_retry and not IS_OFFLINE()

    def _speak(self, text: str):
        parts = split_sentences(text)
        if not parts:
            return
        edge = self._edge_ok()
        if edge and miniaudio is not None:
            self._speak_streaming(parts)
        elif edge:
            futures = [self._pool.submit(_edge_synth, p) for p in parts[:2]]
            for i, part in enumerate(parts):
                if self._halted():
                    break
                self._now_parts, self._now_index = parts, i
                if i + 2 < len(parts):
                    futures.append(self._pool.submit(_edge_synth, parts[i + 2]))
                try:
                    path = futures[i].result(timeout=20)
                except Exception as e:
                    log.warning("neural voice unavailable (%s); using the Windows voice", e)
                    self._edge_retry = time.time() + 120  # try the neural voice again in a couple of minutes
                    self._offline_say(" ".join(parts[i:]))
                    break
                try:
                    self._play(path)
                finally:
                    try:
                        path.unlink()
                    except OSError:
                        pass
            for f in futures:  # tidy files synthesised but never played (after stop())
                if f.done() and not f.exception():
                    try:
                        f.result().unlink()
                    except OSError:
                        pass
        else:
            self._offline_say(text)

    def _speak_streaming(self, parts: list[str]):
        """Neural voice, played while it is still arriving: the first words start ~0.3 s sooner, and the next
        sentence is already downloading while this one plays."""
        asked = time.time()
        streams = [_NeuralStream(p) for p in parts[:2]]
        for i, part in enumerate(parts):
            if self._halted():
                return
            self._now_parts, self._now_index = parts, i
            if i:  # (SENTENCE_GAP)
                end = time.time() + SENTENCE_GAP
                while time.time() < end and not self._halted():
                    time.sleep(0.02)
            if i + 2 < len(parts):
                streams.append(_NeuralStream(parts[i + 2]))
            st = streams[i]
            st.started.wait(20)
            if not i:
                log.info("voice: first sound %.2f s after the text arrived", time.time() - asked)
            if not st.has_audio():
                log.warning("neural voice unavailable (%s); using the Windows voice", st.error or "no audio")
                self._edge_retry = time.time() + 120  # try the neural voice again in a couple of minutes
                self._offline_say(" ".join(parts[i:]))
                return
            try:
                self._play_stream(st)
            except Exception as e:
                log.warning("streamed playback failed (%s); playing from a file instead", e)
                st.wait_done(20)
                path = TTS_DIR / f"{uuid.uuid4().hex}.mp3"
                path.write_bytes(st.all_audio())
                try:
                    self._play(path)
                finally:
                    path.unlink(missing_ok=True)

    def _play_stream(self, st: "_NeuralStream"):
        """Decode the MP3 as it arrives and play it right away. The whole download so far is re-decoded each
        time (cheap), and the last two frames wait for more data, so a half-received frame is never played."""
        pcm = bytearray()       # 24 kHz mono 16-bit audio decoded so far
        state = {"pos": 0, "complete": False}
        lock = threading.Lock()
        finished = threading.Event()
        hold_back = 2 * 576 * 2  # two MP3 frames, in bytes of decoded audio

        def feed():
            required = yield b""
            while True:
                if self._halted():  # stopped (e.g. the user talked over JARVIS): silent from the next buffer
                    required = yield b""
                    continue
                with lock:
                    pos = state["pos"]
                    chunk = bytes(pcm[pos:pos + required * 2])
                    state["pos"] = pos + len(chunk)
                    if state["complete"] and state["pos"] >= len(pcm):
                        finished.set()
                _note_out(chunk)  # (so the mic side can tell JARVIS's own voice from the owner's)
                required = yield chunk  # an empty chunk plays as silence (download running behind)

        source = feed()
        next(source)
        device = None
        seen = 0
        fx = _fx(24000)
        raw = 0  # bytes of decoded audio already taken (pcm holds them after the effect)
        try:
            while True:
                more = st.wait_for_more(seen, timeout=10)
                data = st.all_audio()
                seen = len(data)
                try:
                    decoded = miniaudio.decode(data, output_format=miniaudio.SampleFormat.SIGNED16,
                                               nchannels=1, sample_rate=24000).samples.tobytes()
                except miniaudio.DecodeError:
                    decoded = b""
                safe = len(decoded) if not more else max(0, len(decoded) - hold_back)
                if safe > raw:
                    new = decoded[raw:safe]
                    raw = safe
                    new = fx.process(new) if fx else new
                    with lock:
                        pcm += new
                with lock:
                    state["complete"] = not more
                if device is None and (len(pcm) >= 4800 or not more):  # ~0.1 s buffered: start playing
                    device = miniaudio.PlaybackDevice(output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
                                                      sample_rate=24000, buffersize_msec=60, app_name="JARVIS")
                    device.start(source)
                if self._halted() or not more:
                    break
            while device is not None and not finished.wait(0.02):
                if self._halted():
                    return
            end = time.time() + 0.12  # let the device play out its last buffer
            while device is not None and time.time() < end and not self._halted():
                time.sleep(0.02)
        finally:
            if device is not None:
                device.close()

    def _play(self, path):
        alias = "jv" + uuid.uuid4().hex[:8]
        _mci_cmd(f'open "{path}" type mpegvideo alias {alias}')
        try:
            _mci_cmd(f"play {alias}")
            time.sleep(0.05)
            while not self._halted():
                if _mci_cmd(f"status {alias} mode") != "playing":
                    break
                time.sleep(0.04)
        finally:
            try:
                _mci_cmd(f"close {alias}")
            except OSError:
                pass

    def _offline_say(self, text: str):
        """No internet (or JARVIS_TTS=piper): the natural Piper voice on this laptop; the Windows voice for other
        languages, or if Piper isn't installed."""
        import piper_voice
        english = not _FORCED_VOICE or _FORCED_VOICE.lower().startswith("en-")
        if (TTS_ENGINE != "sapi" and miniaudio is not None and english and piper_voice.available()
                and piper_voice.suits(text)):
            try:
                self._piper_say(text)
                return
            except Exception as e:
                log.warning("offline voice failed (%s); using the Windows voice", e)
        self._sapi_say(text)

    def _piper_say(self, text: str):
        """Speak with Piper: each sentence is synthesised while the previous one plays, through one audio stream,
        so there are no gaps."""
        import piper_voice
        parts = split_sentences(text)
        pcm = bytearray()
        state = {"pos": 0, "done": False, "error": None, "rate": 22050}
        lock = threading.Lock()
        first = threading.Event()
        finished = threading.Event()

        def synth_all():
            fx = None
            ultron = _ultron()  # offline persona: deeper (played slower, said faster) and metallic
            try:
                for part in parts:
                    if self._halted():
                        break
                    audio, rate = piper_voice.synth(part, ULTRON_SPEED if ultron else None)
                    audio = audio + b"\0" * int(rate * (0.12 + SENTENCE_GAP)) * 2  # a pause between sentences
                    fx = fx or (_ultron_fx(rate) if ultron else _fx(rate))
                    if fx:
                        audio = fx.process(audio)
                    with lock:
                        pcm.extend(audio)
                        state["rate"] = int(rate * ULTRON_PITCH) if ultron else rate
                    first.set()
            except Exception as e:
                state["error"] = e
            finally:
                state["done"] = True
                first.set()

        threading.Thread(target=synth_all, name="piper", daemon=True).start()
        first.wait(30)
        if state["error"] and not pcm:
            raise state["error"]
        if not pcm:
            return

        def feed():
            required = yield b""
            while True:
                if self._halted():
                    required = yield b""
                    continue
                with lock:
                    pos = state["pos"]
                    chunk = bytes(pcm[pos:pos + required * 2])
                    state["pos"] = pos + len(chunk)
                    if state["done"] and state["pos"] >= len(pcm):
                        finished.set()
                _note_out(chunk)
                required = yield chunk  # empty = silence while the next sentence is still being made

        source = feed()
        next(source)
        device = miniaudio.PlaybackDevice(output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
                                          sample_rate=state["rate"], buffersize_msec=60, app_name="JARVIS")
        try:
            device.start(source)
            while not finished.wait(0.02):
                if self._halted():
                    return
            end = time.time() + 0.12  # let the device play out its last buffer
            while time.time() < end and not self._halted():
                time.sleep(0.02)
        finally:
            device.close()

    def _sapi_say(self, text: str):
        if self._sapi is None:
            import win32com.client
            self._sapi = win32com.client.Dispatch("SAPI.SpVoice")
            for token in self._sapi.GetVoices():
                name = token.GetDescription().lower()
                if any(n in name for n in ("george", "david", "ryan", "ravi")):
                    self._sapi.Voice = token
                    break
            self._sapi.Rate = 1
        self._sapi.Speak(text, 1)  # async
        while not self._sapi.WaitUntilDone(50):
            if self._halted():
                self._sapi.Speak("", 3)  # purge
                break


class _EdgeLink:
    """One reusable connection to the neural-voice service. Opening a connection costs ~0.3 s, so it is opened
    while JARVIS is still listening or thinking (prewarm) and reused for every sentence."""

    MAX_AGE = 120  # seconds; reconnect after that rather than risk a connection the server dropped
    IDLE_MAX = 25  # the service closes a connection after 30-45 s without use (measured), without telling us

    def __init__(self):
        self._loop = asyncio.new_event_loop()
        self._session = None
        self._ws = None
        self._opened = 0.0
        self._used = 0.0  # last time the connection carried a request
        self._lock: asyncio.Lock | None = None
        self._warming = False
        threading.Thread(target=self._loop.run_forever, name="tts-link", daemon=True).start()

    def prewarm(self):
        """Open the connection in the background if it isn't open (any thread, returns at once)."""
        if self._fresh() or self._warming:
            return
        self._warming = True

        async def go():
            try:
                async with self._get_lock():
                    await self._ensure()
            except Exception as e:
                log.info("couldn't pre-open the voice connection: %s", e)
            finally:
                self._warming = False
        asyncio.run_coroutine_threadsafe(go(), self._loop)

    def submit(self, text: str, on_audio, on_done):
        asyncio.run_coroutine_threadsafe(self._synth(text, on_audio, on_done), self._loop)

    def _fresh(self) -> bool:
        now = time.time()
        return (self._ws is not None and not self._ws.closed and now - self._opened < self.MAX_AGE
                and now - self._used < self.IDLE_MAX)

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def _ensure(self):
        if self._fresh():
            return
        await self._close()
        import aiohttp
        from edge_tts.communicate import _SSL_CTX, connect_id, date_to_string
        from edge_tts.constants import SEC_MS_GEC_VERSION, WSS_HEADERS, WSS_URL
        from edge_tts.drm import DRM
        self._session = aiohttp.ClientSession(trust_env=True)
        self._ws = await self._session.ws_connect(
            f"{WSS_URL}&ConnectionId={connect_id()}&Sec-MS-GEC={DRM.generate_sec_ms_gec()}"
            f"&Sec-MS-GEC-Version={SEC_MS_GEC_VERSION}",
            compress=15, headers=DRM.headers_with_muid(WSS_HEADERS), ssl=_SSL_CTX)
        await self._ws.send_str(
            f"X-Timestamp:{date_to_string()}\r\nContent-Type:application/json; charset=utf-8\r\n"
            "Path:speech.config\r\n\r\n"
            '{"context":{"synthesis":{"audio":{"metadataoptions":{"sentenceBoundaryEnabled":"false",'
            '"wordBoundaryEnabled":"false"},"outputFormat":"audio-24khz-48kbitrate-mono-mp3"}}}}\r\n')
        self._opened = self._used = time.time()

    async def _close(self):
        for thing in (self._ws, self._session):
            if thing is not None:
                try:
                    await thing.close()
                except Exception:
                    pass
        self._ws = self._session = None

    async def _synth(self, text: str, on_audio, on_done):
        error = None
        try:
            async with self._get_lock():
                try:
                    await self._fast(text, on_audio)
                except Exception as e:
                    await self._close()
                    if getattr(e, "audio_sent", False):
                        log.info("voice connection problem mid-sentence (%s)", e)
                    else:  # nothing played yet: a fresh connection, then edge-tts's own one-off one
                        try:
                            await self._fast(text, on_audio)
                            log.info("voice connection had dropped (%s); reconnected", e)
                        except Exception as e2:
                            log.info("voice connection problem (%s, then %s); using a one-off connection", e, e2)
                            await self._close()
                            if not getattr(e2, "audio_sent", False):
                                await self._classic(text, on_audio)
        except Exception as e:
            error = e
        on_done(error)

    async def _fast(self, text: str, on_audio):
        import aiohttp
        from edge_tts.communicate import connect_id, date_to_string, get_headers_and_data, mkssml, \
            ssml_headers_plus_data
        from edge_tts.data_classes import TTSConfig
        await self._ensure()
        v = _voice_for(text)
        config = TTSConfig(v, VOICE_RATE, "+0%", _pitch_for(v), "SentenceBoundary")
        self._used = time.time()
        await self._ws.send_str(ssml_headers_plus_data(connect_id(), date_to_string(),
                                                       mkssml(config, ssml_safe(text))))
        sent = False
        async for msg in self._ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                if "Path:turn.end" in msg.data:
                    if not sent:
                        raise ConnectionError("no audio received")
                    self._used = time.time()
                    return
            elif msg.type == aiohttp.WSMsgType.BINARY:
                _, data = get_headers_and_data(msg.data, int.from_bytes(msg.data[:2], "big"))
                if data:
                    on_audio(data)
                    sent = True
            else:
                err = ConnectionError(f"voice connection {msg.type.name.lower()}")
                err.audio_sent = sent
                raise err
        err = ConnectionError("voice connection closed")
        err.audio_sent = sent
        raise err

    async def _classic(self, text: str, on_audio):
        import edge_tts
        v = _voice_for(text)
        async for chunk in edge_tts.Communicate(text, v, rate=VOICE_RATE, pitch=_pitch_for(v)).stream():
            if chunk["type"] == "audio" and chunk["data"]:
                on_audio(chunk["data"])


_LINK = _EdgeLink()


def ssml_safe(text: str) -> str:
    """Text as it has to go inside the voice service's SSML: a raw "<" or "&" (an "R&D", a stray "<silent") makes
    the service drop the connection, which used to cost two reconnects and a slow one-off connection."""
    from xml.sax.saxutils import escape
    from edge_tts.communicate import remove_incompatible_characters
    return escape(remove_incompatible_characters(text))


def prewarm():
    """Call when an answer is coming soon (wake word heard, command being processed)."""
    if TTS_ENGINE == "edge" and miniaudio is not None:
        _LINK.prewarm()


class _NeuralStream:
    """MP3 audio for one sentence from the neural voice, readable while it is still downloading."""

    def __init__(self, text: str):
        self.error: Exception | None = None
        self.started = threading.Event()   # first audio arrived, or it failed
        self._all = bytearray()
        self._done = False
        self._cond = threading.Condition()
        _LINK.submit(text, self._on_audio, self._on_done)  # queued in order: sentence 1 downloads first

    def _on_audio(self, data: bytes):
        with self._cond:
            self._all += data
            self._cond.notify_all()
        self.started.set()

    def _on_done(self, error: Exception | None):
        self.error = error
        with self._cond:
            self._done = True
            self._cond.notify_all()
        self.started.set()

    def has_audio(self) -> bool:
        return bool(self._all)

    def wait_done(self, timeout: float):
        with self._cond:
            self._cond.wait_for(lambda: self._done, timeout)

    def all_audio(self) -> bytes:
        return bytes(self._all)

    def wait_for_more(self, seen: int, timeout: float) -> bool:
        """Wait until more than `seen` bytes have arrived. Returns False once the download is complete."""
        with self._cond:
            self._cond.wait_for(lambda: len(self._all) > seen or self._done, timeout)
            return not self._done


_FORCED_VOICE: str | None = None  # the voice for the utterance being spoken, when the caller chose one


def _voice_for(text: str) -> str:
    """Tamil text gets a Tamil voice, Hindi a Hindi one... (languages.py); everything else JARVIS_VOICE."""
    if _FORCED_VOICE:
        return _FORCED_VOICE
    try:
        import languages
        return languages.voice_for(text, VOICE)
    except Exception:
        return VOICE


def _pitch_for(voice: str) -> str:
    return VOICE_PITCH if voice == VOICE else "+0Hz"


def _edge_synth(text: str):
    import edge_tts
    path = TTS_DIR / f"{uuid.uuid4().hex}.mp3"

    async def go():
        v = _voice_for(text)
        await edge_tts.Communicate(text, v, rate=VOICE_RATE, pitch=_pitch_for(v)).save(str(path))
    asyncio.run(go())
    if not path.exists() or path.stat().st_size < 500:
        raise OSError("empty audio from neural voice")
    return path


def split_sentences(text: str) -> list[str]:
    raw = [s.strip() for s in re.split(r"(?<=[.!?;:])\s+|\n+", text) if s.strip()]
    parts: list[str] = []
    for s in raw:
        if parts and (len(parts[-1]) < 40 or len(s) < 12) and len(parts[-1]) + len(s) < 220:
            parts[-1] += " " + s
        else:
            parts.append(s)
    return parts


def clean_for_speech(text: str) -> str:
    text = re.sub(r"```.*?```", " (I've put the code on screen) ", text, flags=re.S)
    text = re.sub(r"https?://\S+", "the link", text)
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.M)
    text = re.sub(r"[*_#`>|~]", "", text)
    text = re.sub(r"[\U0001F300-\U0001FAFF☀-➿]", "", text)  # emoji
    return re.sub(r"[ \t]+", " ", text).strip()


# ======================================================================================================
# Chime: a soft two-note tone when JARVIS starts listening
# ======================================================================================================
CHIME = DATA / "chime.wav"


def _make_chime():
    if CHIME.exists():
        return
    sr_, frames = 22050, []
    for freq, dur in ((880, 0.07), (1320, 0.09)):
        n = int(sr_ * dur)
        for i in range(n):
            env_ = math.sin(math.pi * i / n)  # fade in/out
            frames.append(int(9000 * env_ * math.sin(2 * math.pi * freq * i / sr_)))
    with wave.open(str(CHIME), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr_)
        w.writeframes(struct.pack(f"<{len(frames)}h", *frames))


def chime():
    """The "listening" sound."""
    if not SOUNDS:
        return
    try:
        import voice_fx
        if voice_fx.sound_path("listen"):
            voice_fx.play("listen")
            return
        import winsound
        _make_chime()
        winsound.PlaySound(str(CHIME), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception:
        pass
