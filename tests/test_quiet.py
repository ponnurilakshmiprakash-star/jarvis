"""Quiet while something plays, and message announcements said once and short ("Message from Pani in Snapchat.").
No microphone, speaker, network or phone is used: the app's parts are stand-ins and every message is made up."""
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

import messaging  # noqa: E402
import playing  # noqa: E402
import jarvis  # noqa: E402


def msg(chat="Pani", app="Snapchat", text="hi", group=False, sender=None, call=False) -> dict:
    return {"app": app, "chat": chat, "sender": sender if sender is not None else chat, "text": text,
            "group": group, "call": call, "actions": [], "kind": "unknown", "video": False}


def toast(*texts: str, launch: str = "") -> str:
    lines = "".join(f"<text>{t}</text>" for t in texts)
    return f'<toast launch="{launch}"><visual><binding template="ToastGeneric">{lines}</binding></visual></toast>'


class AnnouncementTests(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(messaging, "ANNOUNCE", "direct"),
                  mock.patch.dict(messaging._LAST_SAID, clear=True)):
            p.start()
            self.addCleanup(p.stop)
        messaging._ANNOUNCED.clear()

    def test_one_message_is_who_and_which_app(self):
        self.assertEqual(messaging.announcement([msg()], now=1000), "Message from Pani in Snapchat.")

    def test_never_says_the_app_twice_or_notification_from(self):
        line = messaging.announcement([msg(), msg(text="you there?")], now=1000)
        self.assertEqual(line, "2 messages from Pani in Snapchat.")
        self.assertNotIn("notification", line.lower())
        self.assertNotIn("snapchat message", line.lower())

    def test_the_words_stay_unread(self):
        self.assertNotIn("secret plan", messaging.announcement([msg(text="the secret plan")], now=1000))

    def test_several_people(self):
        self.assertEqual(messaging.announcement([msg("Asha", "WhatsApp"), msg("Pani"), msg("Ravi", "Instagram")],
                                                now=1000),
                         "Messages from Asha in WhatsApp, Pani in Snapchat and Ravi in Instagram.")
        more = messaging.announcement([msg(n, "WhatsApp") for n in ("Anu", "Bala", "Chitra", "Dev", "Esha")],
                                      now=5000)
        self.assertEqual(more, "Messages from Anu in WhatsApp, Bala in WhatsApp, Chitra in WhatsApp and 2 more.")

    def test_said_once_not_again_a_moment_later(self):
        # Snapchat sends several notices for one message, seconds apart
        self.assertEqual(messaging.announcement([msg()], now=1000), "Message from Pani in Snapchat.")
        self.assertIsNone(messaging.announcement([msg(text="Sent a Snap")], now=1007))
        self.assertIsNone(messaging.announcement([msg()], now=1000 + messaging.REPEAT_AFTER - 1))
        self.assertEqual(messaging.announcement([msg()], now=1000 + messaging.REPEAT_AFTER + 1),
                         "Message from Pani in Snapchat.")

    def test_the_same_name_in_another_app_still_counts(self):
        messaging.announcement([msg()], now=1000)
        self.assertEqual(messaging.announcement([msg(app="WhatsApp")], now=1005), "Message from Pani in WhatsApp.")

    def test_urgent_gets_through_and_is_read(self):
        messaging.announcement([msg()], now=1000)
        line = messaging.announcement([msg(text="call me, it's urgent")], now=1003)
        self.assertEqual(line, "Urgent message from Pani in Snapchat: call me, it's urgent.")

    def test_catch_up_after_being_busy(self):
        messaging.announcement([msg()], now=1000)  # (said before the video started)
        line = messaging.announcement([msg(), msg("Ravi", "WhatsApp")], catch_up=True, now=1010)
        self.assertEqual(line, "While you were busy: messages from Pani in Snapchat and Ravi in WhatsApp.")

    def test_calls(self):
        self.assertEqual(messaging.announcement([msg(call=True, app="WhatsApp")], now=1000),
                         "Pani is calling you on WhatsApp.")

    def test_groups_only_when_asked(self):
        group = msg("Family", "WhatsApp", group=True, sender="Ravi")
        self.assertIsNone(messaging.announcement([group], now=1000))
        with mock.patch.object(messaging, "ANNOUNCE", "all"):
            self.assertEqual(messaging.announcement([group], now=2000), "Message from Ravi in Family, on WhatsApp.")

    def test_no_name_in_the_notice(self):
        self.assertEqual(messaging.announcement([msg(chat="Snapchat")], now=1000), "Message from Snapchat.")

    def test_off(self):
        with mock.patch.object(messaging, "ANNOUNCE", "off"):
            self.assertIsNone(messaging.announcement([msg()], now=1000))


