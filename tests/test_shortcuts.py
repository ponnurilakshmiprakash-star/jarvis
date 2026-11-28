"""Instant shortcuts: which words are done at once without the AI, what doing them says, and that anything unclear or
undoable still goes to the AI. No app is opened and no key pressed: the tools are replaced with stand-ins."""
from __future__ import annotations

import collections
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
import shortcuts  # noqa: E402
import tools  # noqa: E402

START_APPS = {"discord": ("Discord", "com.squirrel.Discord.Discord"), "microsoft teams": ("Microsoft Teams", "MSTeams")}


class ShortcutCase(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(shortcuts, "start_apps", lambda: START_APPS),
                  mock.patch.object(shortcuts, "ENABLED", True),
                  mock.patch.object(shortcuts.settings, "ADDRESS", "sir")):
            p.start()
            self.addCleanup(p.stop)

    def kind(self, text):
        s = shortcuts.match(text)
        return (s.kind, s.value) if s else None


class MatchTests(ShortcutCase):
    def test_everyday_commands_match(self):
        cases = {
            "Open Notepad.": ("open", "notepad"), "Jarvis, can you open chrome for me please": ("open", "chrome"),
            "launch Spotify": ("open", "spotify"), "open Discord": ("open", "discord"), "open YouTube": ("site", "youtube"),
            "close chrome": ("close", "chrome"), "shut down Chrome": ("close", "chrome"), "exit word": ("close", "word"),
            "volume 30": ("volume", 30), "Set the volume to 45%": ("volume", 45), "turn the volume down to 20": ("volume", 20),
            "volume up": ("volume_step", "up"), "turn down the volume": ("volume_step", "down"), "louder": ("volume_step", "up"),
            "mute": ("mute", "on"), "unmute the sound": ("mute", "off"), "pause the music": ("pause", ""),
            "resume": ("resume", ""), "next song": ("next", ""), "skip this song": ("next", ""),
            "previous track": ("previous", ""), "Hey Jarvis, what time is it now?": ("time", ""),
            "what's the date today": ("date", ""),
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.kind(text), want)

    def test_anything_longer_or_unclear_goes_to_the_ai(self):
        for text in ("open notepad and type hello", "open my homework", "open the downloads folder", "open it",
                     "open the door", "close it", "close the window", "shut down the laptop", "volume", "volume 300",
                     "next", "play", "play music", "stop", "start the timer", "run a virus scan", "what's the weather",
                     "open steam", "set a timer for 5 minutes", ""):
            with self.subTest(text=text):
                self.assertIsNone(shortcuts.match(text))

    def test_off_switch(self):
        with mock.patch.object(shortcuts, "ENABLED", False):
            self.assertIsNone(shortcuts.match("open notepad"))

    def test_opening_an_app_on_the_phone(self):
        self.assertEqual(self.kind("Open WhatsApp on my phone"), ("phone_open", "whatsapp"))
        self.assertEqual(self.kind("jarvis launch the camera app on the phone please"), ("phone_open", "camera"))
        self.assertEqual(self.kind("open YouTube on mobile"), ("phone_open", "youtube"))
        self.assertIsNone(shortcuts.match("open WhatsApp on my phone and message Mom"))
        self.assertIsNone(shortcuts.match("open my phone"))


