"""Teach JARVIS your voice properly: a guided recording of ~25 varied phrases (wake words, commands, questions,
names and numbers, long sentences, Telugu, soft, loud and fast speech, a bit of free talk).

Run:  .venv\\Scripts\\python.exe voice_enroll.py      (or say "Jarvis, record my voice again")
Everything stays on this laptop: the recordings are saved in data/voiceid/enroll/ and the voiceprint in
data/voiceid/profile.npz (the previous one is kept as profile.old.npz). JARVIS's wake word is paused meanwhile, and
the running JARVIS switches to the new voiceprint at the end, no restart needed.
"""
from __future__ import annotations

import os
import socket
import sys
import time
import wave
import winsound
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(HERE / ".env")
import voiceid  # noqa: E402

OUT = voiceid.DIR / "enroll"
RATE, FRAME = 16000, 1280      # 80 ms frames
IPC_PORT = 47653               # the running JARVIS (see jarvis.py)
MIN_GOOD = 10                  # recordings needed before the voiceprint is replaced
OUTLIER = 0.45                 # a recording matching the others less than this is left out

# (group, key, what to say, how to say it, longest recording in seconds)
PHRASES = [
    ("Wake word", "wake-normal", "Hey Jarvis, are you there?", "your normal voice", 7),
    ("Wake word", "wake-soft", "Hey Jarvis, are you there?", "softly, like late at night", 7),
    ("Wake word", "wake-far", "Hey Jarvis, can you hear me?", "a bit louder, as if from across the room", 7),
    ("Commands", "cmd-youtube", "Jarvis, open YouTube and play some lo-fi music.", "normal", 8),
    ("Commands", "cmd-volume", "Turn the volume down a little and pause the video.", "normal", 8),
    ("Commands", "cmd-timer", "Set a timer for twenty-five minutes.", "normal", 7),
    ("Commands", "cmd-phone", "Open WhatsApp on my phone and read my latest messages.", "normal", 8),
    ("Commands", "cmd-screenshot", "Take a screenshot and send it to my phone.", "normal", 8),
    ("Commands", "cmd-stop", "Stop. Cancel that. Never mind.", "short and sharp, the way you'd cut me off", 7),
    ("Questions", "q-weather", "What's the weather going to be like in Chennai tomorrow morning?", "normal", 9),
    ("Questions", "q-study", "How many hours of study do I have left before my exam on Monday?", "normal", 9),
    ("Questions", "q-cricket", "Who won the cricket match yesterday, and what was the final score?", "normal", 9),
    ("Questions", "q-explain", "Can you explain how a neural network learns, in simple words?", "normal", 9),
    ("Names and numbers", "num-call", "Call nine eight seven six five, four three two one zero.", "normal", 9),
    ("Names and numbers", "num-message", "Send a message to Ravi: I'll be there by eight thirty.", "normal", 9),
    ("Names and numbers", "num-remind", "Remind me on the fifteenth of December at seven PM to pay the fees.", "normal", 10),
    ("Reading", "read-fox", "The quick brown fox jumps over the lazy dog, while five boxing wizards jump quickly "
     "over the old wooden fence.", "read it out at your normal pace", 12),
    ("Reading", "read-morning", "Every morning I check my messages, read the news, and plan my day before college "
     "starts at nine.", "read it out at your normal pace", 12),
    ("Telugu", "te-weather", "Ee roju vaatavaranam ela undi?   (ఈ రోజు వాతావరణం ఎలా ఉంది?)", "normal", 8),
    ("Telugu", "te-call", "Ammaki phone cheyyi.   (అమ్మకి ఫోన్ చెయ్యి.)", "normal", 7),
    ("Telugu", "te-remind", "Saayantram aaru gantalaku naaku gurthu cheyyi.   (సాయంత్రం ఆరు గంటలకు నాకు గుర్తు చెయ్యి.)",
     "normal", 9),
    ("Telugu", "te-message", "Nenu padi nimishaallo vastaanu ani Raviki message pampu.   "
     "(నేను పది నిమిషాల్లో వస్తాను అని రవికి మెసేజ్ పంపు.)", "normal", 10),
    ("Telugu", "te-mixed", "Jarvis, YouTube lo Telugu songs play cheyyi.", "the way you'd really say it", 8),
    ("Fast", "fast", "Jarvis open Chrome search for train tickets to Hyderabad and show me the cheapest one.",
     "quickly, in one breath", 10),
    ("Free talk", "free", "(anything: your day, a film you liked, your plans for the weekend)",
     "talk for about ten seconds, then stop", 16),
]


