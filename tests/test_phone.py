"""Phone control rules: the app map, the screen map, money apps, the yes-first taps and the tool wiring.
No phone, adb or mobile-mcp is used: they are replaced with stubs, and the screen text below is made up."""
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

import brain  # noqa: E402
import phone  # noqa: E402
import tools  # noqa: E402

SCREEN = "\n".join([
    "One element per line: @ref Type text= label= name= value= id= at=x,y size=WxH [focused] [selected] [checked] "
    "[disabled]",
    '@e1 TextView text="Test chat" at=0,100 size=1080x120',
    '@e2 EditText text="Message" id="entry" at=0,2000 size=900x120 focused',
    '@e3 ImageButton label="Send" id="send" at=920,2000 size=140x120',
    '@e4 Button text="Delete chat" at=0,300 size=500x100',
    '@e5 TextView text="Can you send me the notes from today\'s class please" at=0,500 size=1080x100',
])


class AppMapTests(unittest.TestCase):
    APPS = ("Found these apps on device: WhatsApp (com.whatsapp), Settings (com.android.settings), "
            "Google Pay (com.google.android.apps.nbu.paisa.user), Calculator (com.transsion.calculator), "
            "com.instagram.android (com.instagram.android), YouTube Music (com.google.android.apps.youtube.music)")

    def test_mobile_mcp_app_list_is_parsed(self):
        apps = phone._parse_apps(self.APPS)
        self.assertEqual(apps["whatsapp"], ("WhatsApp", "com.whatsapp"))
        self.assertEqual(apps["settings"], ("Settings", "com.android.settings"))
        self.assertEqual(len(apps), 6)

    def test_json_app_list_is_parsed(self):
        apps = phone._parse_apps('[{"appName": "Camera", "packageName": "com.android.camera"}]')
        self.assertEqual(apps, {"camera": ("Camera", "com.android.camera")})

    def test_finding_an_app_by_what_the_owner_calls_it(self):
        apps = phone._parse_apps(self.APPS)
        self.assertEqual(phone.find_app("whatsapp", apps)[1], "com.whatsapp")
        self.assertEqual(phone.find_app("the settings app".removeprefix("the "), apps)[1], "com.android.settings")
        self.assertEqual(phone.find_app("instagram", apps)[1], "com.instagram.android")
        self.assertEqual(phone.find_app("youtube music", apps)[1], "com.google.android.apps.youtube.music")
        self.assertEqual(phone.find_app("calculater", apps)[1], "com.transsion.calculator")
        self.assertIsNone(phone.find_app("spotify", apps))
        self.assertIsNone(phone.find_app("", apps))


class MoneyAppTests(unittest.TestCase):
    def test_payment_banking_trading_and_crypto_apps_are_off_limits(self):
        for pkg, label in (("com.google.android.apps.nbu.paisa.user", "Google Pay"), ("com.phonepe.app", "PhonePe"),
                           ("net.one97.paytm", "Paytm"), ("com.sbi.lotusintouch", "YONO SBI"),
                           ("com.snapwork.hdfc", "HDFC Bank"), ("com.zerodha.kite3", "Kite"),
                           ("com.nextbillion.groww", "Groww"), ("com.binance.dev", "Binance"),
                           ("in.org.npci.upiapp", "BHIM"), ("com.google.android.apps.walletnfcrel", "Wallet"),
                           ("com.example.app", "Some Bank")):
            with self.subTest(pkg=pkg):
                self.assertTrue(phone.money_app(pkg, label))

    def test_everyday_apps_are_fine(self):
        for pkg, label in (("com.whatsapp", "WhatsApp"), ("com.android.settings", "Settings"),
                           ("com.instagram.android", "Instagram"), ("com.spotify.music", "Spotify"),
                           ("com.android.vending", "Play Store"), ("com.groupie.app", "Groupie"),
                           ("com.google.android.youtube", "YouTube")):
            with self.subTest(pkg=pkg):
                self.assertFalse(phone.money_app(pkg, label))

    def test_opening_a_money_app_is_refused(self):
        apps = {"google pay": ("Google Pay", "com.google.android.apps.nbu.paisa.user")}
        with mock.patch.object(phone, "available", return_value=""), \
                mock.patch.object(phone, "ready_screen", return_value=""), \
                mock.patch.object(phone, "app_map", return_value=apps), \
                mock.patch.object(phone, "mcp") as mcp:
            self.assertEqual(phone.phone_open_app("google pay"), phone.NO_MONEY)
        mcp.assert_not_called()


