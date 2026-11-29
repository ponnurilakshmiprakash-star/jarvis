"""Housekeeping that keeps JARVIS quick and its log readable: old phone screen lists dropped from the AI's context,
and the calendar check quiet while the internet is down. No network, phone or model is used."""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import brain  # noqa: E402
import mail_calendar  # noqa: E402
import tools  # noqa: E402


def screen(n: int) -> str:
    return f"App in front: WhatsApp\n@e{n} Button text=\"Chat {n}\"\n" + "@e99 TextView text=\"x\"\n" * 50


class OldPhoneScreensTests(unittest.TestCase):
    def compact(self, messages: list) -> list:
        brain.Brain._compact(types.SimpleNamespace(messages=messages))
        return messages

    def test_only_the_two_newest_screen_lists_stay(self):
        msgs = [{"role": "user", "content": "open whatsapp"}]
        for i in range(5):
            msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}"}]})
            msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                         "content": f"Tapped Chat {i}.\n\nScreen now:\n{screen(i)}" if i else screen(i)})
        before = sum(len(m["content"]) for m in msgs)
        tools = [m["content"] for m in self.compact(msgs) if m["role"] == "tool"]
        self.assertEqual(tools[0], "[the phone's screen at that time was listed here]")
        for i in (1, 2):
            self.assertEqual(tools[i], f"Tapped Chat {i}.\n\n[the phone's screen at that time was listed here]")
        self.assertEqual(tools[3:], [f"Tapped Chat {i}.\n\nScreen now:\n{screen(i)}" for i in (3, 4)])
        self.assertLess(sum(len(m["content"]) for m in msgs), before / 2)

    def test_again_changes_nothing(self):
        msgs = [{"role": "tool", "tool_call_id": str(i), "content": screen(i)} for i in range(4)]
        once = [dict(m) for m in self.compact(msgs)]
        self.assertEqual(self.compact(msgs), once)

    def test_other_tool_results_are_kept(self):
        msgs = [{"role": "tool", "tool_call_id": str(i), "content": f"Weather {i}: sunny " * 40} for i in range(5)]
        kept = [dict(m) for m in msgs]
        self.assertEqual(self.compact(msgs), kept)


class Stop:
    """Stands in for the loop's stop event: lets it go round n times without waiting."""

    def __init__(self, n: int):
        self.n = n

    def wait(self, _seconds):
        self.n -= 1
        return self.n < 0


class CalendarOfflineTests(unittest.TestCase):
    def run_loop(self, results: list) -> tuple[list, list]:
        said: list = []
        alerts = mail_calendar.CalendarAlerts(said.append)
        alerts._stop = Stop(len(results))
        with mock.patch.object(mail_calendar, "_gcal", return_value=True), \
                mock.patch.object(mail_calendar, "events", side_effect=results), \
                self.assertLogs("jarvis", level="INFO") as logs:
            alerts._loop()
        return said, [r for r in logs.output if "calendar" in r]

    def test_offline_is_logged_once_not_every_minute(self):
        down = mail_calendar.google.GoogleError("I can't reach Google right now ([Errno 11001] getaddrinfo failed).")
        said, lines = self.run_loop([down, down, OSError("unreachable"), down, []])
        self.assertEqual(said, [])
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("calendar alerts paused", lines[0])
        self.assertIn("calendar alerts back", lines[1])
        self.assertFalse(any("ERROR" in r for r in lines))


