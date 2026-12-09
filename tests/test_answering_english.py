import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import answering


class EnglishCallTests(unittest.TestCase):
    def test_call_languages_are_english_only(self):
        self.assertEqual(answering.CALL_LANGUAGES, ("english",))

    def test_call_prompt_forces_english(self):
        self.assertIn("English only", answering.CALL_SYSTEM)
        self.assertNotIn("Telugu ->", answering.CALL_SYSTEM)
        self.assertIn('"language": "english"', answering.CALL_SYSTEM)

    def test_greeting_is_english_only(self):
        self.assertEqual(set(answering.GREETINGS), {"english"})
        self.assertIn("Hello", answering.GREETINGS["english"])

    def test_voice_is_british_male_for_calls(self):
        self.assertEqual(answering._voice_for("english"), "en-GB-RyanNeural")

    def test_answer_delay_is_five_seconds(self):
        self.assertEqual(answering.ANSWER_AFTER, 5)

    def test_own_audio_is_not_counted_as_caller_speech(self):
        import numpy as np
        owner = object.__new__(answering.CallSession)
        owner._speaking = True
        owner._audio = answering.queue.Queue()
        owner._level = 0.0
        answering.CallSession._on_audio(owner, np.ones(10, dtype=np.int16) * 10000)
        self.assertEqual(owner._level, 0.0)

    def test_whisper_output_matching_last_response_is_echo(self):
        owner = object.__new__(answering.CallSession)
        owner._own_utterances = answering.collections.deque(
            ["Hello this is JARVIS how can I help you"], maxlen=8)
        self.assertTrue(owner._is_echo("Hello this is JARVIS how can I help you"))


if __name__ == "__main__":
    unittest.main()