class NoticeTests(unittest.TestCase):
    """Phone Link's copies of Snapchat notices: the title is the app, the person is in the text."""

    def test_sender_from_the_text_when_the_title_is_the_app(self):
        for body, who in (("from Pani", "Pani"), ("New Chat from Pani: hi", "Pani"), ("Pani sent you a Snap", "Pani"),
                          ("Pani: hi", "Pani"), ("Pani replied to your story", "Pani")):
            with self.subTest(body=body):
                m = messaging._parse_toast("Snapchat", toast("Snapchat", body))
                self.assertEqual((m["chat"], m["sender"]), (who, who))

    def test_generic_titles(self):
        for title in ("New Chat", "Snaps", "new message", "Notification", ""):
            with self.subTest(title=title):
                self.assertTrue(messaging._generic_title(title, "Snapchat"))
        self.assertTrue(messaging._generic_title("snapchat", "Snapchat"))
        self.assertFalse(messaging._generic_title("Pani", "Snapchat"))

    def test_a_name_in_the_title_is_kept(self):
        m = messaging._parse_toast("Snapchat", toast("Pani", "from the beach: look"))
        self.assertEqual(m["chat"], "Pani")

    def test_no_name_anywhere(self):
        m = messaging._parse_toast("Snapchat", toast("Snapchat", "You have a new Snap"))
        self.assertEqual(m["chat"], "Snapchat")
        self.assertEqual(messaging._sender_in("Sent a Snap"), "")

    def test_typing_notices_are_skipped(self):
        for t in (("Snapchat", "Pani is typing..."), ("Pani", "typing…"), ("Pani", "is typing")):
            with self.subTest(t=t):
                self.assertIsNone(messaging._parse_toast("Snapchat", toast(*t)))


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