class RunTests(ShortcutCase):
    def test_open_a_known_app(self):
        with mock.patch.object(tools, "open_app", return_value="Opened notepad.") as op:
            r = shortcuts.run(shortcuts.match("open notepad"))
        op.assert_called_once_with("notepad")
        self.assertEqual((r.reply, r.tool, r.speak), ("Opening Notepad, sir.", "open_app", True))

    def test_an_app_that_wont_open_goes_to_the_ai(self):
        with mock.patch.object(tools, "open_app", return_value="Could not find an app called 'word'."):
            self.assertIsNone(shortcuts.run(shortcuts.match("open word")))

    def test_open_on_the_phone(self):
        with mock.patch.dict(tools.FUNCTIONS, {"phone_open_app": mock.Mock(return_value="Opened WhatsApp on the phone.")}):
            r = shortcuts.run(shortcuts.match("open whatsapp on my phone"))
            tools.FUNCTIONS["phone_open_app"].assert_called_once_with("whatsapp")
        self.assertEqual((r.reply, r.tool), ("Opening WhatsApp on your phone, sir.", "phone_open_app"))
        for out in ("There's no app called 'whatsap' on the phone.", "The phone is locked. The owner has to unlock it",
                    "Phone: I can't reach the phone."):
            with self.subTest(out=out), mock.patch.dict(tools.FUNCTIONS, {"phone_open_app": mock.Mock(return_value=out)}):
                self.assertIsNone(shortcuts.run(shortcuts.match("open whatsapp on my phone")))

    def test_a_start_menu_app_opens_by_its_id(self):
        with mock.patch.object(shortcuts.os, "startfile") as start:
            r = shortcuts.run(shortcuts.match("open discord"))
        start.assert_called_once_with("shell:AppsFolder\\com.squirrel.Discord.Discord")
        self.assertEqual(r.reply, "Opening Discord, sir.")

    def test_closing(self):
        with mock.patch.object(tools, "close_app", return_value="Closed 3 process(es) named chrome.exe."):
            self.assertEqual(shortcuts.run(shortcuts.match("close chrome")).reply, "Closed Chrome, sir.")
        with mock.patch.object(tools, "close_app", return_value="No running process named notepad."):
            self.assertEqual(shortcuts.run(shortcuts.match("close notepad")).reply, "Notepad isn't open, sir.")
        with mock.patch.object(tools, "close_app", return_value="No running process named microsoft teams."):
            # a Start menu app may run under another process name: the AI looks, rather than "isn't open"
            self.assertIsNone(shortcuts.run(shortcuts.match("close microsoft teams")))

    def test_volume(self):
        with mock.patch.object(tools, "set_volume", return_value="Volume set to 30%.") as sv:
            r = shortcuts.run(shortcuts.match("volume 30"))
        sv.assert_called_once_with(30)
        self.assertEqual(r.reply, "Volume at 30 percent, sir.")

        speakers = mock.Mock()
        speakers.GetMasterVolumeLevelScalar.return_value = 0.55
        with mock.patch.object(tools, "_speakers", return_value=speakers), \
                mock.patch.object(tools, "set_volume") as sv:
            r = shortcuts.run(shortcuts.match("turn the volume down"))
        sv.assert_called_once_with(45)
        self.assertEqual(r.reply, "Volume down to 45 percent, sir.")

    def test_mute_is_silent_and_unmute_speaks(self):
        speakers = mock.Mock()
        with mock.patch.object(tools, "_speakers", return_value=speakers):
            muted = shortcuts.run(shortcuts.match("mute"))
            unmuted = shortcuts.run(shortcuts.match("unmute"))
        self.assertEqual([c.args[0] for c in speakers.SetMute.call_args_list], [1, 0])
        self.assertFalse(muted.speak)
        self.assertTrue(unmuted.speak)

    def test_pause_only_presses_the_key_when_something_plays(self):
        """The media key toggles: pressing it with nothing playing would start the music instead."""
        with mock.patch.object(tools, "media_control") as key:
            with mock.patch.object(shortcuts, "_playing", return_value=False):
                self.assertEqual(shortcuts.run(shortcuts.match("pause")).reply, "Nothing is playing, sir.")
            key.assert_not_called()
            with mock.patch.object(shortcuts, "_playing", return_value=True):
                r = shortcuts.run(shortcuts.match("pause the music"))
            key.assert_called_once_with("play_pause")
        self.assertEqual((r.reply, r.speak), ("Paused.", False))

    def test_resume_when_already_playing_presses_nothing(self):
        with mock.patch.object(tools, "media_control") as key, \
                mock.patch.object(shortcuts, "_playing", return_value=True):
            self.assertEqual(shortcuts.run(shortcuts.match("resume")).reply, "It's already playing, sir.")
        key.assert_not_called()

    def test_when_windows_cant_say_what_plays_the_ai_decides(self):
        with mock.patch.object(shortcuts, "_playing", return_value=None):
            self.assertIsNone(shortcuts.run(shortcuts.match("pause")))

    def test_a_tool_that_crashes_goes_to_the_ai(self):
        with mock.patch.object(tools, "set_volume", side_effect=OSError("no audio device")):
            self.assertIsNone(shortcuts.run(shortcuts.match("volume 20")))

    def test_time(self):
        self.assertRegex(shortcuts.run(shortcuts.match("what time is it")).reply, r"^It's \d{1,2}:\d\d [AP]M, sir\.$")


class BrainNoteTests(unittest.TestCase):
    """The AI hears about shortcuts, so "close it" after "open Notepad" still makes sense."""

    def make_brain(self):
        b = object.__new__(brain.Brain)
        b._notes, b.messages, b.history = collections.deque(), [], None
        b.cancelled, b._request_no, b._tools_version = threading.Event(), 0, tools.VERSION
        b._loop = lambda: "Closed Notepad, sir."
        return b

    def test_a_shortcut_joins_the_conversation_before_the_next_request(self):
        b = self.make_brain()
        with mock.patch.object(brain.conversations, "record") as record:
            b.note_exchange("open notepad", "Opening Notepad, sir.")
            self.assertEqual(b.messages, [])  # never in the middle of a request that is running
            b.ask("close it")
        self.assertEqual([m["role"] for m in b.messages], ["user", "assistant", "user"])
        self.assertTrue(b.messages[0]["content"].endswith("open notepad"))
        self.assertEqual(b.messages[1]["content"], "Opening Notepad, sir.")
        self.assertTrue(b.messages[2]["content"].endswith("close it"))
        self.assertEqual(record.call_args_list[0].args[:2], ("open notepad", "Opening Notepad, sir."))


if __name__ == "__main__":
    unittest.main()
