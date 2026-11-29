"""Reply speed: backups for a slow or hung model, no retry wait on an overloaded one, route order, the voice
connection's text escaping, and one quick retry for a web lookup's passing server error. No network calls leave this
laptop: models are stand-ins that sleep, fail or answer, and web pages come from a server on 127.0.0.1."""
from __future__ import annotations

import concurrent.futures
import http.server
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import httpx2 as httpx  # the OpenAI SDK's own HTTP library (3.x), for stand-in error responses
from openai import APIStatusError, InternalServerError, RateLimitError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import brain  # noqa: E402
import tools  # noqa: E402
import voice  # noqa: E402

REQUEST = httpx.Request("POST", "http://test.invalid/v1/chat/completions")


def status_error(cls, code: int, message: str = "test"):
    return cls(message, response=httpx.Response(code, request=REQUEST), body=None)


def route(name: str, model: str, client=None, vision: bool = True, **kw) -> brain.Route:
    return brain.Route(name, client if client is not None else object(), model, vision, **kw)


class FakeBrain:
    """Just enough of brain.Brain for _send_hedged and _call, with _send replaced by per-route behaviour."""

    def __init__(self, behaviour: dict):
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        self.cancelled = threading.Event()
        self.behaviour = behaviour
        self.asked: list[str] = []

    def _send(self, r):
        self.asked.append(r.label)
        return self.behaviour[r.label]()

    _send_hedged = brain.Brain._send_hedged


class HedgeTests(unittest.TestCase):
    def setUp(self):
        self.release = threading.Event()  # lets "hung" models finish when the test ends
        patches = [mock.patch.object(brain, "HEDGE_AFTER", 0.05), mock.patch.object(brain, "HEDGE_AGAIN", 0.3)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.release.set)

    def hang(self):
        self.release.wait(10)
        return "too late"

    def test_a_backup_that_fails_at_once_hands_over_to_the_next(self):
        """2026-11-27 14:07: the hung model's only backup was rejected (413) and JARVIS then waited 60 s."""
        main, groq, reserve = route("gemini", "smart"), route("groq", "small"), route("gemini", "lite")
        fb = FakeBrain({main.label: self.hang,
                        groq.label: lambda: (_ for _ in ()).throw(status_error(APIStatusError, 413, "too large")),
                        reserve.label: lambda: "answer"})
        started = time.time()
        winner, response = fb._send_hedged(main, [groq, reserve])
        self.assertEqual((winner.label, response), (reserve.label, "answer"))
        self.assertLess(time.time() - started, 1.0)
        self.assertGreater(groq.down_until, time.time() + 200)  # rested, so the next request doesn't ask it again

    def test_another_backup_is_asked_when_the_first_is_slow_too(self):
        main, slow, fast = route("a", "m1"), route("b", "m2"), route("c", "m3")
        fb = FakeBrain({main.label: self.hang, slow.label: self.hang, fast.label: lambda: "answer"})
        winner, response = fb._send_hedged(main, [slow, fast])
        self.assertEqual(winner.label, fast.label)
        self.assertEqual(fb.asked, [main.label, slow.label, fast.label])

    def test_a_quick_answer_asks_no_backup(self):
        main, backup = route("a", "m1"), route("b", "m2")
        fb = FakeBrain({main.label: lambda: "answer", backup.label: lambda: "unused"})
        self.assertEqual(fb._send_hedged(main, [backup])[1], "answer")
        self.assertEqual(fb.asked, [main.label])

    def test_a_main_route_that_fails_fast_raises_its_own_error(self):
        main, backup = route("a", "m1"), route("b", "m2")
        err = status_error(RateLimitError, 429)
        fb = FakeBrain({main.label: lambda: (_ for _ in ()).throw(err), backup.label: lambda: "unused"})
        with self.assertRaises(RateLimitError):
            fb._send_hedged(main, [backup])
        self.assertEqual(fb.asked, [main.label])  # the failover in _call handles it, with its circuit breaker

    def test_at_most_hedge_max_backups(self):
        main = route("a", "m0")
        backups = [route(f"b{i}", f"m{i + 1}") for i in range(5)]
        fb = FakeBrain({r.label: (lambda: (_ for _ in ()).throw(status_error(InternalServerError, 503)))
                        for r in backups})
        fb.behaviour[main.label] = lambda: (time.sleep(0.6), "slow answer")[1]
        winner, _ = fb._send_hedged(main, backups)
        self.assertEqual(winner.label, main.label)
        self.assertEqual(len(fb.asked) - 1, brain.HEDGE_MAX)

    def test_how_long_each_took_is_noted(self):
        main, backup = route("a", "m1"), route("b", "m2")
        fb = FakeBrain({main.label: self.hang, backup.label: lambda: "answer"})
        fb._send_hedged(main, [backup])
        self.assertGreater(backup.speed, 0)
        self.assertGreaterEqual(main.speed, brain.HEDGE_AFTER)  # still thinking when the backup answered
        self.assertLess(backup.speed, main.speed)


