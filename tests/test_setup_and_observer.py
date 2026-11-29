"""JARVIS Setup (setup_advisor.py) and the task observer (task_observer.py): the usage profile finds repeated requests
and their usual time, the instructions load without their front matter, corrections and repeats are noticed, private
exchanges keep no words, and a review only proposes. Made-up data in a temporary folder; no model is called."""
from __future__ import annotations

import datetime as _dt
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import setup_advisor  # noqa: E402
import task_observer  # noqa: E402
import tools  # noqa: E402,F401  (tools_extra needs it loaded first)
import tools_extra  # noqa: E402


def exchange(day_offset: int, hour: int, text: str, origin: str = "user") -> dict:
    t = (_dt.datetime.now() - _dt.timedelta(days=day_offset)).replace(hour=hour, minute=5, second=0, microsecond=0)
    return {"t": t.isoformat(timespec="seconds"), "origin": origin, "user": text, "reply": "Done."}


class SetupAdvisorTests(unittest.TestCase):
    def test_a_request_is_reduced_to_its_gist(self):
        self.assertEqual(setup_advisor.normal("[No wake word] Jarvis, can you tell me the weather?"),
                         setup_advisor.normal("tell me the weather"))

    def test_repeated_requests_with_their_usual_time(self):
        entries = [exchange(d, 7, "Jarvis what's the weather in Chennai") for d in range(1, 9)]
        entries += [exchange(d, 21, "play some lofi music") for d in (1, 2, 3)]
        entries += [exchange(1, 12, "who wrote hamlet")]
        reps = setup_advisor.repeated(entries)
        self.assertEqual(reps[0]["gist"], "what's the weather in chennai")
        self.assertEqual((reps[0]["count"], reps[0]["days"], reps[0]["hour"]), (8, 8, 7))
        self.assertEqual([r["gist"] for r in reps], ["what's the weather in chennai", "play some lofi music"])

    def test_the_profile_carries_evidence_and_what_is_set_up(self):
        entries = [exchange(d, 7, "what's the weather") for d in range(1, 6)]
        text = setup_advisor.profile(entries=entries, tools_used=[("get_weather", 5)],
                                     setup=["- Routines: (none)", "- Google account (email, calendar): not connected"])
        self.assertIn('"what\'s the weather" x5 on 5 days, usually around 7 am', text)
        self.assertIn("get_weather 5", text)
        self.assertIn("Google account (email, calendar): not connected", text)

    def test_tool_counts_come_from_the_log_names_only(self):
        log = Path(tempfile.mkdtemp()) / "jarvis.log"
        log.write_text("x INFO tool web_search({'query': 'a'}) -> y\nx INFO tool web_search(...) -> z\n"
                       "x INFO tool open_app({}) -> ok\nx INFO reply: hi\n", encoding="utf-8")
        self.assertEqual(setup_advisor.tool_counts([log]), [("web_search", 2), ("open_app", 1)])

    def test_recommend_loads_the_adapted_instructions_and_the_profile(self):
        with mock.patch.object(setup_advisor, "profile", return_value="Usage profile: stand-in"):
            text = tools_extra.jarvis_setup("recommend", focus="routines")
        self.assertIn("JARVIS Automation Recommender", text)
        self.assertNotIn("name: jarvis-automation-recommender", text)  # front matter dropped
        self.assertNotIn("Apache", text)                                # change notice dropped
        self.assertIn("Read-only", text)
        self.assertIn("Usage profile: stand-in", text)
        self.assertIn("The owner asked about: routines", text)

    def test_the_pack_keeps_its_licence_and_change_notice(self):
        pack = ROOT / "jarvis-setup-skill"
        self.assertIn("Apache License", (pack / "LICENSE").read_text(encoding="utf-8"))
        self.assertIn("What was changed", (pack / "README.md").read_text(encoding="utf-8"))

    def test_both_tools_are_registered(self):
        names = {t["name"] for t in tools_extra.TOOLS}
        self.assertTrue({"jarvis_setup", "task_observer"} <= names)
        self.assertIn("jarvis_setup", tools_extra.FUNCTIONS)


