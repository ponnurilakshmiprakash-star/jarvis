"""The brain's provider chain: which routes exist for which keys (no network calls are made)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import brain  # noqa: E402

PROVIDER_KEYS = ("GROQ_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "OMNIROUTE_API_KEY", "GEMINI_API_KEY",
                 "OMNIROUTE_MODEL", "OMNIROUTE_URL", "OMNIROUTE_VISION")


def labels(**env) -> list[str]:
    clean = {k: v for k, v in os.environ.items() if k not in PROVIDER_KEYS}
    with mock.patch.dict(os.environ, {**clean, "JARVIS_API_KEY": "test", **env}, clear=True):
        return [r.label for r in brain.build_routes()]


class RouteTests(unittest.TestCase):
    def test_free_gemini_first_and_local_last(self):
        got = labels()
        self.assertEqual(got[0], "gemini:" + brain.DEFAULT_MODEL)
        self.assertTrue(got[-1].startswith("local:"))

    def test_omniroute_only_with_a_key(self):
        self.assertFalse(any(x.startswith("omniroute:") for x in labels()))
        got = labels(OMNIROUTE_API_KEY="k")
        self.assertIn("omniroute:jarvis", got)
        first_local = next(i for i, x in enumerate(got) if x.startswith("local:"))
        self.assertLess(got.index("omniroute:jarvis"), first_local)  # cloud backups before the laptop's own model

    def test_omniroute_model_and_url_overrides(self):
        got = labels(OMNIROUTE_API_KEY="k", OMNIROUTE_MODEL="fast-free,jarvis")
        self.assertIn("omniroute:fast-free", got)
        self.assertIn("omniroute:jarvis", got)
        clean = {k: v for k, v in os.environ.items() if k not in PROVIDER_KEYS}
        with mock.patch.dict(os.environ, {**clean, "JARVIS_API_KEY": "test", "OMNIROUTE_API_KEY": "k",
                                          "OMNIROUTE_URL": "http://127.0.0.1:9999/v1"}, clear=True):
            routes = [r for r in brain.build_routes() if r.name == "omniroute"]
        self.assertEqual(str(routes[0].client.base_url).rstrip("/"), "http://127.0.0.1:9999/v1")


if __name__ == "__main__":
    unittest.main()