class PhoneWarmUpTests(unittest.TestCase):
    """The first phone command after a start waited ~5 s for the phone helper and screen reader (2026-11-29)."""

    def test_warm_up_starts_the_helper_and_reads_once(self):
        import phone
        calls = []
        with mock.patch.object(phone, "SERVER") as server, \
                mock.patch.object(phone, "mcp", side_effect=lambda name, **a: calls.append(name)), \
                mock.patch.object(phone, "screen_state", return_value="on"):
            phone.warm_up()
        server.start.assert_called_once()
        self.assertEqual(calls, ["mobile_get_screen_size", "mobile_list_elements_on_screen"])

    def test_no_screen_read_while_the_screen_is_off_and_errors_stay_quiet(self):
        import phone
        calls = []
        with mock.patch.object(phone, "SERVER"), \
                mock.patch.object(phone, "mcp", side_effect=lambda name, **a: calls.append(name)), \
                mock.patch.object(phone, "screen_state", return_value="off"):
            phone.warm_up()
        self.assertEqual(calls, ["mobile_get_screen_size"])
        with mock.patch.object(phone, "SERVER") as server:
            server.start.side_effect = phone.PhoneError("no node")
            phone.warm_up()  # (doesn't raise)

    def test_the_app_in_front_is_asked_at_the_same_time(self):
        import phone
        ok = phone._Soon(lambda: "com.android.settings")
        self.assertEqual(ok.result(), "com.android.settings")

        def broken():
            raise phone.PhoneError("gone")
        with self.assertRaises(phone.PhoneError):
            phone._Soon(broken).result()


class WhatsAppRedrawTests(unittest.TestCase):
    """2026-11-27 and 2026-11-29: WhatsApp redrew the chat while JARVIS read its title, and the reply was dropped."""

    def test_the_title_is_read_again(self):
        import messaging
        from _ctypes import COMError
        redraw = COMError(-2147220991, "An event was unable to invoke any of the subscribers", (None,) * 5)
        with mock.patch.object(messaging, "_read_open_title", side_effect=[redraw, "Pani"]) as read, \
                mock.patch.object(messaging.time, "sleep"):
            self.assertEqual(messaging._open_title(object()), "Pani")
        self.assertEqual(read.call_count, 2)

    def test_it_gives_up_after_three_tries(self):
        import messaging
        from _ctypes import COMError
        redraw = COMError(-2147220991, "An event was unable to invoke any of the subscribers", (None,) * 5)
        with mock.patch.object(messaging, "_read_open_title", side_effect=redraw) as read, \
                mock.patch.object(messaging.time, "sleep"), self.assertRaises(COMError):
            messaging._open_title(object())
        self.assertEqual(read.call_count, 3)


class ToolErrorTests(unittest.TestCase):
    """A tool's own bug must reach the log; the AI's wrong arguments and deliberate "can't" messages are not bugs."""

    def run_tool(self, fn, **args):
        with mock.patch.dict(tools.FUNCTIONS, {"fake_tool": fn}), self.assertLogs("jarvis", level="DEBUG") as logs:
            tools.log.debug("(start)")
            out = tools.execute("fake_tool", args)
        return out, logs.output

    def test_wrong_arguments(self):
        def fake_tool(city: str) -> str:
            return city
        (text, failed), logs = self.run_tool(fake_tool, town="Chennai")
        self.assertTrue(failed)
        self.assertIn("Bad arguments for fake_tool", text)
        self.assertEqual(len(logs), 1)  # (nothing logged)

    def test_a_type_error_inside_the_tool_is_logged_as_a_bug(self):
        def fake_tool(city: str) -> str:
            weather = None  # (the kind of slip that raises TypeError)
            return weather["temp"]
        (text, failed), logs = self.run_tool(fake_tool, city="Chennai")
        self.assertTrue(failed)
        self.assertNotIn("Bad arguments", text)
        self.assertTrue(any("ERROR" in r and "tool fake_tool failed" in r for r in logs), logs)

    def test_cant_messages_are_one_line_warnings(self):
        def fake_tool() -> str:
            raise RuntimeError("Email isn't set up: say 'connect my Google account'.")
        (text, failed), logs = self.run_tool(fake_tool)
        self.assertEqual(text, "RuntimeError: Email isn't set up: say 'connect my Google account'.")
        self.assertTrue(any("WARNING" in r for r in logs))
        self.assertFalse(any("Traceback" in r or "ERROR" in r for r in logs), logs)

    def test_none_arguments_are_dropped(self):
        def fake_tool(city: str = "Chennai") -> str:
            return city
        (text, failed), _ = self.run_tool(fake_tool, city=None)
        self.assertEqual((text, failed), ("Chennai", False))


if __name__ == "__main__":
    unittest.main()
