"""The brain's provider chain: which routes exist for which keys (no network calls are made)."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import brain  # noqa: E402

PROVIDER_KEYS = ("GROQ_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "OMNIROUTE_API_KEY", "GEMINI_API_KEY",
                 "OMNIROUTE_MODEL", "OMNIROUTE_URL", "OMNIROUTE_VISION")
ROUTE_SETTINGS = ("JARVIS_BASE_URL", "JARVIS_MODEL", "JARVIS_RESERVE_MODELS", "JARVIS_FALLBACK_MODEL",
                  "JARVIS_VISION", "JARVIS_THINKING", "JARVIS_LOCAL_MODEL", "JARVIS_LOCAL_VISION")


def labels(**env) -> list[str]:
    clean = {k: v for k, v in os.environ.items() if k not in PROVIDER_KEYS + ROUTE_SETTINGS}
    with mock.patch.dict(os.environ, {**clean, "JARVIS_API_KEY": "test", **env}, clear=True):
        return [r.label for r in brain.build_routes()]


class RouteTests(unittest.TestCase):
    def test_openrouter_claude_primary_uses_openrouter_key(self):
        config = {
            "JARVIS_BASE_URL": "https://openrouter.ai/api/v1",
            "JARVIS_MODEL": "anthropic/claude-sonnet-5.5",
            "OPENROUTER_API_KEY": "openrouter-test",
        }
        with mock.patch.dict(os.environ, config, clear=True):
            route = brain.build_routes()[0]

        self.assertEqual(route.label, "openrouter:anthropic/claude-sonnet-5.5")
        self.assertEqual(route.client.api_key, "openrouter-test")
        self.assertTrue(route.vision)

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
        clean = {k: v for k, v in os.environ.items() if k not in PROVIDER_KEYS + ROUTE_SETTINGS}
        with mock.patch.dict(os.environ, {**clean, "JARVIS_API_KEY": "test", "OMNIROUTE_API_KEY": "k",
                                          "OMNIROUTE_URL": "http://127.0.0.1:9999/v1"}, clear=True):
            routes = [r for r in brain.build_routes() if r.name == "omniroute"]
        self.assertEqual(str(routes[0].client.base_url).rstrip("/"), "http://127.0.0.1:9999/v1")

    def test_preferred_route_is_tried_first_without_bypassing_offline_local_mode(self):
        routes = [brain.Route("cloud", None, "cloud-model", True),
                  brain.Route("local", None, "local-model", False, local=True)]
        instance = brain.Brain.__new__(brain.Brain)
        instance.routes = routes
        instance.preferred_route = routes[0].label
        instance._offline_until = 0
        instance.online = lambda: True
        instance.messages = []
        instance._skip = set()
        instance.cancelled = threading.Event()
        instance.local_tools = []
        instance.last_route = ""
        instance._send_hedged = mock.Mock(side_effect=lambda route, _backups: (route, "response"))

        instance._call()
        self.assertIs(instance._send_hedged.call_args.args[0], routes[0])

        instance.online = lambda: False
        instance._send_hedged.reset_mock()
        instance._call()
        self.assertIs(instance._send_hedged.call_args.args[0], routes[1])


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