def tell_jarvis(message: str) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", IPC_PORT), timeout=3) as c:
            c.sendall(message.encode("utf-8"))
        return True
    except OSError:
        return False


def problem(audio: bytes, soft: bool = False) -> str:
    """'' if the recording can teach the voiceprint, else what's wrong with it."""
    s = np.frombuffer(audio, np.int16)
    if not len(s):
        return "nothing was recorded"
    secs = voiceid.speech_seconds(s.astype(np.float32) / 32768.0)
    if secs < 1.0:
        return f"I only heard {secs:.1f} s of speech"
    loud = np.abs(s.astype(np.int32))
    loud = loud[loud > 500]
    if len(loud) and np.mean(loud >= 32000) > 0.01:
        return "it was too loud: the sound clipped (sit a little further from the microphone)"
    if int(np.abs(s.astype(np.int32)).max()) < (600 if soft else 1500):
        return "it was very quiet (come a little closer to the microphone)"
    return ""


def record(stream, vad, max_secs: float, end_silence: float) -> bytes:
    """From the beep until the speaker has been quiet for end_silence seconds (or max_secs)."""
    stream.read(stream.get_read_available(), exception_on_overflow=False)  # drop stale audio
    vad.reset_states()
    frames, first, started, quiet = [], None, False, 0.0
    t0 = time.time()
    while time.time() - t0 < max_secs:
        data = stream.read(FRAME, exception_on_overflow=False)
        a = np.frombuffer(data, dtype=np.int16)
        frames.append(data)
        speaking = float(vad.predict(a, frame_size=640)) >= 0.5
        if speaking:
            first = len(frames) - 1 if first is None else first
            started, quiet = True, 0.0
        elif started:
            quiet += FRAME / RATE
        level = float(np.sqrt(np.mean(a.astype(np.float32) ** 2)))
        bar = "#" * min(30, int(level / 200))
        print(f"\r    {'● recording' if started else '○ listening'}  |{bar:<30}|  ", end="", flush=True)
        if started and quiet >= end_silence:
            break
        if not started and time.time() - t0 > 7:  # nothing said
            break
    print("\r" + " " * 60 + "\r", end="")
    start = max(0, (first or 0) - 4)  # (a little before the first word)
    return b"".join(frames[start:])


def save_wav(path: Path, audio: bytes):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(audio)


def build(clips: dict[str, bytes], vid: voiceid.VoiceID) -> tuple[np.ndarray, list[str], dict[str, float]]:
    """Voiceprint samples from the recordings: (kept embeddings, their keys, every recording's match score)."""
    keys, embs = [], []
    for key, audio in clips.items():
        e = vid._embed(np.frombuffer(audio, np.int16).astype(np.float32) / 32768.0)
        if e is not None:
            keys.append(key)
            embs.append(e)
    if len(embs) < 3:
        return np.zeros((0, 0), np.float32), [], {}
    embs = np.vstack(embs)
    scores = dict(zip(keys, voiceid.leave_one_out(embs)))
    keep = [i for i, k in enumerate(keys) if scores[k] >= OUTLIER]
    if len(keep) < MIN_GOOD:  # (too few good ones to be choosy)
        keep = list(range(len(keys)))
    return embs[keep], [keys[i] for i in keep], scores


