"""The guided voice recording (voice_enroll.py) and the voiceprint it makes. No microphone is used: the recordings
are made-up tones and noise, and the voiceprints are random vectors (no real voice is involved)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import tools  # noqa: E402
import voice_enroll  # noqa: E402
import voiceid  # noqa: E402

RATE = 16000


def clip(seconds_of_sound: float, level: float = 6000, silence: float = 1.0, seed: int = 0) -> bytes:
    """Silence, then 'speech' (a noisy tone), then silence, as int16 PCM."""
    rng = np.random.default_rng(seed)
    n = int(seconds_of_sound * RATE)
    t = np.arange(n) / RATE
    sound = level * (0.6 * np.sin(2 * np.pi * 220 * t) + 0.4 * rng.standard_normal(n).clip(-2.5, 2.5) / 2.5)
    quiet = rng.normal(0, 3, int(silence * RATE))
    return np.concatenate([quiet, sound, quiet]).clip(-32768, 32767).astype(np.int16).tobytes()


def unit(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v)


class RecordingCheckTests(unittest.TestCase):
    def test_a_good_recording(self):
        self.assertEqual(voice_enroll.problem(clip(2.0)), "")

    def test_too_short(self):
        self.assertIn("only heard", voice_enroll.problem(clip(0.4)))
        self.assertEqual(voice_enroll.problem(b""), "nothing was recorded")

    def test_too_quiet_unless_asked_to_speak_softly(self):
        soft = clip(2.0, level=900)
        self.assertIn("very quiet", voice_enroll.problem(soft))
        self.assertEqual(voice_enroll.problem(soft, soft=True), "")

    def test_clipped(self):
        self.assertIn("too loud", voice_enroll.problem(clip(2.0, level=60000)))

    def test_the_phrases(self):
        keys = [p[1] for p in voice_enroll.PHRASES]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertGreaterEqual(len(keys), 20)
        self.assertGreaterEqual(len({p[0] for p in voice_enroll.PHRASES}), 8)  # many kinds of speech
        self.assertGreaterEqual(len(keys), voice_enroll.MIN_GOOD + 5)  # (room to skip a few)


class VoiceprintTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        for p in (mock.patch.object(voiceid, "DIR", self.dir),
                  mock.patch.object(voiceid, "PROFILE", self.dir / "profile.npz")):
            p.start()
            self.addCleanup(p.stop)
        rng = np.random.default_rng(1)
        self.me = unit(rng.standard_normal(192))
        self.mine = np.vstack([unit(self.me + 0.35 * unit(rng.standard_normal(192))) for _ in range(14)])
        self.other = unit(rng.standard_normal(192))

    def test_leave_one_out_spots_the_odd_one(self):
        embs = np.vstack([self.mine, self.other])
        scores = voiceid.leave_one_out(embs)
        self.assertGreater(scores[:-1].min(), 0.6)
        self.assertLess(scores[-1], 0.3)

    def test_build_leaves_out_a_bad_recording(self):
        clips = {f"k{i}": b"\0\0" * 160 for i in range(15)}
        vid = mock.Mock()
        vid._embed.side_effect = list(self.mine) + [self.other]
        embs, kept, scores = voice_enroll.build(clips, vid)
        self.assertEqual(len(kept), 14)
        self.assertNotIn("k14", kept)
        self.assertLess(scores["k14"], voice_enroll.OUTLIER)

    def test_save_keeps_the_old_one_and_jarvis_reloads(self):
        vid = voiceid.VoiceID()
        voiceid.save_profile(self.mine[:5])
        voiceid.save_profile(self.mine)
        self.assertTrue((self.dir / "profile.old.npz").exists())
        self.assertTrue(vid.reload())
        self.assertEqual(len(vid.anchors), 14)
        self.assertEqual(len(vid.adapted), 0)
        with mock.patch.object(voiceid, "MODEL", self.dir / "profile.npz"):  # (any existing file: "model present")
            self.assertTrue(vid.active)
            self.assertGreater(float(unit(self.me + 0.3 * self.other) @ vid._centroid()), voiceid.THRESHOLD)
        (self.dir / "profile.npz").write_bytes(b"broken")
        self.assertFalse(vid.reload())
        self.assertEqual(len(vid.anchors), 14)  # (a broken file doesn't wipe the voiceprint in use)

    def test_many_samples_are_kept(self):
        many = np.vstack([self.mine, self.mine, self.mine])  # 42
        voiceid.save_profile(many)
        vid = voiceid.VoiceID()
        self.assertEqual(len(vid.anchors), voiceid.ANCHORS)


class RecordByVoiceTests(unittest.TestCase):
    def test_record_my_voice_again_opens_the_recording(self):
        with mock.patch.object(tools, "VOICE_ID", mock.Mock()), mock.patch.object(tools.subprocess, "Popen") as run:
            out = tools.voice_id("record")
        args = run.call_args[0][0]
        self.assertTrue(args[1].endswith("voice_enroll.py"))
        self.assertIn("new window", out)


if __name__ == "__main__":
    unittest.main()
