"""Lecture & meeting recorder.

Records the microphone and/or the laptop's own sound (an online class, a Google Meet call, a video), transcribes it
in 5-minute pieces while it records (Groq's free Whisper, or faster-whisper on this laptop when offline), and when
it stops writes notes: a summary, key points, to-dos and deadlines, review questions and the timestamped
transcript, saved as Markdown in Documents\\JARVIS Notes (with the audio beside it). Past recordings can be searched
by what was said. A recording cut short by a crash or by quitting is finished the next time JARVIS starts.
"""
from __future__ import annotations

import datetime as _dt
import io
import queue
import re
import threading
import time
import wave
from pathlib import Path
from typing import Callable

import numpy as np

import audio_capture
from settings import DATA, env, log, notes_dir, read_json, write_json

DIR = DATA / "recordings"
INDEX = DIR / "index.json"
RATE = audio_capture.RATE
CHUNK = int(float(env("JARVIS_RECORDER_CHUNK_SECONDS", "300")) * RATE)
MAX_SECONDS = float(env("JARVIS_RECORDER_MAX_HOURS", "4")) * 3600
STT = env("JARVIS_RECORDER_STT", "auto").lower()  # auto: Groq Whisper (local when offline) | local: this laptop only
KEEP_AUDIO = env("JARVIS_RECORDER_KEEP_AUDIO", "1") != "0"
LANGUAGE = env("JARVIS_RECORDER_LANGUAGE") or env("JARVIS_LANGUAGE", "en-IN").split("-")[0]
WHOLE_LIMIT = 120_000  # transcript characters summarised in one go; longer ones are condensed part by part first
PART = 14_000
JUNK = {"", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!", "bye", ".", "uh", "um",
        "hmm", "subtitles by the amara.org community", "please subscribe"}
SOURCES = {"mic": "the microphone", "system": "the laptop's own sound", "both": "the microphone and the laptop's sound"}

NOTES_PROMPT = """Below is the automatic transcript of a recording (a lecture, class, meeting or talk) made on {when}{about}. Automatic transcription mishears some words: correct obvious ones from context, and never invent content that isn't there.

Write notes in Markdown, in the language of the recording, starting with exactly this line:
TITLE: <a short descriptive title, 3-8 words>
then these sections:
## Summary
One paragraph, 3-6 sentences: what it was about and the main conclusions.
## Key points
Bullets: the main ideas, definitions, formulas, names, numbers, dates and examples, in order. Add the [mm:ss] time of important ones.
## To-dos and deadlines
Bullets: assignments, homework, exam or test dates, submission deadlines, decisions and who does what (with dates). Write "None mentioned." if there are none.
## Questions to review
3-6 short self-test questions on the content (no answers).

{kind}:
{text}"""

PART_PROMPT = """This is part {n} of {total} of the automatic transcript of a recording (lecture or meeting). Condense it into dense bullet notes that keep every key idea, definition, formula, name, number, example, assignment, deadline and decision, each with its [mm:ss] time. Notes only, no preamble.

{text}"""


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def _length(seconds: float) -> str:
    m = round(seconds / 60)
    if m < 1:
        return f"{int(seconds)} seconds"
    return f"{m} minute{'s' * (m != 1)}" if m < 60 else f"{m // 60} h {m % 60:02d} min"


