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


class OmniRouteStartTests(unittest.TestCase):
    def test_helper_env_leaves_out_keys_and_tokens(self):
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "x", "TELEGRAM_BOT_TOKEN": "y", "SOME_SECRET": "z",
                                          "PATH_EXTRA": "keep"}):
            env = brain.helper_env({"PORT": "20128"})
        for gone in ("GROQ_API_KEY", "TELEGRAM_BOT_TOKEN", "SOME_SECRET"):
            self.assertNotIn(gone, env)
        self.assertEqual(env["PATH_EXTRA"], "keep")
        self.assertEqual(env["PORT"], "20128")

    def test_only_starts_for_this_laptop(self):
        self.assertTrue(brain._is_loopback("http://localhost:20128/v1"))
        self.assertTrue(brain._is_loopback("http://127.0.0.1:20128/v1"))
        self.assertFalse(brain._is_loopback("https://example.com/v1"))
        with mock.patch.object(brain, "_omniroute_cmd", return_value=["node", "x.mjs", "serve"]), \
                mock.patch.object(brain.subprocess, "Popen") as popen, \
                mock.patch.object(brain, "_omniroute_started", 0.0):
            self.assertFalse(brain.start_omniroute("https://example.com/v1"))
            popen.assert_not_called()

    def test_start_passes_localhost_only_settings(self):
        with mock.patch.object(brain, "_omniroute_cmd", return_value=["node", "x.mjs", "serve"]), \
                mock.patch.object(brain.subprocess, "Popen") as popen, \
                mock.patch.object(brain, "_omniroute_started", 0.0), \
                mock.patch.dict(os.environ, {"GROQ_API_KEY": "x"}):
            self.assertTrue(brain.start_omniroute("http://localhost:20999/v1"))
        env = popen.call_args.kwargs["env"]
        self.assertEqual((env["OMNIROUTE_SERVER_HOST"], env["HOST"], env["PORT"]), ("127.0.0.1", "127.0.0.1", "20999"))
        self.assertNotIn("GROQ_API_KEY", env)

    def test_status_is_none_when_nothing_listens(self):
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()  # a port nobody is listening on
        route = brain.Route("omniroute", brain.OpenAI(api_key="k", base_url=f"http://127.0.0.1:{port}/v1"), "jarvis",
                            False)
        self.assertIsNone(brain._omniroute_status(route))


if __name__ == "__main__":
    unittest.main()