class BackupChoiceTests(unittest.TestCase):
    def test_other_providers_first_then_other_models_and_never_scarce_or_local(self):
        gemini, groq = object(), object()
        main = route("gemini", "lite", gemini)
        smart = route("gemini", "smart", gemini, hedge=False)
        reserve = route("gemini", "reserve", gemini)
        text_only = route("groq", "gpt", groq, vision=False)
        down = route("openrouter", "free", down_until=time.time() + 60)
        local = route("local", "qwen", local=True)
        got = brain._backups([reserve, smart, text_only, down, local], main, needs_vision=False)
        self.assertEqual([r.label for r in got], [text_only.label, reserve.label])
        got = brain._backups([reserve, smart, text_only, down, local], main, needs_vision=True)
        self.assertEqual([r.label for r in got], [reserve.label])  # a screenshot needs a model that can see

    def test_the_quickest_lately_are_asked_first(self):
        """2026-11-29: the first backup was nearly always Groq, which its small free tier had just rate-limited,
        while the reserve Gemini model answered in about a second."""
        gemini, groq = object(), object()
        main = route("gemini", "lite", gemini)
        reserve = route("gemini", "reserve", gemini, speed=1.2)
        fast = route("groq", "gpt", groq, speed=0.7)
        slow = route("omniroute", "jarvis", speed=4.0)
        new = route("openrouter", "free")  # not measured yet
        got = brain._backups([reserve, fast, slow, new], main, needs_vision=False)
        self.assertEqual([r.label for r in got], [fast.label, reserve.label, new.label, slow.label])

    def test_speed_is_a_moving_average_and_one_hang_counts_as_30_s(self):
        r = route("a", "m")
        brain._note_speed(r, 1.0)
        self.assertEqual(r.speed, 1.0)
        brain._note_speed(r, 2.0)
        self.assertAlmostEqual(r.speed, 1.3)
        brain._note_speed(r, 600.0)
        self.assertAlmostEqual(r.speed, 0.7 * 1.3 + 0.3 * 30)


class FailoverTests(unittest.TestCase):
    def test_an_overloaded_model_hands_over_without_a_retry_wait(self):
        first, second = route("gemini", "lite"), route("groq", "gpt")
        b = FakeBrain({})
        b.routes, b.messages, b._skip, b.last_route, b.local_tools = [first, second], [], set(), None, []
        b.offline = lambda: False
        b.on_status = lambda s: None

        def send_hedged(r, backups):
            if r is first:
                raise status_error(InternalServerError, 503, "overloaded")
            return r, "answer"
        b._send_hedged = send_hedged
        started = time.time()
        self.assertEqual(brain.Brain._call(b), "answer")
        self.assertLess(time.time() - started, 1.0)  # used to sleep 2 s and ask the overloaded model again
        self.assertGreater(first.down_until, time.time() + 20)


class RouteOrderTests(unittest.TestCase):
    def test_the_fast_reserve_model_comes_before_the_scarce_smart_one(self):
        keys = ("GROQ_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "OMNIROUTE_API_KEY", "GEMINI_API_KEY",
                "JARVIS_FALLBACK_MODEL", "JARVIS_RESERVE_MODELS", "JARVIS_BASE_URL", "JARVIS_MODEL")
        clean = {k: v for k, v in os.environ.items() if k not in keys}
        with mock.patch.dict(os.environ, {**clean, "JARVIS_API_KEY": "test"}, clear=True):
            routes = brain.build_routes()
        names = [r.model for r in routes]
        self.assertEqual(names[:3], ["gemini-3.1-flash-lite", "gemini-flash-lite-latest", brain.SMART_MODEL])
        self.assertFalse(next(r for r in routes if r.model == brain.SMART_MODEL).hedge)

    def test_an_older_env_main_model_keeps_the_other_as_its_reserve(self):
        """A .env that still names Flash Lite "latest" as the main model must not lose 3.1 Flash Lite."""
        keys = ("GROQ_API_KEY", "OPENROUTER_API_KEY", "MISTRAL_API_KEY", "OMNIROUTE_API_KEY", "GEMINI_API_KEY",
                "JARVIS_FALLBACK_MODEL", "JARVIS_RESERVE_MODELS", "JARVIS_BASE_URL")
        clean = {k: v for k, v in os.environ.items() if k not in keys}
        env = {**clean, "JARVIS_API_KEY": "test", "JARVIS_MODEL": "gemini-flash-lite-latest"}
        with mock.patch.dict(os.environ, env, clear=True):
            names = [r.model for r in brain.build_routes()]
        self.assertEqual(names[:2], ["gemini-flash-lite-latest", "gemini-3.1-flash-lite"])