def main():
    import pyaudio
    from openwakeword.vad import VAD
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not voiceid.MODEL.exists() and not voiceid.download_model():
        print("The voice ID model isn't downloaded yet and couldn't be fetched. Run setup.bat first.")
        return
    print(__doc__.split("\n\nRun:")[0])
    print(f"\n{len(PHRASES)} short recordings, about 5 minutes. Sit where you usually talk to JARVIS and speak the way "
          "you\nnormally do. For each one: press Enter, wait for the beep, say it, then stop: it ends by itself when "
          "you're quiet.\nType s + Enter to skip one (e.g. the Telugu ones), q + Enter to finish early.")
    pa = pyaudio.PyAudio()
    mic = os.environ.get("JARVIS_MIC_INDEX", "").strip()
    info = pa.get_device_info_by_index(int(mic)) if mic.isdigit() else pa.get_default_input_device_info()
    print(f"\nMicrophone: {info['name']}")
    kwargs = {"input_device_index": int(mic)} if mic.isdigit() else {}
    stream = pa.open(format=pyaudio.paInt16, channels=1, rate=RATE, input=True, frames_per_buffer=FRAME, **kwargs)
    vad = VAD()
    if tell_jarvis("mic:pause"):
        print("(JARVIS's wake word is paused until this ends.)")
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.wav"):
        old.unlink()
    clips: dict[str, bytes] = {}
    group = ""
    for n, (grp, key, text, how, secs) in enumerate(PHRASES, 1):
        if grp != group:
            group = grp
            print(f"\n── {grp} " + "─" * (50 - len(grp)))
        while True:
            print(f"\n[{n}/{len(PHRASES)}] Say:  {text}\n        How:  {how}")
            answer = input("    Press Enter, then speak after the beep (s = skip, q = finish)... ").strip().lower()
            if answer in ("s", "q"):
                break
            winsound.Beep(880, 150)
            audio = record(stream, vad, secs, 2.0 if grp in ("Reading", "Free talk") else 1.3)
            winsound.Beep(440, 100)
            why = problem(audio, soft=key == "wake-soft")
            if not why:
                clips[key] = audio
                save_wav(OUT / f"{n:02d}-{key}.wav", audio)
                print("    ✓ got it")
                break
            print(f"    ✗ {why}. Let's try that one again.")
        if answer == "q":
            break
    stream.close()
    pa.terminate()

    print(f"\nMaking your voiceprint from {len(clips)} recordings...")
    if len(clips) < MIN_GOOD:
        print(f"That's not enough (I need at least {MIN_GOOD}), so I kept your old voiceprint. Run it again any time.")
        return
    vid = voiceid.VoiceID()
    old = vid._centroid() if len(vid.anchors) else None
    embs, kept, scores = build(clips, vid)
    if not len(embs):
        print("Something went wrong reading the recordings, so I kept your old voiceprint.")
        return
    dropped = [k for k in scores if k not in kept]
    for k in dropped:
        print(f"  left out '{k}': it didn't sound like the others (match {scores[k]:.2f}): background noise or "
              "a cough, maybe")
    good = [scores[k] for k in kept]
    print(f"  your recordings match each other at {np.mean(good):.2f} on average (lowest {min(good):.2f}); "
          f"JARVIS treats {voiceid.THRESHOLD:.2f} and above as you")
    if old is not None:
        before = float(np.mean(embs @ old))
        print(f"  your old voiceprint matched these recordings at only {before:.2f} on average")
    voiceid.save_profile(embs)
    print(f"\nSaved a new voiceprint from {len(kept)} recordings (the old one is in {voiceid.DIR / 'profile.old.npz'}).")
    if tell_jarvis("voiceid:reload"):
        print("JARVIS is using it now. It keeps fine-tuning it from commands it's sure about.")
    else:
        print("JARVIS isn't running: it'll use the new voiceprint when it starts.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. Your old voiceprint is unchanged.")
    finally:
        tell_jarvis("mic:resume")
    input("\nPress Enter to close this window.")
