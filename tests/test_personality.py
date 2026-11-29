"""JARVIS's personality: emotional intelligence (empathy.py), the Claude-like character and the Python runner
(code_runner.py), and Ultron, the offline persona (persona.py, his voice and his red HUD). Made-up sentences and a
temporary folder; no model is called and nothing is spoken."""
from __future__ import annotations

import datetime as _dt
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

import brain  # noqa: E402
import code_runner  # noqa: E402
import empathy  # noqa: E402
import hud  # noqa: E402
import memory_keeper  # noqa: E402
import messaging  # noqa: E402
import persona  # noqa: E402
import voice_fx  # noqa: E402

NOW = _dt.datetime(2026, 12, 6, 10, 0)


class TempFiles(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp(prefix="jarvis_personality_test_"))
        patches = [mock.patch.object(empathy, "MOODS_FILE", d / "moods.jsonl"),
                   mock.patch.object(empathy, "CHECKINS_FILE", d / "checkins.json"),
                   mock.patch.object(empathy, "STATE_FILE", d / "empathy.json"),
                   mock.patch.object(empathy, "ENABLED", True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class ReadingTests(unittest.TestCase):
    def check(self, text, mood, **kw):
        self.assertEqual(empathy.read(text, **kw).mood, mood, text)

    def test_moods_from_words(self):
        self.check("ugh, exam tomorrow and nothing is going in", "stressed")
        self.check("I'm so worried about the interview", "stressed")
        self.check("feeling really low today, my cat passed away", "sad")
        self.check("this stupid laptop, I'm so annoyed", "angry")
        self.check("so tired, haven't slept at all", "tired")
        self.check("I have a fever and a headache", "unwell")
        self.check("nobody cares, I feel so alone", "lonely")
        self.check("I PASSED the exam!!", "happy")
        self.check("semma movie da", "happy")
        self.check("thank you so much, you saved me", "grateful")

    def test_plain_requests_and_negations_carry_no_mood(self):
        for text in ("open notepad", "what's the weather in Chennai", "I'm not sad, just bored", "no stress at all"):
            self.check(text, "")

    def test_shouting_and_repeated_corrections(self):
        self.check("WHY IS THIS NOT WORKING!!", "angry")
        self.check("play the next one", "frustrated", frustrated_hint=True)

    def test_intensity_grows_with_emphasis(self):
        self.assertLess(empathy.read("a bit worried").intensity, empathy.read("I'm SO stressed and worried!!").intensity)

    def test_distress_is_recognised(self):
        for text in ("I want to die", "sometimes I think about killing myself", "there's no reason to live"):
            self.check(text, "crisis")


class NoteTests(TempFiles):
    def test_a_mood_note_says_how_to_answer_and_logs_the_label_only(self):
        text, offered = empathy.note("I'm so stressed about my exam", "user", now=NOW)
        self.assertIn("They sound", text)
        self.assertIn("stressed", text)
        self.assertIn("No jokes", text)
        self.assertIsNone(offered)
        [entry] = [json.loads(line) for line in empathy.MOODS_FILE.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(set(entry), {"t", "mood"})  # never the words

    def test_guests_and_background_jobs_are_not_read(self):
        for origin in ("guest", "background", "routine"):
            self.assertEqual(empathy.note("I'm so stressed", origin, now=NOW), ("", None))

    def test_distress_always_gets_the_helpline_even_when_turned_off(self):
        with mock.patch.object(empathy, "ENABLED", False):
            text, _ = empathy.note("I want to die", "user", now=NOW)
        self.assertIn(empathy.HELPLINE, text)
        self.assertIn("safe", text)

    def test_a_low_mood_on_several_days_is_raised_once_a_day(self):
        for days in (1, 2, 3):
            empathy._log_mood("stressed", NOW - _dt.timedelta(days=days))
        first, _ = empathy.note("so stressed again", "user", now=NOW)
        again, _ = empathy.note("still stressed", "user", now=NOW)
        self.assertIn("on 4 of the last 7 days", first)
        self.assertNotIn("of the last 7 days", again)

    def test_a_check_in_after_the_event_until_it_is_asked(self):
        self.assertTrue(empathy.add_checkin("2026-12-05", "the maths exam"))
        self.assertFalse(empathy.add_checkin("2026-12-05", "The maths exam"))  # a duplicate
        early, offered = empathy.note("good morning", "user", now=NOW.replace(day=4))
        self.assertIsNone(offered)
        text, offered = empathy.note("good morning", "user", now=NOW)
        self.assertIn("the maths exam on Saturday 05 December", text)
        empathy.after_reply("Morning! How did the maths exam go?", offered)
        self.assertEqual(empathy.note("hello", "user", now=NOW), ("", None))

    def test_an_unasked_check_in_gives_up_after_three_tries_or_a_week(self):
        empathy.add_checkin("2026-12-05", "the interview")
        for _ in range(empathy.CHECKIN_TRIES):
            _, offered = empathy.note("hi", "user", now=NOW)
            empathy.after_reply("Hello.", offered)
        self.assertIsNone(empathy.note("hi", "user", now=NOW)[1])
        empathy.add_checkin("2026-11-20", "the match")
        self.assertIsNone(empathy.note("hi", "user", now=NOW)[1])

    def test_no_check_in_while_they_are_angry(self):
        empathy.add_checkin("2026-12-05", "the maths exam")
        self.assertIsNone(empathy.note("this is so annoying, I hate this", "user", now=NOW)[1])

    def test_the_memory_keeper_picks_out_events_to_ask_about(self):
        batch = [{"t": "2026-12-01T10:00:00", "user": "my maths exam is on friday", "reply": "Good luck."}]
        memory = mock.Mock(facts=[])
        memory_keeper.apply(memory, {"facts": [], "days": {}, "checkins": [
            {"date": "2026-12-05", "about": "the maths exam"}, {"date": "2025-01-01", "about": "old"}]}, batch)
        self.assertEqual([c["about"] for c in empathy.checkins()], ["the maths exam"])


class CharacterTests(unittest.TestCase):
    def test_the_prompt_has_character_and_feeling_and_the_helpline(self):
        self.assertIn("# Character", brain.PROMPT)
        self.assertIn("# Emotional intelligence", brain.PROMPT)
        self.assertIn("run_python", brain.PROMPT)
        b = brain.Brain.__new__(brain.Brain)
        b.guest, b._recall, b._query, b._feel = False, "", "", "\n# How the owner seems right now\n- stand-in\n"
        b.memory, b.routines = None, None
        with mock.patch.object(messaging, "prompt_context", lambda: ""), \
                mock.patch.object(brain, "_live_state", lambda: ""):
            text = b.system_prompt()
            self.assertIn(empathy.HELPLINE, text)
            self.assertTrue(text.rstrip().endswith("- stand-in"))
            b.guest = True
            self.assertNotIn("stand-in", b.system_prompt())


class RunPythonTests(unittest.TestCase):
    def test_exact_answers_and_the_last_value(self):
        self.assertEqual(code_runner.run_python("x = 240 * 0.15\nx"), "36.0")
        self.assertEqual(code_runner.run_python("print(sum(range(101)))"), "5050")
        self.assertEqual(code_runner.run_python("```python\nimport numpy as np\nint(np.arange(5).sum())\n```"), "10")

    def test_unsafe_code_is_refused_before_it_runs(self):
        for code in ("import subprocess\nsubprocess.run('dir')", "import socket", "import requests",
                     "import os\nos.remove('x')", "open('x.txt', 'w').write('hi')", "eval('1+1')",
                     "import pandas as pd\npd.DataFrame().to_csv('x.csv')", "from pathlib import Path\n"
                     "Path('x').write_text('a')", "import pyautogui", "().__class__.__bases__"):
            self.assertTrue(code_runner.run_python(code).startswith("Not run:"), code)

    def test_reading_a_file_is_fine(self):
        f = Path(tempfile.mkdtemp()) / "notes.txt"
        f.write_text("one two three", encoding="utf-8")
        self.assertEqual(code_runner.run_python(f"len(open(r'{f}').read().split())"), "3")

    def test_errors_and_endless_loops_come_back_as_text(self):
        self.assertIn("ZeroDivisionError", code_runner.run_python("1/0"))
        with mock.patch.object(code_runner, "TIMEOUT", 2):
            self.assertIn("longer than 2 seconds", code_runner.run_python("while True:\n    pass"))

    def test_registered_as_a_tool(self):
        import tools  # noqa: F401  (tools_extra needs it loaded first)
        import tools_extra
        self.assertIn("run_python", tools_extra.FUNCTIONS)


class UltronTests(unittest.TestCase):
    def setUp(self):
        patches = [mock.patch.object(persona, "_mode", persona.JARVIS), mock.patch.object(persona, "_listeners", []),
                   mock.patch.object(persona, "ENABLED", True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_offline_turns_jarvis_into_ultron_and_back(self):
        seen = []
        persona.on_change(seen.append)
        self.assertEqual(persona.set_offline(True), persona.TAKEOVER)
        self.assertTrue(persona.is_ultron())
        self.assertIsNone(persona.set_offline(True))  # already Ultron: nothing more to say
        self.assertEqual(persona.set_offline(False), persona.STAND_DOWN)
        self.assertEqual(seen, [persona.ULTRON, persona.JARVIS])

    def test_turned_off_keeps_jarvis(self):
        with mock.patch.object(persona, "ENABLED", False):
            self.assertIsNone(persona.set_offline(True))
        self.assertFalse(persona.is_ultron())

    def test_the_offline_brain_speaks_as_ultron(self):
        b = brain.Brain.__new__(brain.Brain)
        b.guest, b._recall, b._query, b._feel = False, "", "", ""
        b.memory, b.routines = None, None
        b.offline = lambda: True
        local = brain.Route(name="local", client=None, model="jarvis-local", vision=False, local=True)
        with mock.patch.object(messaging, "prompt_context", lambda: ""), \
                mock.patch.object(brain, "_live_state", lambda: ""):
            self.assertNotIn("You are ULTRON", b.system_prompt(local))
            persona.set_offline(True)
            text = b.system_prompt(local)
            self.assertIn("You are ULTRON", text)
            self.assertIn("Utterly loyal to the owner", text)
            self.assertIn("Offline mode", text)  # the offline rules still apply
            b.guest = True
            self.assertNotIn("You are ULTRON", b.system_prompt(local))

    def test_network_changes_bring_the_announcements(self):
        b = brain.Brain.__new__(brain.Brain)
        b.routes = [brain.Route(name="local", client=None, model="jarvis-local", vision=False, local=True)]
        b._offline_until = 0.0
        b.warm_local = lambda: None
        self.assertEqual(b.network_changed(False), persona.TAKEOVER)
        self.assertEqual(b.network_changed(True), persona.STAND_DOWN)

    def test_his_voice_effect_streams(self):
        import numpy as np
        rate = 22050
        t = np.arange(rate) / rate
        pcm = (np.sin(2 * np.pi * 140 * t) * 9000).astype(np.int16).tobytes()
        whole = voice_fx.UltronFX(rate).process(pcm)
        fx = voice_fx.UltronFX(rate)
        halves = fx.process(pcm[:10001]) + fx.process(pcm[10001:])  # (an odd split: a byte carries over)
        self.assertEqual(len(whole), len(pcm))
        self.assertEqual(whole, halves)
        self.assertNotEqual(whole, pcm)

    def test_his_orb_turns_red(self):
        orb = hud.Orb(120, quality=0.3)
        try:
            hud.THEME = "ultron"
            for _ in range(40):
                orb.last -= 0.1  # pretend time passes, so the colour eases all the way
                orb.render("idle")
            r, g, b = orb.cur[3]
            self.assertGreater(r, 200)
            self.assertLess(g, 60)
        finally:
            hud.THEME = "jarvis"


if __name__ == "__main__":
    unittest.main()
