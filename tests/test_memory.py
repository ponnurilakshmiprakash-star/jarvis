"""Remembering everything: the archive keeps every exchange, earlier exchanges that share uncommon words with a request
come along with it, day summaries answer "what did we do last month?", and the memory keeper learns facts in the
background (never secrets). All data here is made up and lives in a temporary folder; no model is called."""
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
import conversations  # noqa: E402
import memory as memory_mod  # noqa: E402
import memory_keeper  # noqa: E402
import messaging  # noqa: E402
import tools  # noqa: E402

FILLER = ["open notepad", "volume up please", "what time is it", "play some music", "next song",
          "what's the weather", "open chrome", "close notepad", "pause the music", "set a timer"]


class TempArchive(unittest.TestCase):
    """Every test gets its own empty archive, journal, memory and keeper state."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="jarvis_memory_test_"))
        patches = [mock.patch.object(conversations, "FILE", self.dir / "conversations.jsonl"),
                   mock.patch.object(conversations, "JOURNAL", self.dir / "journal.json"),
                   mock.patch.object(conversations, "ENABLED", True),
                   mock.patch.object(conversations, "_cache", None),
                   mock.patch.object(conversations, "_pruned", False),
                   mock.patch.object(memory_keeper, "STATE", self.dir / "keeper.json")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.memory = memory_mod.Memory(self.dir / "memory.json")

    def write(self, rows: list[tuple[str, str, str]]):
        """rows of (ISO time, what the owner said, the reply), oldest first."""
        with conversations.FILE.open("w", encoding="utf-8") as f:
            for t, user, reply in rows:
                f.write(json.dumps({"t": t, "origin": "user", "user": user, "reply": reply}) + "\n")
        conversations._cache = None

    @staticmethod
    def ago(days: float = 0, minutes: float = 0) -> str:
        return (_dt.datetime.now() - _dt.timedelta(days=days, minutes=minutes)).isoformat(timespec="seconds")


class ArchiveTests(TempArchive):
    def test_old_exchanges_are_kept_for_good(self):
        self.write([(self.ago(days=900), "my old question", "an old answer")])
        with mock.patch.object(conversations, "KEEP_DAYS", 0):
            conversations.record("a new question", "a new answer")
        self.assertEqual([e["user"] for e in conversations.since()], ["my old question", "a new question"])

    def test_a_limit_still_works_when_set(self):
        self.write([(self.ago(days=900), "my old question", "an old answer")])
        with mock.patch.object(conversations, "KEEP_DAYS", 30):
            conversations.record("a new question", "a new answer")
        self.assertEqual([e["user"] for e in conversations.since()], ["a new question"])

    def test_a_new_exchange_joins_the_loaded_archive(self):
        self.write([(self.ago(days=3), "first", "one")])
        self.assertEqual(len(conversations.since()), 1)  # (loads and keeps the archive)
        conversations.record("second", "two")
        self.assertEqual([e["user"] for e in conversations.since()], ["first", "second"])


class RecallTests(TempArchive):
    def setUp(self):
        super().setUp()
        rows = [(self.ago(days=40), "suggest a film about space exploration",
                 "Try Interstellar: a space exploration film by Christopher Nolan.")]
        rows += [(self.ago(days=30 - i), FILLER[i % len(FILLER)], "Done.") for i in range(30)]
        self.write(rows)

    def test_an_earlier_exchange_with_uncommon_words_comes_along(self):
        note = conversations.related("what was that space exploration film again", skip_newest=0)
        self.assertIn("Interstellar", note)
        self.assertIn("Owner:", note)

    def test_common_words_alone_bring_nothing(self):
        self.assertEqual(conversations.related("open the music", skip_newest=0), "")

    def test_the_newest_exchanges_are_left_to_the_chat_itself(self):
        conversations.record("tell me about space exploration films", "Interstellar and The Martian.")
        note = conversations.related("space exploration film", skip_newest=1)
        self.assertNotIn("The Martian", note)
        self.assertIn("Christopher Nolan", note)

    def test_at_most_three(self):
        for i in range(6):
            conversations.record(f"cricket score India match {i}", f"India won match {i}.")
        note = conversations.related("India cricket match score", skip_newest=0)
        self.assertEqual(len(note.splitlines()), conversations.RECALL_MAX)


class DayNoteTests(TempArchive):
    def test_a_day_summary_answers_for_that_day_and_by_topic(self):
        day = (_dt.date.today() - _dt.timedelta(days=50)).isoformat()
        self.write([(f"{day}T10:00:00", "help me plan the science fair project", "Here's a plan.")])
        self.assertTrue(conversations.set_day_note(day, "Planned the science fair volcano project."))
        self.assertIn("science fair volcano", conversations.search(date=day))
        self.assertIn("Day summaries that mention it", conversations.search("volcano", days=90))
        self.assertIn("Day summaries", conversations.search("", days=90))

    def test_forgetting_the_conversations_forgets_the_summaries(self):
        day = _dt.date.today().isoformat()
        conversations.record("hello", "hi")
        conversations.set_day_note(day, "Said hello.")
        conversations.forget(0)
        self.assertEqual(conversations.day_notes(), {})
        self.assertEqual(conversations.since(), [])

    def test_a_bad_date_is_refused(self):
        self.assertFalse(conversations.set_day_note("someday", "x"))


class FactTests(TempArchive):
    def test_learnt_facts_are_marked_and_saying_it_yourself_unmarks(self):
        self.memory.add("Likes filter coffee.", source="learnt")
        self.assertIn("(learnt) Likes filter coffee.", self.memory.as_prompt())
        self.memory.add("Likes filter coffee.")
        self.assertNotIn("(learnt)", self.memory.as_prompt())

    def test_a_changed_fact_is_replaced(self):
        self.memory.add("Lives in Chennai.")
        fid = self.memory.facts[0]["id"]
        self.assertTrue(self.memory.replace(fid, "Lives in Bengaluru."))
        self.assertEqual(self.memory.facts[0]["text"], "Lives in Bengaluru.")
        self.assertFalse(self.memory.replace(999, "x"))

    def test_with_many_facts_the_prompt_keeps_told_relevant_and_newest(self):
        self.memory.add("Name is Arun.")
        for i in range(80):
            self.memory.add(f"Learnt detail number {i} about hobby{i}.", source="learnt")
        self.memory.add("Practises veena on Sundays.", source="learnt")  # newest
        text = self.memory.as_prompt("tell me about hobby3 again")
        lines = text.splitlines()
        self.assertLessEqual(len(lines), memory_mod.PROMPT_FACTS + 1)
        self.assertIn("Name is Arun.", text)
        self.assertIn("hobby3.", text)
        self.assertIn("veena", text)
        self.assertIn("more saved facts", lines[-1])

    def test_few_facts_all_go_in(self):
        for i in range(5):
            self.memory.add(f"Fact {i}.")
        self.assertEqual(len(self.memory.as_prompt().splitlines()), 5)

    def test_the_search_tool_also_finds_saved_facts(self):
        self.memory.add("Has a maths exam on 5 December 2026.", source="learnt")
        with mock.patch.object(tools, "MEMORY", self.memory):
            found = tools.search_past_conversations("maths exam", days=30)
        self.assertIn("Saved facts that match", found)
        self.assertIn("5 December 2026", found)


class KeeperTests(TempArchive):
    def rows(self, n: int, minutes_ago: float = 10, day: str = ""):
        base = _dt.datetime.now() - _dt.timedelta(minutes=minutes_ago + n)
        if day:
            base = _dt.datetime.fromisoformat(f"{day}T09:00:00")
        return [((base + _dt.timedelta(minutes=i)).isoformat(timespec="seconds"), f"stand-in question {i}",
                 f"stand-in answer {i}") for i in range(n)]

    def test_due_after_enough_exchanges_and_only_when_idle(self):
        self.write(self.rows(12, minutes_ago=10))
        self.assertTrue(memory_keeper.due(memory_keeper.pending()))
        self.write(self.rows(12, minutes_ago=0.5))
        self.assertFalse(memory_keeper.due(memory_keeper.pending()))  # still talking
        self.write(self.rows(3, minutes_ago=10))
        self.assertFalse(memory_keeper.due(memory_keeper.pending()))  # too few, too recent
        self.write(self.rows(3, minutes_ago=60 * 5))
        self.assertTrue(memory_keeper.due(memory_keeper.pending()))  # few, but hours old

    def test_a_digest_saves_facts_and_days_but_never_secrets(self):
        day = (_dt.date.today() - _dt.timedelta(days=2)).isoformat()
        self.write(self.rows(4, day=day))
        self.memory.add("Lives in Chennai.")
        old_id = self.memory.facts[0]["id"]
        answer = json.dumps({"facts": [
            {"text": "Has a maths exam on 2026-12-05.", "replaces": None},
            {"text": "Sister is called Priya.", "replaces": None},
            {"text": "Lives in Bengaluru now.", "replaces": old_id},
            {"text": "Wi-Fi password is hunter2.", "replaces": None},
            {"text": "Phone number is 98765 43210.", "replaces": None},
            {"text": "Sister is called Priya!", "replaces": None},  # a near-duplicate
            "x"],
            "days": {day: "Planned exam revision.", "1999-01-01": "Not in this batch."}})
        asked = []
        result = memory_keeper.digest(self.memory, ask=lambda prompt, system: asked.append(prompt) or answer)
        texts = [f["text"] for f in self.memory.facts]
        self.assertIn("Has a maths exam on 2026-12-05.", texts)
        self.assertIn("Sister is called Priya.", texts)
        self.assertIn("Lives in Bengaluru now.", texts)
        self.assertNotIn("Lives in Chennai.", texts)
        self.assertFalse(any("hunter2" in t or "98765" in t or "Priya!" in t for t in texts))
        self.assertTrue(all(f.get("source") == "learnt" for f in self.memory.facts))
        self.assertEqual(conversations.day_notes(), {day: "Planned exam revision."})
        self.assertIn("2 new facts, 1 updated, 1 day summaries", result)
        self.assertIn("stand-in question 0", asked[0])
        self.assertIn("Lives in Chennai.", asked[0])  # the saved facts go along, so they aren't repeated
        self.assertEqual(memory_keeper.pending(), [])  # read: not read again

    def test_a_backlog_is_read_a_batch_at_a_time(self):
        self.write(self.rows(memory_keeper.BATCH + 5, minutes_ago=60))
        sizes = []

        def ask(prompt, system):
            sizes.append(prompt.count("Owner: "))
            return '{"facts": [], "days": {}}'

        memory_keeper.digest(self.memory, ask=ask)
        self.assertEqual(sizes, [memory_keeper.BATCH])
        self.assertEqual(len(memory_keeper.pending()), 5)

    def test_an_unreadable_answer_leaves_the_exchanges_for_later(self):
        self.write(self.rows(4, minutes_ago=60))
        with self.assertRaises(ValueError):
            memory_keeper.digest(self.memory, ask=lambda p, s: "sorry, I can't")
        self.assertEqual(len(memory_keeper.pending()), 4)

    def test_secret_check(self):
        self.assertTrue(memory_keeper.secret("The PIN is 4321."))
        self.assertTrue(memory_keeper.secret("Card 4111 1111 1111 1111"))
        self.assertFalse(memory_keeper.secret("Exam on 2026-12-05 at 10:30."))
        self.assertFalse(memory_keeper.secret("Was born in 2007."))


class PromptTests(TempArchive):
    def brain(self, guest: bool = False, recall: str = "") -> brain.Brain:
        b = brain.Brain.__new__(brain.Brain)
        b.guest, b._recall, b._query = guest, recall, "maths exam"
        b.memory, b.routines = self.memory, None
        return b

    def test_related_exchanges_ride_in_the_prompt_but_never_for_a_guest(self):
        with mock.patch.object(messaging, "prompt_context", lambda: ""), \
                mock.patch.object(brain, "_live_state", lambda: ""):
            self.assertIn(brain.RECALL_NOTE.strip(), self.brain(recall="[Mon] Owner: x | You: y").system_prompt())
            self.assertNotIn(brain.RECALL_NOTE.strip(), self.brain(guest=True, recall="x").system_prompt())
            self.assertNotIn(brain.RECALL_NOTE.strip(), self.brain().system_prompt())

    def test_the_request_picks_the_facts(self):
        with mock.patch.object(self.memory, "as_prompt", return_value="- facts") as as_prompt, \
                mock.patch.object(messaging, "prompt_context", lambda: ""), \
                mock.patch.object(brain, "_live_state", lambda: ""):
            self.brain().system_prompt()
        as_prompt.assert_called_with("maths exam")


if __name__ == "__main__":
    unittest.main()