class ObserverTests(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp(prefix="jarvis_observer_test_"))
        patches = [mock.patch.object(task_observer, "FILE", d / "observations.jsonl"),
                   mock.patch.object(task_observer, "STATE", d / "state.json"),
                   mock.patch.object(task_observer, "REPORT", d / "report.md"),
                   mock.patch.object(task_observer, "ENABLED", True),
                   mock.patch.object(task_observer, "_last", {})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def kinds(self) -> list[str]:
        return [e["kind"] for e in task_observer._load()]

    def test_a_correction_of_the_last_answer_is_noticed(self):
        task_observer.answered("weather in Salem", "It's 31 C in Chennai.", "user", ["get_weather"], 1.2)
        task_observer.heard("no, I meant Salem not Chennai", "user")
        [entry] = task_observer._load()
        self.assertEqual((entry["kind"], entry["area"]), ("correction", "get_weather"))
        self.assertIn("I meant Salem", entry["detail"])
        self.assertEqual(entry["said"], "weather in Salem")

    def test_a_polite_no_is_not_a_correction(self):
        task_observer.answered("anything else?", "Shall I play music?", "user", [], 1.0)
        task_observer.heard("no thanks", "user")
        self.assertEqual(self.kinds(), [])

    def test_the_same_request_again_is_a_retry(self):
        task_observer.answered("open spotify", "Opened.", "user", ["open_app"], 1.0)
        task_observer.heard("Jarvis, open Spotify", "user")
        self.assertEqual(self.kinds(), ["retry"])

    def test_a_late_no_is_not_tied_to_the_old_answer(self):
        task_observer.answered("weather", "Sunny.", "user", ["get_weather"], 1.0)
        task_observer._last["t"] = time.time() - task_observer.CORRECT_SECONDS - 5
        task_observer.heard("no, I meant tomorrow", "user")
        self.assertEqual(self.kinds(), [])

    def test_failed_stuck_and_slow_requests_and_tool_errors(self):
        task_observer.answered("a", "The AI servers are overloaded.", "user", [], 3, failed=True)
        task_observer.answered("b", "That took a lot of steps.", "user", ["click_text"] * 9, 60, stuck=True)
        task_observer.answered("c", "Here.", "user", ["web_search", "read_webpage"], 31)
        task_observer.answered("d", "Here.", "user", ["web_search"], 2)  # quick and fine: nothing
        task_observer.tool_failed("read_webpage", "TimeoutError: timed out", "user", "read that page")
        self.assertEqual(self.kinds(), ["failed", "stuck", "slow", "tool_error"])

    def test_guests_and_background_jobs_are_not_observed(self):
        task_observer.answered("x", "y", "guest", [], 99, failed=True)
        task_observer.answered("x", "y", "background", [], 99, failed=True)
        self.assertEqual(self.kinds(), [])

    def test_private_exchanges_keep_no_words(self):
        task_observer.answered("read my WhatsApp from Priya", "Priya says the meeting moved.", "user",
                               ["whatsapp_read_chat"], 25)
        [entry] = task_observer._load()
        self.assertEqual((entry["said"], entry["reply"]), ("", ""))
        self.assertEqual(entry["tools"], ["whatsapp_read_chat"])
        task_observer.tool_failed("read_email", "Error: secret subject line", "user", "read my email")
        self.assertNotIn("secret", json.dumps(task_observer._load()))

    def test_review_groups_proposes_and_resolves(self):
        for _ in range(3):
            task_observer.answered("weather in Salem", "Chennai: 31 C.", "user", ["get_weather"], 1)
            task_observer.heard("no, I said Salem", "user")
        text = tools_extra.task_observer("review")
        self.assertIn("Reviewing observations", text)
        self.assertIn("Nothing changes until the owner says yes", text)
        self.assertIn("correction / get_weather: 3 time(s)", text)
        self.assertNotIn("name: jarvis-task-observer-review", text)
        ids = ",".join(str(e["id"]) for e in task_observer._load())
        self.assertIn("Marked 3", tools_extra.task_observer("resolve", ids=ids))
        self.assertEqual(task_observer.open_items(), [])

    def test_a_report_for_claude_code_carries_the_evidence(self):
        task_observer.tool_failed("read_webpage", "TimeoutError", "user", "read it")
        self.assertIn("Saved to", tools_extra.task_observer("report", text="Retry read_webpage once on a timeout."))
        report = task_observer.REPORT.read_text(encoding="utf-8")
        self.assertIn("Retry read_webpage once", report)
        self.assertIn("tool_error / read_webpage", report)

    def test_a_week_of_open_observations_earns_a_mention(self):
        self.assertFalse(task_observer.due_for_review())
        for i in range(task_observer.NUDGE_AT):
            task_observer.tool_failed("web_search", f"error {i}", "user", "x")
        self.assertTrue(task_observer.due_for_review())
        tools_extra.task_observer("review")
        self.assertFalse(task_observer.due_for_review())

    def test_the_pack_keeps_its_attribution(self):
        readme = (ROOT / "task-observer-skill" / "README.md").read_text(encoding="utf-8")
        self.assertIn("Eoghan Henn", readme)
        self.assertIn("CC BY 4.0", readme)
        self.assertIn("Attribution 4.0", (ROOT / "task-observer-skill" / "LICENSE").read_text(encoding="utf-8"))


class BrainHookTests(unittest.TestCase):
    def test_the_observer_hooks_are_in_place(self):
        source = (ROOT / "brain.py").read_text(encoding="utf-8")
        for hook in ("task_observer.heard(", "task_observer.answered(", "task_observer.tool_failed(",
                     "squeeze.tool_result(", "conversations.related("):
            self.assertIn(hook, source)


if __name__ == "__main__":
    unittest.main()