class PromptAndToolTests(unittest.TestCase):
    def test_general_knowledge_is_answered_without_a_search(self):
        """2026-11-29: "who wrote Hamlet" and "why is the sky blue" each went to web_search first (+2-4 s)."""
        rule = brain._LOOKUP_RULE.search(brain.PROMPT).group(0)
        self.assertIn("general knowledge", rule)  # (so offline, the whole rule is swapped for the offline one)
        self.assertIn("without tools", rule)

    def test_tools_from_the_last_few_requests_stay_offered(self):
        """2026-11-29: "show me the graph", two questions after a YouTube report, needed a more_tools round trip."""
        msgs = [{"role": "user", "content": "report on YouTube"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "youtube_studio"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "report"},
                {"role": "assistant", "content": "112 views."}]
        for q in ("how many views did it get", "did the limit reach", "show me the graph"):
            msgs += [{"role": "user", "content": q}, {"role": "assistant", "content": "ok"}]
        fake = mock.Mock(messages=msgs[:-1])
        self.assertIn("youtube_studio", brain.Brain._recent_tools(fake))
        fake.messages = msgs + [{"role": "user", "content": "what's the weather"}]
        self.assertNotIn("youtube_studio", brain.Brain._recent_tools(fake))

    def test_a_follow_up_in_the_owners_voice_says_so(self):
        """2026-11-29: "has the three videos limit reached", in the owner's voice right after a YouTube report,
        got <silent>."""
        b = brain.Brain.__new__(brain.Brain)
        b.cancelled, b._tools_version, b.history, b._notes = threading.Event(), tools.VERSION, None, []
        b.messages = []
        with mock.patch.object(brain.Brain, "_loop", return_value="<silent>"):
            b.ask("has the three videos limit reached", origin="follow_up", owner_voice=True)
            b.ask("so anyway", origin="follow_up")
        self.assertIn("[No wake word, owner's voice] has the three", b.messages[0]["content"])
        self.assertIn("] [No wake word] so anyway", b.messages[1]["content"])
        self.assertIn("[No wake word, owner's voice] means", brain.PROMPT)


class ReplyTextTests(unittest.TestCase):
    def test_reasoning_notes_are_dropped(self):
        self.assertEqual(brain.drop_thinking("<think>hmm</think>\nCanberra, sir."), "Canberra, sir.")
        self.assertEqual(brain.drop_thinking("they mean the film...</think>\n\nIt's a film, sir."), "It's a film, sir.")
        self.assertEqual(brain.drop_thinking("<think>still deciding"), "")
        self.assertEqual(brain.drop_thinking("No notes here."), "No notes here.")

    def test_voice_text_is_escaped_for_ssml(self):
        self.assertEqual(voice.ssml_safe("<silent"), "&lt;silent")
        self.assertEqual(voice.ssml_safe("R&D at 5 > 4"), "R&amp;D at 5 &gt; 4")


class FlakyPage(http.server.BaseHTTPRequestHandler):
    """Answers each path's queued status codes in turn (then 200 "ok"), counting requests."""
    plan: dict = {}
    hits: dict = {}

    def _answer(self):
        FlakyPage.hits[self.path] = FlakyPage.hits.get(self.path, 0) + 1
        queue = FlakyPage.plan.get(self.path, [])
        code = queue.pop(0) if queue else 200
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"ok" if code == 200 else b"error")

    do_GET = do_POST = _answer

    def log_message(self, *args):
        pass


class WebRetryTests(unittest.TestCase):
    """2026-11-28 19:07: the weather service answered 503 once; JARVIS then spent 9 s searching the web instead."""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FlakyPage)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FlakyPage.plan, FlakyPage.hits = {}, {}

    def test_a_passing_server_error_is_tried_once_more(self):
        FlakyPage.plan["/weather"] = [503]
        self.assertEqual(tools._http(self.base + "/weather"), "ok")
        self.assertEqual(FlakyPage.hits["/weather"], 2)

    def test_it_gives_up_after_one_retry(self):
        FlakyPage.plan["/down"] = [503, 503, 503]
        with self.assertRaises(urllib.error.HTTPError):
            tools._http(self.base + "/down")
        self.assertEqual(FlakyPage.hits["/down"], 2)

    def test_not_found_and_posts_are_not_retried(self):
        FlakyPage.plan["/missing"] = [404]
        with self.assertRaises(urllib.error.HTTPError):
            tools._http(self.base + "/missing")
        FlakyPage.plan["/form"] = [503]
        with self.assertRaises(urllib.error.HTTPError):
            tools._http(self.base + "/form", data={"q": "test"})
        self.assertEqual((FlakyPage.hits["/missing"], FlakyPage.hits["/form"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
