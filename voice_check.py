"""Guided microphone check: records a few phrases and shows how well JARVIS hears you.

Run:  .venv\\Scripts\\python.exe voice_check.py
It saves the recordings and a summary to data/voice_check/ so problems can be diagnosed.
JARVIS's wake word is paused while the check runs and switched back on at the end.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time
import wave
import winsound
from pathlib import Path

import numpy as np
import pyaudio
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")
sys.path.insert(0, str(HERE))
import voice  # noqa: E402
from openwakeword.model import Model  # noqa: E402
from openwakeword.vad import VAD  # noqa: E402

OUT = HERE / "data" / "voice_check"
OUT.mkdir(parents=True, exist_ok=True)
RATE, FRAME = 16000, 1280
IPC_PORT = 47653  # the running JARVIS (see jarvis.py)


def tell_jarvis(message: str) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", IPC_PORT), timeout=3) as c:
            c.sendall(message.encode("utf-8"))
        return True
    except OSError:
        return False


STEPS = [
    ("quiet", "Stay QUIET (measuring background noise)", 3),
    ("wake1", 'Say:  "Hey Jarvis"', 4),
    ("wake2", 'Say:  "Hey Jarvis"   (again, the way you normally would)', 4),
    ("wake3", 'Say:  "Hey Jarvis"   (once more, from where you usually sit)', 4),
    ("cmd1", 'Say:  "Hey Jarvis, what\'s the weather in Chennai?"', 6),
    ("cmd2", 'Say:  "Jarvis, open Notepad"', 5),
    ("cmd3", 'Say:  "Remind me in ten minutes to drink water"', 6),
]


def main():
    pa = pyaudio.PyAudio()
    mic = os.environ.get("JARVIS_MIC_INDEX", "").strip()
    info = pa.get_device_info_by_index(int(mic)) if mic.isdigit() else pa.get_default_input_device_info()
    print(f"\nMicrophone: {info['name']}\n")
    oww = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
    vad = VAD()
    kwargs = {"input_device_index": int(mic)} if mic.isdigit() else {}
    stream = pa.open(format=pyaudio.paInt16, channels=1, rate=RATE, input=True, frames_per_buffer=FRAME, **kwargs)
    results = {"mic": info["name"], "steps": []}
    for key, prompt, secs in STEPS:
        input(f"\n>>> {prompt}\n    Press Enter, wait for the beep, then speak... ")
        if key == STEPS[0][0] and tell_jarvis("mic:pause"):
            print("    (JARVIS's wake word is paused until the check ends.)")
            time.sleep(0.5)
        winsound.Beep(880, 150)
        stream.read(stream.get_read_available(), exception_on_overflow=False)  # drop stale audio
        oww.reset()
        vad.reset_states()
        frames, wake, speech, levels = [], [], [], []
        t0 = time.time()
        while time.time() - t0 < secs:
            data = stream.read(FRAME, exception_on_overflow=False)
            a = np.frombuffer(data, dtype=np.int16)
            frames.append(data)
            levels.append(float(np.sqrt(np.mean(a.astype(np.float32) ** 2))))
            wake.append(float(oww.predict(a)["hey_jarvis"]))
            speech.append(float(vad.predict(a, frame_size=640)))
            bar = "#" * min(40, int(levels[-1] / 150))
            print(f"\r    level {levels[-1]:6.0f} |{bar:<40}| wake {wake[-1]:.2f}  ", end="", flush=True)
        winsound.Beep(440, 120)
        audio = b"".join(frames)
        with wave.open(str(OUT / f"{key}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(audio)
        step = {"step": key, "max_wake": round(max(wake), 3), "rms_median": round(float(np.median(levels)), 1),
                "rms_max": round(max(levels), 1),
                "peak": int(np.abs(np.frombuffer(audio, dtype=np.int16)).max()),
                "speech_frames": sum(s >= 0.5 for s in speech)}
        if key != "quiet":
            step["google"] = voice._google(audio)
            step["whisper"] = voice._whisper_or_none(audio)
        results["steps"].append(step)
        print(f"\r    wake score {step['max_wake']:.2f} (needs {voice.WAKE_SENSITIVITY:.2f}) | loudest {step['rms_max']:.0f} "
              f"| speech {step['speech_frames'] * 0.08:.1f}s" + " " * 20)
        if key != "quiet":
            print(f"    Google heard : {step['google']!r}\n    Whisper heard: {step['whisper']!r}")
    stream.close()
    (OUT / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nAll done. Results saved to {OUT}. You can close this tab.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nCheck cancelled.")
    finally:
        tell_jarvis("mic:resume")