class ScreenMapTests(unittest.TestCase):
    def setUp(self):
        patches = [mock.patch.object(phone, "available", return_value=""),
                   mock.patch.object(phone, "foreground_package", return_value="com.whatsapp"),
                   mock.patch.object(phone, "SETTLE", 0),
                   mock.patch.object(phone, "_apps", {"whatsapp": ("WhatsApp", "com.whatsapp")})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.mcp = mock.patch.object(phone, "mcp", side_effect=self.fake_mcp).start()
        self.addCleanup(mock.patch.stopall)

    @staticmethod
    def fake_mcp(name, timeout=60, **args):
        if name == "mobile_list_elements_on_screen":
            return [{"type": "text", "text": SCREEN}]
        return [{"type": "text", "text": "ok"}]

    def calls(self, name):
        return [c for c in self.mcp.call_args_list if c.args[0] == name]

    def test_the_map_names_the_app_and_keeps_each_element(self):
        text = phone.screen_map()
        self.assertTrue(text.startswith("App in front: WhatsApp"))
        self.assertIn('@e3 ImageButton label="Send"', text)
        self.assertEqual(phone._last_map["@e3"], "Send")
        self.assertEqual(phone._last_map["@e2"], "Message")
        self.assertEqual(phone.label_at(950, 2050), "Send")
        self.assertEqual(phone.label_at(5, 2050), "Message")

    def test_long_screens_are_cut(self):
        long = SCREEN + "\n" + "\n".join(f'@e{i} TextView text="row {i}" at=0,{i} size=10x10' for i in range(9, 900))
        with mock.patch.object(phone, "mcp", return_value=[{"type": "text", "text": long}]):
            text = phone.screen_map()
        self.assertLess(len(text), phone.MAP_LIMIT + 200)
        self.assertIn("swipe up", text)

    def test_a_tap_returns_the_new_screen(self):
        phone.screen_map()
        out = phone.phone_tap(ref="@e1")
        self.assertIn("Tapped “Test chat”", out)
        self.assertIn("Screen now:", out)
        # the middle of the element the AI saw (mobile-mcp renumbers its refs as the screen changes)
        self.assertEqual(self.calls("mobile_click_on_screen_at_coordinates")[0].kwargs, {"x": 540, "y": 160})

    def test_tapping_by_the_text_on_the_button(self):
        phone.screen_map()
        self.assertIn("Tapped “Test chat”", phone.phone_tap(ref="test chat"))
        self.assertIn("nothing on the phone's screen now says 'Archive'", phone.phone_tap(ref="Archive"))
        with mock.patch.object(phone, "_last_map", {**phone._last_map, "@e6": "Test chat"}):
            self.assertIn("several elements say 'Test chat' (@e1, @e6)", phone.phone_tap(ref="Test chat"))
        self.assertEqual(len(self.calls("mobile_click_on_screen_at_coordinates")), 1)

    def test_a_phone_task_stops_after_too_many_actions(self):
        phone.screen_map()
        with mock.patch.object(phone, "_worker", object()), mock.patch.object(phone, "_actions", 0), \
                mock.patch.object(phone, "MAX_ACTIONS", 3):
            outs = [phone.phone_tap(ref="@e1") for _ in range(4)]
        self.assertTrue(all("Tapped" in o for o in outs[:3]))
        self.assertIn("too many steps", outs[3])
        self.assertEqual(len(self.calls("mobile_click_on_screen_at_coordinates")), 3)

    def test_several_keys_in_one_step(self):
        phone.screen_map()
        out = phone.phone_tap(refs=["@e1", "@e2"])
        self.assertIn("Tapped “Test chat”, “Message”.", out)
        self.assertEqual([c.kwargs for c in self.calls("mobile_click_on_screen_at_coordinates")],
                         [{"x": 540, "y": 160}, {"x": 450, "y": 2060}])
        with mock.patch("safety.allow", return_value=False):  # one risky key: nothing is tapped
            self.assertIn("said no", phone.phone_tap(refs=["@e1", "@e3"]))
        self.assertIn("@e99", phone.phone_tap(refs=["@e1", "@e99"]))
        self.assertEqual(len(self.calls("mobile_click_on_screen_at_coordinates")), 2)

    def test_an_old_or_made_up_ref_is_refused(self):
        phone.screen_map()
        self.assertIn("isn't on the phone's screen", phone.phone_tap(ref="@e99"))
        self.assertEqual(self.calls("mobile_click_on_screen_at_coordinates"), [])

    def test_send_asks_first_unless_the_task_asked_to_send(self):
        phone.screen_map()
        with mock.patch("safety.allow", return_value=False) as allow:
            self.assertIn("said no", phone.phone_tap(ref="@e3"))
            allow.assert_called_once()
        self.assertEqual(self.calls("mobile_click_on_screen_at_coordinates"), [])
        with mock.patch.object(phone, "_task", "send 'running late' to the test chat on WhatsApp"), \
                mock.patch("safety.allow", return_value=False) as allow:
            self.assertIn("Tapped “Send”", phone.phone_tap(ref="@e3"))
            allow.assert_not_called()

    def test_delete_always_asks_and_x_y_taps_are_checked_too(self):
        phone.screen_map()
        with mock.patch.object(phone, "_task", "delete the test chat"), \
                mock.patch("safety.allow", return_value=False) as allow:
            self.assertIn("said no", phone.phone_tap(ref="@e4"))
            self.assertIn("said no", phone.phone_tap(x=950, y=2050))  # the Send button, by its position
            self.assertEqual(allow.call_count, 2)

    def test_a_calculators_delete_key_is_just_a_backspace(self):
        phone.screen_map()
        with mock.patch.object(phone, "foreground_package", return_value="com.transsion.calculator"), \
                mock.patch("safety.allow", return_value=False) as allow:
            self.assertIn("Tapped", phone.phone_tap(ref="@e4"))
            allow.assert_not_called()

    def test_message_text_that_mentions_sending_is_not_a_button(self):
        phone.screen_map()
        with mock.patch("safety.allow", return_value=False) as allow:
            self.assertIn("Tapped", phone.phone_tap(ref="@e5"))
            allow.assert_not_called()

    def test_nothing_happens_inside_a_money_app(self):
        with mock.patch.object(phone, "foreground_package", return_value="com.phonepe.app"):
            self.assertEqual(phone.phone_type("100"), phone.NO_MONEY)
            self.assertEqual(phone.phone_swipe("up"), phone.NO_MONEY)
        self.assertEqual(self.calls("mobile_type_keys"), [])

    def test_typing_logs_only_the_length(self):
        steps = []
        with mock.patch.object(phone, "ON_STEP", steps.append):
            phone.phone_type("a private note", submit=True)
        self.assertEqual(steps, ["type 14 characters"])
        self.assertEqual(self.calls("mobile_type_keys")[0].kwargs, {"text": "a private note", "submit": True})

    def test_unknown_buttons_are_refused(self):
        self.assertIn("Buttons:", phone.phone_button("power"))
        self.assertIn("Pressed BACK", phone.phone_button("back"))


class PhoneStateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "phone.json"
        for p in (mock.patch.object(phone, "STATE_FILE", self.state), mock.patch.object(phone, "_serial", ""),
                  mock.patch.object(phone, "open_ports", return_value=[])):
            p.start()
            self.addCleanup(p.stop)

    def test_a_locked_phone_is_never_unlocked_by_jarvis(self):
        with mock.patch.object(phone, "screen_state", return_value="locked"):
            self.assertIn("locked", phone.ready_screen())

    def test_a_sleeping_screen_is_woken(self):
        states = iter(["off", "on"])
        with mock.patch.object(phone, "screen_state", side_effect=lambda: next(states)), \
                mock.patch.object(phone, "_shell") as shell, mock.patch("time.sleep"):
            self.assertEqual(phone.ready_screen(), "")
        shell.assert_called_once_with("input", "keyevent", "KEYCODE_WAKEUP")

    def test_connecting_explains_what_the_owner_must_do(self):
        with mock.patch.object(phone, "adb", side_effect=lambda *a, **k: "List of devices attached\n"):
            with self.assertRaises(phone.PhoneError) as e:
                phone.connect()
        self.assertIn("Wireless debugging", str(e.exception))

    @staticmethod
    def fake_adb(listening: str, mdns: bool = False, connected: list | None = None):
        """adb as a phone listening on `listening` (IP:port) would answer it."""
        connected = connected if connected is not None else []

        def run(*args, **kw):
            if args[:2] == ("mdns", "services"):
                return "List of discovered mdns services\n" + (
                    f"adb-ABC123\t_adb-tls-connect._tcp\t{listening}\n" if mdns else "")
            if args[0] == "connect":
                if args[1] == listening:
                    connected.append(listening)
                    return f"connected to {listening}"
                return f"failed to connect to {args[1]}"
            if args[0] == "devices":
                return "List of devices attached\n" + "".join(f"{s}\tdevice\n" for s in connected)
            return ""
        return run

    def test_wireless_debugging_is_found_by_itself(self):
        with mock.patch.object(phone, "adb", side_effect=self.fake_adb("192.168.1.20:41234", mdns=True)):
            self.assertEqual(phone.connect(), "192.168.1.20:41234")
        self.assertEqual(phone._remembered(), "192.168.1.20:41234")

    def test_the_last_address_is_tried_when_the_phone_doesnt_announce_it(self):
        self.state.write_text('{"address": "192.168.1.20:41234"}')
        with mock.patch.object(phone, "adb", side_effect=self.fake_adb("192.168.1.20:41234")):
            self.assertEqual(phone.connect(), "192.168.1.20:41234")
        phone.open_ports.assert_not_called()

    def test_a_new_port_after_a_restart_is_found(self):
        self.state.write_text('{"address": "192.168.1.20:41234"}')
        with mock.patch.object(phone, "adb", side_effect=self.fake_adb("192.168.1.20:39001")), \
                mock.patch.object(phone, "open_ports", return_value=[33000, 39001]) as ports:
            self.assertEqual(phone.connect(), "192.168.1.20:39001")
        ports.assert_called_once_with("192.168.1.20")
        self.assertEqual(phone._remembered(), "192.168.1.20:39001")

    def test_a_stale_wifi_link_is_dropped(self):
        calls = []

        def fake(*args, **kw):
            calls.append(args)
            return "List of devices attached\n192.168.1.20:41234\toffline\n" if args[0] == "devices" else ""
        with mock.patch.object(phone, "adb", side_effect=fake), self.assertRaises(phone.PhoneError):
            phone.connect()
        self.assertIn(("disconnect", "192.168.1.20:41234"), calls)

    def test_unavailable_phone_control_says_why(self):
        with mock.patch.object(phone, "ENABLED", False):
            self.assertIn("switched off", phone.phone_task("open settings"))


class WiringTests(unittest.TestCase):
    def test_every_phone_tool_is_registered_and_private(self):
        names = {t["name"] for t in phone.TOOLS}
        self.assertEqual(names, set(phone.FUNCTIONS))
        self.assertTrue(names <= {t["name"] for t in tools.TOOLS})
        self.assertTrue(names <= brain.PRIVATE_TOOLS)
        self.assertFalse(names & brain.GUEST_TOOLS)

    def test_the_main_brain_gets_phone_task_and_the_agent_gets_the_steps(self):
        b = brain.Brain.__new__(brain.Brain)
        b.allowed_tools = None
        main = {t["function"]["name"] for t in b._allowed(brain._to_openai_tools())}
        self.assertIn("phone_task", main)
        self.assertIn("phone_open_app", main)
        self.assertFalse(main & tools.WORKER_ONLY)
        b.allowed_tools = phone.STEP_TOOLS
        agent = {t["function"]["name"] for t in b._allowed(brain._to_openai_tools())}
        self.assertEqual(agent, phone.STEP_TOOLS)

    def test_the_main_brain_cant_call_a_step_tool_directly(self):
        b = brain.Brain.__new__(brain.Brain)
        b.allowed_tools = None
        self.assertIn("phone_task", b._approval_refusal("phone_tap", {"ref": "@e1"}))


if __name__ == "__main__":
    unittest.main()
