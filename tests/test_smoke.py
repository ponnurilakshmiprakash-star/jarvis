"""Starts the real app in its self-test mode (--smoke) and checks it comes up and shuts down cleanly.

Smoke mode never opens the microphone, plays no sound, doesn't start Telegram, the cloud, answering mode or the
YouTube autopilot, and doesn't change settings or startup, so it is safe to run while JARVIS itself is running.
Set JARVIS_SKIP_SMOKE=1 to skip it.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECONDS = 12


@unittest.skipIf(os.environ.get("JARVIS_SKIP_SMOKE"), "JARVIS_SKIP_SMOKE is set")
class SmokeTest(unittest.TestCase):
    def test_app_starts_and_quits_cleanly(self):
        log_path = Path(tempfile.gettempdir()) / f"jarvis_smoke_{os.getpid()}.log"
        log_path.unlink(missing_ok=True)
        env = dict(os.environ, JARVIS_LOG_FILE=str(log_path), PYTHONIOENCODING="utf-8")
        started = time.time()
        r = subprocess.run([sys.executable, "jarvis.py", "--smoke", str(SECONDS), "--background"], cwd=ROOT,
                           env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=SECONDS + 90)
        took = time.time() - started
        log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        tail = (r.stdout + r.stderr + "\n--- log ---\n" + log)[-4000:]
        self.assertEqual(r.returncode, 0, tail)
        self.assertIn("JARVIS starting", log, tail)
        self.assertIn("quitting", log, tail)
        bad = [line for line in log.splitlines() if re.search(r" (ERROR|CRITICAL) ", line)]
        self.assertEqual(bad, [], "\n".join(bad[:20]))
        self.assertLess(took, SECONDS + 60, f"start + shutdown took {took:.0f} s")
        log_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