# ---------------------------------------------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------------------------------------------
def _encode(samples: np.ndarray, fmt: str = "flac", codec: str = "flac") -> bytes:
    import av
    buf = io.BytesIO()
    with av.open(buf, "w", format=fmt) as out:
        stream = out.add_stream(codec, rate=RATE, layout="mono")
        frame = av.AudioFrame.from_ndarray(samples.astype(np.int16).reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = RATE
        for packet in stream.encode(frame):
            out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
    return buf.getvalue()


def _keep(text: str, no_speech: float) -> bool:
    return bool(text) and no_speech <= 0.6 and text.lower().strip(" .!,") not in JUNK


_groq = None


def _groq_segments(samples: np.ndarray, offset: float) -> list[tuple[float, str]]:
    global _groq
    if _groq is None:
        from openai import OpenAI
        _groq = OpenAI(api_key=env("GROQ_API_KEY"), base_url="https://api.groq.com/openai/v1", timeout=180,
                       max_retries=1)
    kw = {"language": LANGUAGE} if LANGUAGE.lower() not in ("", "auto") else {}
    result = _groq.audio.transcriptions.create(
        model=env("JARVIS_WHISPER_MODEL", "whisper-large-v3-turbo"), file=("audio.flac", _encode(samples)),
        temperature=0, response_format="verbose_json", **kw)
    out = []
    for s in getattr(result, "segments", None) or []:
        d = s if isinstance(s, dict) else s.__dict__ if hasattr(s, "__dict__") else {}
        text = str(d.get("text") or "").strip()
        if _keep(text, float(d.get("no_speech_prob") or 0)):
            out.append((offset + float(d.get("start") or 0), text))
    if not out and not getattr(result, "segments", None) and (result.text or "").strip():
        out = [(offset, result.text.strip())]
    return out


def _local_segments(samples: np.ndarray, offset: float) -> list[tuple[float, str]]:
    import voice
    if not voice.offline_stt_available():
        raise RuntimeError("offline speech recognition isn't installed")
    out = []
    step = 60 * RATE  # a minute at a time, so JARVIS's own (offline) listening isn't held up for long
    for i in range(0, len(samples), step):
        piece = samples[i:i + step].astype(np.float32) / 32768.0
        with voice._local_stt_lock:
            model = voice._local_model()
            segments, _ = model.transcribe(piece, language=None if LANGUAGE.lower() == "auto" else LANGUAGE,
                                           beam_size=1, temperature=0, vad_filter=True,
                                           condition_on_previous_text=False)
            segments = list(segments)
        out += [(offset + i / RATE + s.start, s.text.strip()) for s in segments if _keep(s.text.strip(),
                                                                                         s.no_speech_prob)]
    return out


def transcribe(samples: np.ndarray, offset: float = 0.0) -> list[tuple[float, str]] | None:
    """[(start second, text)] for a piece of audio; [] if it was silent; None if it couldn't be transcribed."""
    if len(samples) < RATE // 2 or float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) < 25:
        return []
    import voice
    if STT != "local" and env("GROQ_API_KEY") and not voice.IS_OFFLINE():
        for attempt in range(3):
            try:
                return _groq_segments(samples, offset)
            except Exception as e:
                wait = 0.0
                if type(e).__name__ == "RateLimitError":
                    try:
                        wait = float(e.response.headers.get("retry-after") or 30)
                    except Exception:
                        wait = 30
                log.warning("recorder: Groq transcription failed (%s)%s", type(e).__name__,
                            f", retrying in {wait:.0f} s" if 0 < wait <= 120 else "")
                if not 0 < wait <= 120:
                    break
                time.sleep(wait)
    try:
        return _local_segments(samples, offset)
    except Exception as e:
        log.warning("recorder: offline transcription failed: %s", e)
        return None


# ---------------------------------------------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------------------------------------------
def _parts(text: str, size: int) -> list[str]:
    parts, cur = [], []
    n = 0
    for line in text.splitlines():
        if n + len(line) > size and cur:
            parts.append("\n".join(cur))
            cur, n = [], 0
        cur.append(line)
        n += len(line) + 1
    if cur:
        parts.append("\n".join(cur))
    return parts


def _condense(text: str) -> str:
    import brain
    parts = _parts(text, PART)
    out = []
    for i, part in enumerate(parts, 1):
        out.append(f"### Part {i}\n" + brain.complete(PART_PROMPT.format(n=i, total=len(parts), text=part),
                                                      max_tokens=1500, timeout=180))
    return "\n\n".join(out)


def summarize(transcript: str, when: _dt.datetime, title: str = "") -> tuple[str, str]:
    """(Markdown notes, title). Raises if no model could do it."""
    import brain
    about = f', titled "{title}"' if title else ""
    fill = dict(when=when.strftime("%A %d %B %Y at %H:%M"), about=about)
    if len(transcript) > WHOLE_LIMIT:
        out = brain.complete(NOTES_PROMPT.format(kind="Condensed notes of the transcript", text=_condense(transcript),
                                                 **fill), max_tokens=3000, timeout=180)
    else:
        try:
            out = brain.complete(NOTES_PROMPT.format(kind="Transcript", text=transcript, **fill), max_tokens=3000,
                                 timeout=180)
        except Exception:
            if len(transcript) <= PART:
                raise
            # maybe too long for the only model left (small free limits): condense it part by part first
            out = brain.complete(NOTES_PROMPT.format(kind="Condensed notes of the transcript",
                                                     text=_condense(transcript), **fill), max_tokens=3000, timeout=180)
    m = re.match(r"\s*\**TITLE:\**\s*(.+)", out)
    if m:
        title = title or m.group(1).strip(" *#\"'")
        out = out[m.end():].lstrip()
    return out.strip(), title


def _safe_name(text: str) -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip(" .")
    return re.sub(r"\s+", " ", text)[:70] or "Recording"


def _first_paragraph(notes: str) -> str:
    m = re.search(r"## Summary\s*\n+(.+?)(?:\n\s*\n|\n#|$)", notes, re.S)
    return " ".join((m.group(1) if m else notes).split())[:500]


def _save_audio(wav_path: Path, target: Path) -> Path | None:
    """The recording as a small .m4a beside the notes (the raw .wav is about 115 MB an hour)."""
    try:
        import av
        with wave.open(str(wav_path), "rb") as w, av.open(str(target), "w") as out:
            stream = out.add_stream("aac", rate=RATE, layout="mono")
            stream.bit_rate = 48000
            while True:
                raw = w.readframes(RATE * 10)
                if not raw:
                    break
                frame = av.AudioFrame.from_ndarray(np.frombuffer(raw, np.int16).reshape(1, -1), format="s16",
                                                   layout="mono")
                frame.sample_rate = RATE
                for packet in stream.encode(frame):
                    out.mux(packet)
            for packet in stream.encode(None):
                out.mux(packet)
        return target
    except Exception as e:
        log.warning("recorder: couldn't save the audio as m4a: %s", e)
        target.unlink(missing_ok=True)
        return None


def _write_notes(entry: dict, notes: str | None, segments: list) -> Path:
    started = _dt.datetime.fromisoformat(entry["started"])
    path = Path(entry.get("notes") or notes_dir() / f"{started:%Y-%m-%d %H%M} {_safe_name(entry['title'])}.md")
    head = [f"# {entry['title']}", "",
            f"*{started:%A %d %B %Y, %H:%M} · {_length(entry['seconds'])} · recorded by JARVIS from "
            f"{SOURCES.get(entry.get('source'), 'the microphone')}*"]
    if entry.get("audio"):
        head.append(f"\nAudio: [{Path(entry['audio']).name}](<{Path(entry['audio']).name}>)")
    body = notes or ("## Summary\nThe summary couldn't be written (no AI model answered). Say \"summarise my last "
                     "recording\" to try again.")
    lines = [f"[{_clock(t)}] {text}" for t, text in segments]
    path.write_text("\n".join(head) + "\n\n" + body + "\n\n## Transcript\n*Automatic transcription: expect a few "
                    "misheard words.*\n\n" + "\n\n".join(lines) + "\n", encoding="utf-8")
    return path


def _index() -> list[dict]:
    return read_json(INDEX, [])


def _save_entry(entry: dict):
    entries = [e for e in _index() if e.get("id") != entry["id"]] + [entry]
    entries.sort(key=lambda e: e.get("started", ""))
    write_json(INDEX, entries)


# ---------------------------------------------------------------------------------------------------------------
# A recording
# ---------------------------------------------------------------------------------------------------------------
class Session:
    def __init__(self, title: str = "", source: str = "both", rid: str | None = None):
        self.started = _dt.datetime.now()
        self.id = rid or self.started.strftime("%Y%m%d-%H%M%S")
        self.title = (title or "").strip()
        self.source = source if source in SOURCES else "both"
        self.wav_path = DIR / f"{self.id}.wav"
        self.samples = 0
        self.segments: dict[int, list] = {}
        self._failed: dict[int, np.ndarray] = {}
        self._buf: list[np.ndarray] = []
        self._buf_len = 0
        self._chunk_start = 0
        self._jobs: queue.Queue = queue.Queue()
        self._wav = None
        self._worker: threading.Thread | None = None
        self.capture: audio_capture.Capture | None = None
        self.on_limit: Callable[[], None] | None = None
        self._limit_hit = False

    @property
    def seconds(self) -> float:
        return self.samples / RATE

    # ----- recording -----
    def start(self):
        DIR.mkdir(parents=True, exist_ok=True)
        self._wav = wave.open(str(self.wav_path), "wb")
        self._wav.setnchannels(1)
        self._wav.setsampwidth(2)
        self._wav.setframerate(RATE)
        write_json(DIR / f"{self.id}.meta.json", {"title": self.title, "source": self.source,
                                                  "started": self.started.isoformat(timespec="seconds")})
        self.capture = audio_capture.Capture(self.source, self._feed)
        try:
            self.capture.start()
        except Exception:
            self._wav.close()
            self.wav_path.unlink(missing_ok=True)
            (DIR / f"{self.id}.meta.json").unlink(missing_ok=True)
            raise
        self._worker = threading.Thread(target=self._work, name="recorder-stt", daemon=True)
        self._worker.start()

    def _feed(self, x: np.ndarray):
        self._wav.writeframes(x.tobytes())
        self.samples += len(x)
        self._buf.append(x)
        self._buf_len += len(x)
        if self._buf_len >= CHUNK:
            self._cut(final=False)
        if self.seconds >= MAX_SECONDS and not self._limit_hit and self.on_limit:
            self._limit_hit = True
            threading.Thread(target=self.on_limit, name="recorder-limit", daemon=True).start()

    def _cut(self, final: bool):
        if not self._buf:
            return
        audio = np.concatenate(self._buf)
        cut = len(audio)
        if not final and len(audio) > 12 * RATE:
            # cut at the quietest fifth of a second in the last 10 seconds, so a word isn't split in two
            win = RATE // 5
            tail = audio[-10 * RATE:]
            n = len(tail) // win
            energy = np.abs(tail[:n * win].astype(np.int32)).reshape(n, win).mean(axis=1)
            cut = len(audio) - len(tail) + int(np.argmin(energy)) * win + win // 2
        head, rest = audio[:cut], audio[cut:]
        self._jobs.put((self._chunk_start, head))
        self._chunk_start += len(head)
        self._buf = [rest] if len(rest) else []
        self._buf_len = len(rest)

    def _work(self):
        while True:
            job = self._jobs.get()
            if job is None:
                return
            start, audio = job
            result = transcribe(audio, start / RATE)
            if result is None:
                self._failed[start] = audio
            else:
                self.segments[start] = result

    # ----- finishing -----
    def finish(self) -> str:
        """Stop recording (if it still is), finish the transcript, write the notes. Returns what to tell the user."""
        if self.capture:
            self.capture.stop()
            time.sleep(0.4)
            self._cut(final=True)
            self._jobs.put(None)
            if self._worker:
                self._worker.join()
        if self._wav:
            self._wav.close()
            self._wav = None
        for start, audio in sorted(self._failed.items()):  # a second try for pieces that failed
            result = transcribe(audio, start / RATE)
            self.segments[start] = result or [(start / RATE, f"[{_length(len(audio) / RATE)} couldn't be "
                                                             "transcribed]")]
        self._failed.clear()
        segments = [s for k in sorted(self.segments) for s in self.segments[k]]
        real = [s for s in segments if not s[1].startswith("[")]
        if not real:
            self._discard()
            return (f"I recorded {_length(self.seconds)} but didn't hear anything I could take notes on, so I "
                    "didn't keep it.")
        transcript = "\n".join(f"[{_clock(t)}] {text}" for t, text in segments)
        notes = None
        try:
            notes, self.title = summarize(transcript, self.started, self.title)
        except Exception as e:
            log.warning("recorder: summary failed: %s", e)
        self.title = self.title or f"Recording {self.started:%d %b %H:%M}"
        entry = {"id": self.id, "title": self.title, "started": self.started.isoformat(timespec="seconds"),
                 "seconds": round(self.seconds), "source": self.source, "audio": "", "notes": "",
                 "summary": _first_paragraph(notes) if notes else ""}
        path = notes_dir() / f"{self.started:%Y-%m-%d %H%M} {_safe_name(self.title)}.md"
        entry["notes"] = str(path)
        if KEEP_AUDIO:
            audio = _save_audio(self.wav_path, path.with_suffix(".m4a"))
            entry["audio"] = str(audio) if audio else ""
        _write_notes(entry, notes, segments)
        write_json(DIR / f"{self.id}.json", segments)
        _save_entry(entry)
        if entry["audio"] or not KEEP_AUDIO:
            self.wav_path.unlink(missing_ok=True)
        (DIR / f"{self.id}.meta.json").unlink(missing_ok=True)
        log.info("recorder: notes written (%s, %d segments)", _length(self.seconds), len(segments))
        done = "notes" if notes else "transcript (the summary couldn't be written: no AI model answered)"
        return (f"Your {done} for \"{self.title}\" ({_length(self.seconds)}) are ready, saved in "
                f"{path.parent.name} in your Documents as \"{path.name}\".")

    def _discard(self):
        self.wav_path.unlink(missing_ok=True)
        (DIR / f"{self.id}.meta.json").unlink(missing_ok=True)

    @classmethod
    def from_file(cls, wav: Path) -> "Session":
        """A recording that was cut short (JARVIS quit or crashed): transcribe what was saved."""
        meta = read_json(wav.with_suffix(".meta.json"), {})
        s = cls(meta.get("title", ""), meta.get("source", "both"), rid=wav.stem)
        try:
            s.started = _dt.datetime.fromisoformat(meta["started"])
        except (KeyError, ValueError):
            s.started = _dt.datetime.fromtimestamp(wav.stat().st_mtime)
        try:
            with wave.open(str(wav), "rb") as w:
                start = 0
                while True:
                    raw = w.readframes(CHUNK)
                    if not raw:
                        break
                    audio = np.frombuffer(raw, np.int16)
                    result = transcribe(audio, start / RATE)
                    if result is None:
                        s._failed[start] = audio
                    else:
                        s.segments[start] = result
                    start += len(audio)
                s.samples = start
        except (wave.Error, EOFError) as e:  # the header wasn't finished: read the raw samples after it
            log.info("recorder: repairing %s (%s)", wav.name, e)
            audio = np.frombuffer(wav.read_bytes()[44:], np.int16)
            s.samples = len(audio)
            for start in range(0, len(audio), CHUNK):
                piece = audio[start:start + CHUNK]
                result = transcribe(piece, start / RATE)
                s.segments[start] = result or []
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(audio.tobytes())
        return s


class Recorder:
    def __init__(self, notify: Callable[[str], None] | None = None):
        self.notify = notify or (lambda m: log.info("recorder: %s", m))
        self.session: Session | None = None
        self.writing = 0  # recordings whose notes are being written
        self._lock = threading.Lock()

    def start(self, title: str = "", source: str = "both") -> str:
        with self._lock:
            if self.session:
                return f"Already recording ({_clock(self.session.seconds)} so far). Say 'stop recording' to finish it."
            s = Session(title, source)
            try:
                s.start()
            except Exception as e:
                log.warning("recorder: couldn't start: %s", e)
                return f"Couldn't start recording: {e}"
            s.on_limit = lambda: self._auto_stop(s)
            self.session = s
        what = SOURCES["both" if s.capture.have_mic and s.capture.have_system else
                       "system" if s.capture.have_system else "mic"]
        note = f" {s.capture.error}" if s.capture.error else ""
        return (f"Recording {what}{f' for {s.title!r}' if s.title else ''}.{note} It's transcribed as it goes; when "
                "the user says 'stop recording' you'll write notes with a summary, key points, deadlines and review "
                "questions. If other people are on the call, they should be told it's being recorded.")

    def _auto_stop(self, s: Session):
        if self.session is s:
            self.notify(f"I've been recording for {_length(s.seconds)}, the limit, so I've stopped. "
                        + self.stop().split(". ", 1)[-1])

    def stop(self) -> str:
        with self._lock:
            s, self.session = self.session, None
        if not s:
            return "I'm not recording anything."
        self.writing += 1
        threading.Thread(target=self._finish, args=(s,), name="recorder-notes", daemon=True).start()
        return (f"Stopped after {_length(s.seconds)}. Writing up the notes now; I'll tell you when they're ready "
                "(a few minutes for a long one).")

    def _finish(self, s: Session):
        try:
            message = s.finish()
        except Exception:
            log.exception("recorder: writing the notes failed")
            message = "Sorry, I couldn't write up the notes for that recording; the audio is kept in data/recordings."
        finally:
            self.writing -= 1
        self.notify(message)

    def quit(self):
        """JARVIS is closing: keep what was recorded; it's transcribed next time JARVIS starts."""
        s, self.session = self.session, None
        if s and s.capture:
            s.capture.stop()
            time.sleep(0.3)
            if s._wav:
                s._wav.close()
                s._wav = None

    def recover(self):
        """Finish recordings that were cut short last time (in the background)."""
        waiting = [w for w in DIR.glob("*.wav") if (not self.session or w.stem != self.session.id)
                   and w.stem not in {e["id"] for e in _index()}] if DIR.exists() else []
        if not waiting:
            return

        def run():
            for wav in waiting:
                self.writing += 1
                try:
                    message = Session.from_file(wav).finish()
                    self.notify("A recording was cut short last time. " + message)
                except Exception:
                    log.exception("recorder: couldn't recover %s", wav.name)
                finally:
                    self.writing -= 1

        threading.Thread(target=run, name="recorder-recover", daemon=True).start()

    def status(self) -> str:
        s = self.session
        parts = []
        if s:
            done = sum(len(v) for v in s.segments.values())
            parts.append(f"Recording {SOURCES.get(s.source)} for {_clock(s.seconds)}"
                         f"{f' ({s.title})' if s.title else ''}; {done} lines transcribed so far.")
        if self.writing:
            parts.append(f"Writing up the notes for {self.writing} recording{'s' * (self.writing > 1)}.")
        if not parts:
            n = len(_index())
            parts.append(f"Not recording. {n} past recording{'s' * (n != 1)} saved." if n else "Not recording.")
        return " ".join(parts)

    def summarize_again(self, which: str = "") -> str:
        entries = _index()
        if which:
            words = which.lower().split()
            entries = [e for e in entries if all(w in e["title"].lower() for w in words)] or entries
        if not entries:
            return "There are no recordings yet."
        entry = entries[-1]
        segments = read_json(DIR / f"{entry['id']}.json", [])
        if not segments:
            return f"I don't have the transcript of \"{entry['title']}\" any more."
        transcript = "\n".join(f"[{_clock(t)}] {text}" for t, text in segments)
        try:
            notes, _ = summarize(transcript, _dt.datetime.fromisoformat(entry["started"]), entry["title"])
        except Exception as e:
            return f"Still couldn't write the summary: {e}"
        entry["summary"] = _first_paragraph(notes)
        path = _write_notes(entry, notes, segments)
        _save_entry(entry)
        return f"Rewrote the notes for \"{entry['title']}\": {path}"


# ---------------------------------------------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------------------------------------------
def search(query: str = "", days: float = 0) -> str:
    import conversations as conv
    entries = _index()
    if days and days > 0:
        cutoff = (_dt.datetime.now() - _dt.timedelta(days=days)).isoformat()
        entries = [e for e in entries if e.get("started", "") >= cutoff]
    if not entries:
        return "No recordings yet." if not days else f"No recordings in the last {days:g} days."

    def line(e: dict) -> str:
        when = _dt.datetime.fromisoformat(e["started"]).strftime("%a %d %b %Y, %H:%M")
        return f"\"{e['title']}\" ({when}, {_length(e['seconds'])})\n  notes: {e.get('notes', '')}"

    terms = conv._terms(query)
    if not terms:
        latest = entries[-8:][::-1]
        return "Recent recordings:\n" + "\n".join(f"- {line(e)}\n  {e.get('summary', '')[:300]}" for e in latest)
    found = []
    for e in entries:
        head = set(conv._WORD.findall(f"{e['title']} {e.get('summary', '')}".lower()))
        score = sum(conv._matches(t, head) for t in terms) * 2
        hits = []
        for t, text in read_json(DIR / f"{e['id']}.json", []):
            words = set(conv._WORD.findall(text.lower()))
            s = sum(conv._matches(term, words) for term in terms)
            if s:
                hits.append((s, t, text))
        score += sum(h[0] for h in hits)
        if score:
            found.append((score, e, sorted(sorted(hits, reverse=True)[:4], key=lambda h: h[1])))
    if not found:
        return f"Nothing about '{query}' in {len(entries)} recording{'s' * (len(entries) != 1)}."
    found.sort(key=lambda f: -f[0])
    out = []
    for _, e, hits in found[:5]:
        out.append(f"- {line(e)}" + "".join(f"\n  [{_clock(t)}] {conv._short(text, 300)}" for _, t, text in hits))
    return f"Recordings mentioning '{query}':\n" + "\n".join(out)
