"""Hearing rules: what counts as a command, talk-over filtering, and the near-miss wake double-check.
No microphone or network is used: speech recognisers are replaced with stubs."""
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

import voice  # noqa: E402
import jarvis  # noqa: E402


class TalkOverTests(unittest.TestCase):
    """Talk-over heard on 2026-11-28 while JARVIS was reading messages: other people in the room."""

    def test_other_voices_in_the_room_are_ignored(self):
        for text in ("and they have to create a new relationship. That's right. If you're happy,",
                     "power", "customer care number", "I think I can't do normal life I'm just gonna get it",
                     "Hey! I'm a Rupuka. I'm not saying Rupuka, I'm a Dalinga. I'm going to show you the baby."):
            with self.subTest(text=text):
                self.assertEqual(jarvis.talk_over_ignored(text, guest=True), "not the owner's voice")

    def test_a_guest_can_still_stop_jarvis_or_call_it_by_name(self):
        for text in ("stop", "Stop!", "be quiet", "Jarvis, what's the time", "hey jarvis stop"):
            with self.subTest(text=text):
                self.assertEqual(jarvis.talk_over_ignored(text, guest=True), "")

    def test_the_owner_and_unjudged_voices_always_count(self):
        self.assertEqual(jarvis.talk_over_ignored("customer care number", guest=False), "")
        self.assertEqual(jarvis.talk_over_ignored("Okay, open YouTube", guest=False), "")

    def test_noise_and_filler_dont_stop_jarvis(self):
        self.assertEqual(jarvis.talk_over_ignored(None, guest=False), "nothing clear")
        self.assertEqual(jarvis.talk_over_ignored("", guest=False), "nothing clear")
        self.assertEqual(jarvis.talk_over_ignored("so yeah you know", guest=False), "filler")
        self.assertEqual(jarvis.talk_over_ignored("silent", guest=False), "filler")


class WakePhraseTests(unittest.TestCase):
    def test_command_after_name(self):
        self.assertEqual(voice.command_after_name("Hey Jarvis, what's the weather in Chennai?"),
                         "what's the weather in Chennai?")
        self.assertEqual(voice.command_after_name("Jarvis Open Notepad"), "Open Notepad")
        self.assertEqual(voice.command_after_name("Hey Jarvis"), "")
        self.assertEqual(voice.command_after_name("what's the time, Jarvis"), "what's the time")
        self.assertIsNone(voice.command_after_name("I told Jarvis about it yesterday"))
        self.assertIsNone(voice.command_after_name("Remind me in 10 minutes to drink water"))
        self.assertIsNone(voice.command_after_name(None))

    def test_looks_complete(self):
        self.assertTrue(voice.looks_complete("open notepad"))
        self.assertFalse(voice.looks_complete("open the"))
        self.assertFalse(voice.looks_complete(""))


class NearMissCheckTests(unittest.TestCase):
    """Ears._verify_wake: local Whisper first; online only as a second opinion for fairly confident scores."""

    def setUp(self):
        with mock.patch.object(voice, "MIC_OK", False):  # no audio thread, no microphone
            self.ears = voice.Ears(on_wake=mock.Mock(), on_heard=mock.Mock(), on_error=mock.Mock(),
                                   is_speaking=lambda: False)
        self.ears.listen_now = mock.Mock()
        patches = {"local_wake_check": mock.Mock(return_value=True), "_speaker": mock.Mock(return_value="owner"),
                   "IS_OFFLINE": mock.Mock(return_value=False)}
        for name, value in patches.items():
            p = mock.patch.object(voice, name, value)
            p.start()
            self.addCleanup(p.stop)

    def run_check(self, best, local_text, cloud_text=None):
        with mock.patch.object(voice, "_local_whisper", return_value=local_text) as local, \
                mock.patch.object(voice, "transcribe", return_value=cloud_text) as cloud:
            self.ears._verify_wake(b"\0\0" * 16000, best, ended=0)
        return local, cloud

    def test_room_talk_never_goes_online_at_a_low_score(self):
        local, cloud = self.run_check(0.07, "and championing the Greatest.")
        local.assert_called_once()
        cloud.assert_not_called()
        self.ears.on_wake.assert_not_called()

    def test_local_model_confirms_a_command(self):
        local, cloud = self.run_check(0.15, "Jarvis Open Notepad")
        cloud.assert_not_called()
        self.ears.on_wake.assert_called_once()
        self.ears.on_heard.assert_called_once_with("Open Notepad", "command", "owner")

    def test_just_the_name_keeps_listening(self):
        self.run_check(0.12, "Hey Jarvis")
        self.ears.on_wake.assert_called_once()
        self.ears.listen_now.assert_called_once()
        self.ears.on_heard.assert_not_called()

    def test_confident_score_gets_a_second_opinion_online(self):
        local, cloud = self.run_check(0.3, "Tejas", cloud_text="hey Jarvis what's the time")
        cloud.assert_called_once()
        self.ears.on_heard.assert_called_once_with("what's the time", "command", "owner")

    def test_no_second_opinion_while_offline(self):
        with mock.patch.object(voice, "IS_OFFLINE", return_value=True):
            local, cloud = self.run_check(0.3, "Tejas", cloud_text="hey Jarvis")
        cloud.assert_not_called()
        self.ears.on_wake.assert_not_called()

    def test_cloud_mode_uses_online_recognition_first(self):
        with mock.patch.object(voice, "local_wake_check", return_value=False), \
                mock.patch.object(voice, "_whisper_or_none", return_value=None):
            local, cloud = self.run_check(0.1, None, cloud_text="Jarvis open chrome")
        local.assert_not_called()
        cloud.assert_called_once()
        self.ears.on_heard.assert_called_once_with("open chrome", "command", "owner")


class EchoTests(unittest.TestCase):
    def test_own_voice_coming_back_is_recognised(self):
        with mock.patch.object(voice, "_SAID", [{"start": 100.0, "end": None,
                                                  "text": "You have three new messages from Ravi about lunch."}]):
            self.assertTrue(voice.own_echo("three new messages from Ravi", (101.0, 103.0)))
            self.assertFalse(voice.own_echo("stop", (101.0, 103.0)))
            self.assertFalse(voice.own_echo("open YouTube please", (101.0, 103.0)))

    def test_spoken_times_and_numbers_are_recognised(self):
        """2026-11-28 19:19: JARVIS said "It's 7:19 PM, sir." and heard it back as a request: "It's 7.19pm, so..." """
        with mock.patch.object(voice, "_SAID", [{"start": 100.0, "end": 102.0, "text": "It's 7:19 PM, sir."}]):
            self.assertTrue(voice.own_echo("It's 7.19pm, so...", (100.5, 103.0)))
            self.assertFalse(voice.own_echo("set an alarm for 7.30am", (100.5, 103.0)))


if __name__ == "__main__":
    unittest.main()