class PlayingTests(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(playing, "ENABLED", True)
        p.start()
        self.addCleanup(p.stop)
        self.changes: list = []
        self.p = playing.Playing(on_change=self.changes.append, check_phone=False)
        self.clock = self.p.clock = Clock()

    def sound(self, seconds: float, app: str = "chrome.exe", gaps: bool = False):
        """Ticks of sound (every other tick quiet with gaps=True, like speech in a video)."""
        for i in range(int(seconds / playing.TICK)):
            self.clock.t += playing.TICK
            self.p.note([app] if not gaps or i % 2 == 0 else [], 5)

    def test_a_notification_ding_is_not_playing(self):
        self.sound(1.0)
        self.assertFalse(self.p.active)
        self.assertEqual(self.changes, [])

    def test_a_video_is_playing(self):
        self.sound(3.0)
        self.assertTrue(self.p.active)
        self.assertEqual(self.p.reason(), "sound from chrome.exe")
        self.assertEqual(self.changes, [True])

    def test_speech_with_gaps_counts(self):
        self.sound(5.0, gaps=True)
        self.assertTrue(self.p.active)

    def test_a_quiet_moment_does_not_end_it_but_a_long_silence_does(self):
        self.sound(3.0)
        self.clock.t += playing.HOLD - 5
        self.p.note([], 5)
        self.assertTrue(self.p.active)
        self.clock.t += 10
        self.p.note([], 5)
        self.assertFalse(self.p.active)
        self.assertEqual(self.changes, [True, False])

    def test_full_screen_game_or_presenting(self):
        for state, why in ((3, "a full-screen game"), (2, "a full-screen app"), (4, "presentation mode")):
            with self.subTest(state=state):
                self.p.note([], state)
                self.assertEqual(self.p.reason(), why)
        self.p.note([], 5)  # 5: normal
        self.assertFalse(self.p.active)

    def test_asked_to_play_is_quiet_at_once(self):
        self.p.asked_to_play()
        self.assertEqual(self.p.reason(), "what you asked me to play")
        self.clock.t += playing.ASKED_TO_PLAY + 1
        self.assertFalse(self.p.active)

    def test_phone(self):
        self.p.phone = "Chess on the phone"
        self.assertEqual(self.p.reason(), "Chess on the phone")

    def test_turned_off(self):
        with mock.patch.object(playing, "ENABLED", False):
            self.sound(5.0)
            self.p.note([], 3)
            self.assertFalse(self.p.active)

    def test_phone_games_by_package(self):
        for pkg in ("com.dts.freefireth", "com.chess", "com.miniclip.eightballpool", "com.supercell.clashofclans"):
            with self.subTest(pkg=pkg):
                self.assertTrue(playing._PHONE_GAME.search(pkg))
        for pkg in ("com.whatsapp", "com.google.android.youtube", "com.snapchat.android"):
            with self.subTest(pkg=pkg):
                self.assertFalse(playing._PHONE_GAME.search(pkg))


class PlayCommandTests(unittest.TestCase):
    def test_asking_to_play(self):
        for text in ("play despacito on youtube", "Jarvis, play some music", "hey jarvis put on lo-fi",
                     "can you play chess on my phone", "resume the video", "please play free fire"):
            with self.subTest(text=text):
                self.assertTrue(jarvis.PLAY_CMD.match(text))

    def test_not_asking_to_play(self):
        for text in ("what's playing", "stop playing", "open the playlist", "display settings",
                     "who played yesterday", "playlist of the day"):
            with self.subTest(text=text):
                self.assertFalse(jarvis.PLAY_CMD.match(text))


def fake_app(playing_now: bool = True) -> mock.MagicMock:
    app = mock.MagicMock()
    app.playing.active = playing_now
    app.playing.reason.return_value = "sound from chrome.exe" if playing_now else ""
    app.playing_held, app.playing_info, app.queued_messages, app.queued_info = [], [], [], []
    app.on_call = app.busy = False
    app.focus.active = False
    app.ears.listening = False
    app.pending_confirm = app.pending_last_chance = None
    app.cfg = {"speak": True, "follow_up": True}
    return app


class QuietWhilePlayingTests(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(jarvis.answering, "state", return_value={"messages": False}),
                  mock.patch.object(jarvis.answering, "AGENT", None),
                  mock.patch.object(jarvis, "in_quiet_hours", return_value=False),
                  mock.patch.object(jarvis.telegram_bot, "screen_locked", return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def event(self, app, kind, val):
        jarvis.JarvisApp._on_event(app, kind, val)

    def test_messages_wait_until_it_stops(self):
        app = fake_app()
        self.event(app, "messages", [msg()])
        self.assertEqual(app.playing_held, [msg()])
        app.announce_messages.assert_not_called()

    def test_calls_still_come_through(self):
        app = fake_app()
        call = msg(call=True, app="WhatsApp")
        self.event(app, "messages", [msg(), call])
        app.announce_messages.assert_called_once_with([call])
        self.assertEqual(app.playing_held, [msg()])

    def test_not_playing_announces_at_once(self):
        app = fake_app(playing_now=False)
        self.event(app, "messages", [msg()])
        app.announce_messages.assert_called_once_with([msg()])

    def test_no_telegram_copy_while_playing(self):
        app = fake_app()
        app._phone_alert = lambda text: jarvis.JarvisApp._phone_alert(app, text)
        self.event(app, "messages", [msg()])
        app.telegram.alert.assert_not_called()
        with mock.patch.object(jarvis.telegram_bot, "screen_locked", return_value=True):  # walked away
            self.event(app, "messages", [msg()])
        app.telegram.alert.assert_called_once()

    def test_background_notices_wait(self):
        app = fake_app()
        self.event(app, "info", "Notes saved.")
        self.event(app, "alert", ("Battery at 15%.", False))
        self.event(app, "briefing", "Time for a break.")
        self.event(app, "care", "Rest your eyes.")
        app.speaker.say.assert_not_called()
        self.assertEqual(app.playing_info, ["Notes saved.", "Battery at 15%."])

    def test_critical_alerts_still_speak(self):
        app = fake_app()
        self.event(app, "alert", ("Battery at 3%: plug in now.", True))
        app.speaker.say.assert_called_once()

    def test_a_voice_in_the_video_is_ignored(self):
        app = fake_app()
        for heard in (("what a goal", "command", "guest"), ("and then he said", "follow_up", "unsure"),
                      ("subscribe to my channel", "barge", "guest")):
            with self.subTest(heard=heard):
                self.event(app, "heard", heard)
        app.handle.assert_not_called()

    def test_the_owner_is_still_heard(self):
        app = fake_app()
        self.event(app, "heard", ("pause the video", "command", "owner"))
        app.handle.assert_called_once_with("pause the video", "voice")
        app.handle.reset_mock()
        self.event(app, "heard", ("next video", "command", "unsure"))  # (after "Jarvis": the wake word was said)
        app.handle.assert_called_once_with("next video", "voice")

    def test_catch_up_when_it_stops(self):
        app = fake_app(playing_now=False)
        app.playing_held, app.playing_info = [msg(), msg("Ravi", "WhatsApp")], ["a", "b", "c"]
        jarvis.JarvisApp._catch_up_after_playing(app)
        app.announce_messages.assert_called_once_with([msg(), msg("Ravi", "WhatsApp")], catch_up=True)
        self.assertEqual(app.queued_info, ["b", "c"])
        self.assertEqual((app.playing_held, app.playing_info), ([], []))

    def test_no_follow_up_listening_over_a_video(self):
        app = fake_app()
        with mock.patch.object(jarvis.messaging, "announcement", return_value="Pani is calling you on WhatsApp."):
            jarvis.JarvisApp.announce_messages(app, [msg()])
        self.assertNotEqual(app.follow_up_pending, True)


if __name__ == "__main__":
    unittest.main()
