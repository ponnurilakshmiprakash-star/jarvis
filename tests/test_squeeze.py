"""Headroom (squeeze.py): big JSON tool results are packed losslessly, everything else passes unchanged, nothing waits
for Headroom to load, and it is set to send and store nothing. Stand-in data only; runs offline."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import squeeze  # noqa: E402

ROWS = json.dumps([{"id": i, "name": f"file_{i}.txt", "size": 1000 + i, "status": "ok" if i != 17 else "error: locked"}
                   for i in range(80)])


class SqueezeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        squeeze._load()  # (in the app this runs in the background at start-up)
        if not squeeze._ready.is_set():
            raise unittest.SkipTest("headroom-ai isn't installed")

    def test_a_big_json_list_is_packed_with_every_row_kept(self):
        packed = squeeze.tool_result("list_files", ROWS, "list my files")
        self.assertLess(len(packed), len(ROWS) * 0.7)
        self.assertIn("file_0.txt", packed)
        self.assertIn("file_79.txt", packed)
        self.assertIn("error: locked", packed)
        self.assertFalse(packed.startswith('"'))  # unwrapped from the JSON string literal
        self.assertIn("\n", packed)

    def test_text_logs_and_phone_screens_pass_unchanged(self):
        prose = "Chennai weather today: partly cloudy, 29 C, light rain later. " * 40
        log = "\n".join(f"10:00:{i % 60:02d} INFO step {i} done" for i in range(150))
        screen = "Done.\n\nScreen now:\n" + "\n".join(f'[{i}] Button "Item {i}"' for i in range(60))
        for text in (prose, log, screen):
            self.assertEqual(squeeze.tool_result("tool", text, "x"), text)

    def test_small_results_are_left_alone(self):
        small = json.dumps([{"a": 1}, {"a": 2}])
        self.assertEqual(squeeze.tool_result("tool", small), small)

    def test_nothing_waits_for_headroom_to_load(self):
        with mock.patch.object(squeeze, "_ready") as ready:
            ready.is_set.return_value = False
            self.assertEqual(squeeze.tool_result("list_files", ROWS), ROWS)

    def test_a_failure_gives_back_the_original(self):
        with mock.patch.object(squeeze, "_compress", side_effect=RuntimeError("boom")):
            self.assertEqual(squeeze.tool_result("list_files", ROWS), ROWS)

    def test_it_is_set_to_send_and_keep_nothing(self):
        for key in ("HEADROOM_OFFLINE", "HEADROOM_STATELESS", "DO_NOT_TRACK"):
            self.assertEqual(os.environ.get(key), "1")
        self.assertEqual(os.environ.get("HEADROOM_TELEMETRY"), "off")
        self.assertEqual(os.environ.get("HEADROOM_CCR_BACKEND"), "memory")


if __name__ == "__main__":
    unittest.main()
