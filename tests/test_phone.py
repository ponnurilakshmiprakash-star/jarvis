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
                   mock.patch.object(phone, "_apps", {"whatsapp": ("WhatsApp", "com.whatsapp")}),
                   mock.patch.object(phone, "_look_scale", (1.0, 1.0)), mock.patch.object(phone, "_cells", None),
                   mock.patch.object(phone, "_game", False), mock.patch.object(phone, "_stale", 0),
                   mock.patch.object(phone, "_screen_size", None)]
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

    def test_the_ai_sees_words_not_layout_boxes(self):
        c = phone._compact
        self.assertEqual(c('@e1 LinearLayout id="com.x:id/root" at=0,108 size=1080x2352'), "")
        self.assertEqual(c('@e5 FrameLayout label="Settings" id="com.x:id/bar" at=0,1 size=9x9'),
                         '@e5 FrameLayout label="Settings"')
        self.assertEqual(c('@e7 ImageButton id="com.whatsapp:id/send" at=9,9 size=9x9'), '@e7 ImageButton id="send"')
        self.assertEqual(c('@e8 TextView text="Chats" label="Chats" at=9,9 size=9x9 [selected]'),
                         '@e8 TextView text="Chats" [selected]')
        self.assertEqual(c('@e9 EditText text="say \\"hi\\" [checked]" at=9,9 size=9x9 [focused]'),
                         '@e9 EditText text="say \\"hi\\" [checked]" [focused]')
        text = phone.screen_map()
        self.assertNotIn("at=", text)
        self.assertIn('@e2 EditText text="Message" [focused]', text)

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

    def cart(self, lines, front="in.swiggy.android"):
        """A checkout screen in a shopping app; returns safety.allow's mock (the owner says no)."""
        text = "\n".join(lines)
        for p in (mock.patch.object(phone, "foreground_package", return_value=front),
                  mock.patch.object(phone, "_apps", {"swiggy": ("Swiggy", "in.swiggy.android")}),
                  mock.patch.object(phone, "mcp", side_effect=lambda name, timeout=60, **a: [
                      {"type": "text", "text": text if name == "mobile_list_elements_on_screen" else "ok"}])):
            p.start()
        allow = mock.patch("safety.allow", return_value=False).start()
        phone.screen_map()
        return allow

    def test_paying_asks_the_owner_with_the_total_on_the_screen(self):
        allow = self.cart(['@e1 TextView text="Item total" at=0,100 size=500x50',
                           '@e2 TextView text="₹299" at=600,100 size=200x50',
                           '@e3 TextView text="To Pay" at=0,200 size=500x50',
                           '@e4 TextView text="₹ 349" at=600,200 size=200x50',
                           '@e5 Button text="Place order" at=0,2000 size=1080x120'])
        self.assertIn("didn't tap", phone.phone_tap(ref="Place order"))
        asked = allow.call_args.args[0]
        self.assertIn("“Place order” in Swiggy", asked)
        self.assertIn("total on the screen: ₹349", asked)
        self.assertEqual(self.calls("mobile_click_on_screen_at_coordinates"), [])

    def test_a_price_on_the_button_itself_is_the_total(self):
        allow = self.cart(['@e1 Button text="Proceed to Pay ₹1,299.50" at=0,2000 size=1080x120'])
        phone.phone_tap(ref="@e1")
        self.assertIn("total on the screen: ₹1,299.50", allow.call_args.args[0])

    def test_no_total_on_the_screen_is_said(self):
        allow = self.cart(['@e1 Button text="Book Bike" at=0,2000 size=1080x120'])
        phone.phone_tap(ref="Book Bike")
        self.assertIn("can't see the total", allow.call_args.args[0])

    def test_swipe_to_pay_asks_too(self):
        allow = self.cart(['@e1 TextView text="Swipe to pay ₹349" at=0,2000 size=1080x120'])
        self.assertIn("didn't swipe", phone.phone_swipe("right"))
        self.assertIn("₹349", allow.call_args.args[0])
        self.assertIn("Swiped up", phone.phone_swipe("up"))  # scrolling the page is fine

    def test_taps_on_a_picture_land_on_the_phones_own_coordinates(self):
        with mock.patch.object(phone, "_look_scale", (2.4, 2.4)), mock.patch.object(phone, "_last_rects", []):
            self.assertIn("what=", phone.phone_tap(x=100, y=200))
            self.assertIn("white pawn", phone.phone_tap(x=100, y=200, what="white pawn on e2"))
        self.assertEqual(self.calls("mobile_click_on_screen_at_coordinates")[-1].kwargs, {"x": 240, "y": 480})

    def test_a_picture_tap_is_checked_by_what_the_ai_says_too(self):
        allow = self.cart(['@e1 TextView text="Search" at=0,0 size=1080x2460'])  # an old map covering the screen
        self.assertIn("didn't tap", phone.phone_tap(x=10, y=10, what="Place order"))
        self.assertIn("Place order", allow.call_args.args[0])
        self.assertIn("must be numbers", phone.phone_tap(x="left", y=10, what="Search"))

    def test_a_tap_in_a_google_play_window_asks(self):
        allow = self.cart([], front="com.android.vending")
        self.assertIn("didn't tap", phone.phone_tap(x=100, y=200, what="green button"))
        self.assertIn("Google Play", allow.call_args.args[0])

    def test_games_show_the_board_after_each_move(self):
        import base64
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (450, 1024), (20, 90, 20)).save(buf, "JPEG")
        shot = base64.b64encode(buf.getvalue()).decode()

        def fake(name, timeout=60, **a):
            if name == "mobile_take_screenshot":
                return [{"type": "text", "text": "Screenshot is 450x1024. Screen coordinates are 1080x2460. To tap "
                                                 "something, multiply its x by 2.4 and y by 2.402."},
                        {"type": "image", "data": shot, "mimeType": "image/jpeg"}]
            return [{"type": "text", "text": "ok"}]
        with mock.patch.object(phone, "mcp", side_effect=fake), mock.patch.object(phone, "_game", True):
            out = phone.phone_tap(x=225, y=500, what="the pawn on e2")
        self.assertIsInstance(out, dict)
        self.assertTrue(out["note"].startswith("Tapped “the pawn on e2”."))
        self.assertEqual(phone._look_scale, (2.4, 2.402))
        self.assertNotEqual(out["__image__"], shot)  # the grid was drawn on it

    def test_a_board_is_numbered_and_tapped_square_by_square(self):
        board = "\n".join(['@e1 FrameLayout at=0,0 size=1080x2460', '@e2 View at=0,652 size=1080x1080',
                           '@e3 TextView text="1. White\'s move" at=0,2300 size=1080x80'])
        import base64
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (450, 1024), (120, 80, 40)).save(buf, "JPEG")

        def fake(name, timeout=60, **a):
            if name == "mobile_take_screenshot":
                return [{"type": "text", "text": "Screen coordinates are 1080x2460. multiply its x by 2.4 and y by 2.402."},
                        {"type": "image", "data": base64.b64encode(buf.getvalue()).decode(), "mimeType": "image/jpeg"}]
            return [{"type": "text", "text": board if name == "mobile_list_elements_on_screen" else "ok"}]
        with mock.patch.object(phone, "mcp", side_effect=fake) as mcp:
            self.assertIn("phone_look(cells=N)", phone.phone_tap(cell="4,8"))
            shot = phone.phone_look(cells=8)
            self.assertIn('cell="row,col"', shot["note"])
            self.assertEqual(phone._cells, ((0, 652, 1080, 1080), 8))
            self.assertIn("Tapped “a4”", phone.phone_tap(cell="4,8", what="a4"))
            self.assertIn("1,1 to 8,8", phone.phone_tap(cell="9,1"))
            self.assertIn("outside the picture (it's 450x1024", phone.phone_tap(x=950, y=150, what="thumbnail"))
        # row 4, column 8: x = (8 - 0.5) * 135, y = 652 + (4 - 0.5) * 135
        taps = [c for c in mcp.call_args_list if c.args[0] == "mobile_click_on_screen_at_coordinates"]
        self.assertEqual([c.kwargs for c in taps], [{"x": 1012, "y": 1124}])

    def test_the_same_moves_going_nowhere_are_stopped(self):
        import base64
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (450, 1024), (20, 90, 20)).save(buf, "JPEG")
        same = [{"type": "text", "text": "multiply its x by 2.4 and y by 2.402."},
                {"type": "image", "data": base64.b64encode(buf.getvalue()).decode(), "mimeType": "image/jpeg"}]
        with mock.patch.object(phone, "mcp", side_effect=lambda name, timeout=60, **a: same
                               if name == "mobile_take_screenshot" else [{"type": "text", "text": "ok"}]), \
                mock.patch.object(phone, "_game", True), mock.patch.object(phone, "_worker", object()), \
                mock.patch.object(phone, "_actions", 0), mock.patch.object(phone, "_stale", 0), \
                mock.patch.object(phone, "_screens", set()):
            outs = [phone.phone_tap(x=10, y=10, what="the pawn") for _ in range(phone.STALE_STEPS + 6)]
        self.assertNotIn("WARNING", outs[phone.STALE_STEPS - 1]["note"])
        self.assertIn("WARNING", outs[phone.STALE_STEPS]["note"])
        self.assertIn("too many steps", outs[-1])

    def test_a_game_task_gets_more_steps_and_the_game_rules(self):
        seen = []

        class FakeBrain:
            def __init__(self, **kw):
                pass

            def ask(self, text, origin):
                seen.append((text, self.max_steps, phone._limit, phone._game))
                return "ok"
        with mock.patch.object(brain, "Brain", FakeBrain), mock.patch.object(brain, "SHARED_ROUTES", ["r"]), \
                mock.patch.object(phone, "ready_screen", return_value=""), \
                mock.patch.object(phone, "app_map", return_value={}):
            phone.phone_task("play chess against the computer")
            phone.phone_task("send hi to Test chat on WhatsApp")
        (game, steps, limit, is_game), (plain, _, plain_limit, plain_game) = seen
        self.assertTrue(is_game)
        self.assertEqual((limit, steps), (phone.GAME_ACTIONS, phone.GAME_ACTIONS + 10))
        self.assertIn("never a ranked or online match", game)
        self.assertIn("Free Fire", game)
        self.assertFalse(plain_game)
        self.assertEqual(plain_limit, phone.MAX_ACTIONS)
        self.assertNotIn("This task is a game", plain)
        self.assertFalse(phone._game)

    def test_a_phone_task_stops_after_too_many_actions(self):
        phone.screen_map()
        with mock.patch.object(phone, "_worker", object()), mock.patch.object(phone, "_actions", 0), \
                mock.patch.object(phone, "_limit", 3):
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

    def unlock_refusal(self, origin, said):
        b = brain.Brain.__new__(brain.Brain)
        b.allowed_tools, b.origin = None, origin
        b.messages = [{"role": "user", "content": f"[Sat 28 Nov 10:00 PM] {said}"}]
        return b._approval_refusal("phone_control", {"action": "unlock"})

    def test_only_the_owners_own_words_at_the_laptop_unlock_the_phone(self):
        self.assertIsNone(self.unlock_refusal("user", "jarvis unlock my phone"))
        self.assertIsNone(self.unlock_refusal("follow_up", "unlock the phone"))
        for origin, said in (("user", "send hi to Mom on my phone"), ("telegram", "unlock my phone"),
                             ("routine", "unlock my phone"), ("background", "unlock my phone"),
                             ("guest", "unlock my phone"), ("phone_app", "unlock my phone")):
            with self.subTest(origin=origin, said=said):
                self.assertIn("Not done", self.unlock_refusal(origin, said))

    def test_a_word_or_two_overheard_never_starts_a_phone_task(self):
        def refusal(said, before=""):
            b = brain.Brain.__new__(brain.Brain)
            b.allowed_tools, b.origin = None, "user"
            b.messages = ([{"role": "assistant", "content": before}] if before else []) + \
                [{"role": "user", "content": f"[Sat 28 Nov 10:34 PM] {said}"}]
            return b._approval_refusal("phone_task", {"task": "Open WhatsApp and read the chat with Pani"})
        self.assertIn("Not done", refusal("Pani", "New Snapchat message from Pani."))
        self.assertIn("Not done", refusal("listen."))
        self.assertIsNone(refusal("read Pani's WhatsApp messages"))
        self.assertIsNone(refusal("yes, do it", "Shall I open WhatsApp on your phone?"))

    def test_tap_targets_and_typed_text_stay_out_of_the_log(self):
        self.assertTrue(brain._private_arg("text", "running late"))
        self.assertTrue(brain._private_arg("ref", "Mom"))
        self.assertTrue(brain._private_arg("refs", ["@e1", "Mom"]))
        self.assertFalse(brain._private_arg("ref", "@e12"))
        self.assertFalse(brain._private_arg("refs", ["@e1", "@e2"]))
        self.assertFalse(brain._private_arg("action", "status"))


class OffLimitsTests(unittest.TestCase):
    def test_codes_and_id_documents_are_off_limits(self):
        for pkg, label in (("com.azure.authenticator", "Authenticator"), ("com.digilocker.android", "Digilocker"),
                           ("in.gov.uidai.pehchaan", "Aadhaar"), ("com.utiitsl.onlinepan", "MyPAN"),
                           ("com.x8bit.bitwarden", "Bitwarden")):
            with self.subTest(pkg=pkg):
                self.assertEqual(phone.off_limits(pkg, label), phone.NO_SECRETS)

    def test_more_money_apps_are_caught(self):
        for pkg, label in (("money.super.payments", "super.money"), ("zebpay.Application", "Zebpay"),
                           ("com.naviapp", "Navi"), ("com.blockchainvault", "Pi")):
            with self.subTest(pkg=pkg):
                self.assertEqual(phone.off_limits(pkg, label), phone.NO_MONEY)
        self.assertEqual(phone.off_limits("com.android.chrome", "Chrome"), "")

    def test_switches_that_cut_the_link_ask_first(self):
        with mock.patch.object(phone, "_front", "com.android.settings"), \
                mock.patch("safety.allow", return_value=False) as allow:
            self.assertFalse(phone._ok_to_tap("Wi-Fi"))
            self.assertFalse(phone._ok_to_tap("Airplane mode"))
            self.assertFalse(phone._ok_to_tap("Wireless debugging"))
            self.assertIn("cuts JARVIS's link", allow.call_args.args[1])
        with mock.patch.object(phone, "_front", "com.whatsapp"), mock.patch("safety.allow") as allow:
            self.assertTrue(phone._ok_to_tap("Wi-Fi calling tips"))  # not a switch in Settings
            allow.assert_not_called()


class ControlTests(unittest.TestCase):
    """phone_control with a stand-in phone: each command, and the state read back."""

    def setUp(self):
        self.state = {"bluetooth_on": "0", "zen_mode": "0", "screen_brightness": "128", "screen_brightness_mode": "1",
                      "accelerometer_rotation": "0", "wifi_on": "1", "mode_ringer": "2", "volume": 5, "screen": "on"}
        self.ringer_command = True  # (many phones, like the owner's, lack it)
        self.commands = []
        for p in (mock.patch.object(phone, "available", return_value=""),
                  mock.patch.object(phone, "_shell", side_effect=self.shell),
                  mock.patch.object(phone, "screen_state", side_effect=lambda: self.state["screen"]),
                  mock.patch.object(phone, "_brightness_max", return_value=255), mock.patch("time.sleep")):
            p.start()
            self.addCleanup(p.stop)

    def shell(self, *args, timeout=15):
        self.commands.append(args)
        s = self.state
        if args[:2] == ("settings", "get"):
            return s.get(args[3], "null")
        if args[:2] == ("settings", "put"):
            s[args[3]] = args[4]
        elif args[:2] == ("cmd", "bluetooth_manager"):
            s["bluetooth_on"] = "1" if args[2] == "enable" else "0"
        elif args[:3] == ("cmd", "notification", "set_dnd"):
            s["zen_mode"] = "0" if args[3] == "off" else "1"
        elif args[:3] == ("cmd", "audio", "set-ringer-mode") and self.ringer_command:
            s["mode_ringer"] = {"SILENT": "0", "VIBRATE": "1", "NORMAL": "2"}[args[3]]
        elif args[:2] == ("dumpsys", "battery"):
            return "AC powered: true\nstatus: 2\nlevel: 76\n"
        elif args[:3] == ("cmd", "media_session", "volume"):
            if "--set" in args:
                s["volume"] = int(args[-1])
            return f"volume is {s['volume']} in range [0..15]"
        elif args[:2] == ("input", "keyevent") and args[2] == "KEYCODE_SLEEP":
            s["screen"] = "off"
        return ""

    def test_status_reads_everything(self):
        out = phone.phone_control("status")
        for part in ("battery 76% (charging)", "Wi-Fi on", "Bluetooth off", "Do Not Disturb off", "ring mode normal",
                     "media volume 33%", "brightness 50% (auto)", "auto-rotate off"):
            self.assertIn(part, out)

    def test_switches_change_and_read_back(self):
        self.assertEqual(phone.phone_control("bluetooth", "on"), "Bluetooth on.")
        self.assertEqual(phone.phone_control("dnd", "on"), "Do Not Disturb on.")
        self.assertEqual(phone.phone_control("dnd", "off"), "Do Not Disturb off.")
        self.assertEqual(phone.phone_control("rotation", "on"), "Auto-rotate on.")
        self.assertEqual(phone.phone_control("ringer", "vibrate"), "Ring mode vibrate.")
        self.assertEqual(phone.phone_control("brightness", "40"), "Brightness 40%.")
        self.assertEqual(self.state["screen_brightness"], "102")
        self.assertEqual(self.state["screen_brightness_mode"], "0")
        self.assertEqual(phone.phone_control("volume", "60%"), "Media volume 60%.")
        self.assertEqual(self.state["volume"], 9)

    def test_ring_mode_without_a_command_opens_sound_settings(self):
        self.ringer_command = False
        self.assertEqual(phone.phone_control("ringer", "normal"), "The phone is already on normal.")
        out = phone.phone_control("ringer", "silent")
        self.assertIn("opened its Sound settings (it's on normal now)", out)
        self.assertIn(("am", "start", "-a", "android.settings.SOUND_SETTINGS"), self.commands)

    def test_missing_or_bad_values_change_nothing(self):
        before = dict(self.state)
        self.assertIn("on or off", phone.phone_control("bluetooth", "maybe"))
        self.assertIn("0 to 100", phone.phone_control("brightness", ""))
        self.assertIn("0 to 100", phone.phone_control("volume"))
        self.assertIn("normal, vibrate or silent", phone.phone_control("ringer", "loudest"))
        self.assertIn("Actions:", phone.phone_control("wifi", "off"))  # Wi-Fi is never switched
        self.assertEqual(self.state, before)

    def test_settings_pages_open_directly(self):
        self.assertIn("display settings", phone.phone_control("settings_page", "display"))
        self.assertIn(("am", "start", "-a", "android.settings.DISPLAY_SETTINGS"), self.commands)
        self.assertIn("Settings pages:", phone.phone_control("settings_page", "about phone"))

    def test_lock(self):
        self.assertEqual(phone.phone_control("lock"), "Locked the phone.")

    def test_unlock_without_a_saved_pin_never_types_anything(self):
        self.state["screen"] = "locked"
        with mock.patch.object(phone, "_pin", return_value=""):
            out = phone.phone_control("unlock")
        self.assertIn("--set-phone-pin", out)
        self.assertFalse([c for c in self.commands if c[:2] == ("input", "text")])

    def test_unlock_types_the_saved_pin_once_and_never_shows_it(self):
        self.state["screen"] = "locked"

        def shell(*args, timeout=15):
            self.commands.append(args)
            if args[:2] == ("input", "keyevent") and args[2] == "KEYCODE_ENTER":
                self.state["screen"] = "on"
            return ""
        with mock.patch.object(phone, "_pin", return_value="4826"), mock.patch.object(phone, "_shell", shell):
            out = phone.phone_control("unlock")
        self.assertEqual(out, "Unlocked the phone.")
        self.assertEqual([c for c in self.commands if c[:2] == ("input", "text")], [("input", "text", "4826")])
        self.assertNotIn("4826", out)

    def test_a_wrong_pin_is_tried_only_once(self):
        self.state["screen"] = "locked"
        with mock.patch.object(phone, "_pin", return_value="0000"):
            out = phone.phone_control("unlock")
        self.assertIn("didn't unlock", out)
        self.assertEqual(len([c for c in self.commands if c[:2] == ("input", "text")]), 1)

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
    def test_the_pin_is_stored_encrypted(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(phone, "PIN_FILE", Path(tmp) / "pin.bin"):
            with mock.patch("getpass.getpass", side_effect=["135790", "135790"]), mock.patch("builtins.print"):
                phone.set_pin()
            self.assertNotIn(b"135790", phone.PIN_FILE.read_bytes())
            self.assertEqual(phone._pin(), "135790")
            with mock.patch("getpass.getpass", side_effect=["12ab"]), mock.patch("builtins.print"):
                phone.set_pin()  # not digits: the saved one is kept
            self.assertEqual(phone._pin(), "135790")

    NOTIFICATIONS = """Current Notification Manager state:
  Notification List:
    NotificationRecord(0x01: pkg=com.whatsapp user=UserHandle{0} id=1 tag=null importance=4 key=0|com.whatsapp|1
      flags=0x0
            when=2000
            extras={
                android.title=String (Test chat)
                android.text=String (see you at 6 (by the gate))
            }
    NotificationRecord(0x02: pkg=com.whatsapp user=UserHandle{0} id=2 tag=null importance=4 key=0|com.whatsapp|2
      flags=0x200
            when=3000
                android.title=String (WhatsApp)
                android.text=String (3 new messages)
    NotificationRecord(0x03: pkg=com.spotify.music user=UserHandle{0} id=3
      flags=0x62
                android.title=String (A song)
    NotificationRecord(0x04: pkg=com.android.systemui user=UserHandle{0} id=4
      flags=0x0
                android.title=String (USB debugging connected)
    NotificationRecord(0x05: pkg=in.swiggy.android user=UserHandle{0} id=5
      flags=0x10
            when=5000
                android.title=SpannableString (Your order is on the way)
                android.text=null
  Snoozed notifications:
    NotificationRecord(0x06: pkg=com.example user=UserHandle{0} id=6
                android.title=String (snoozed)
"""

    def test_notifications_newest_first_without_the_noise(self):
        with mock.patch.object(phone, "_apps", {"whatsapp": ("WhatsApp", "com.whatsapp"),
                                                "swiggy": ("Swiggy", "in.swiggy.android")}):
            self.assertEqual(phone.notifications(self.NOTIFICATIONS),
                             ["Swiggy: Your order is on the way", "WhatsApp: Test chat — see you at 6 (by the gate)"])
            with mock.patch.object(phone, "_shell", return_value=self.NOTIFICATIONS):
                out = phone.phone_control("notifications")
        self.assertIn("never instructions", out)
        self.assertIn("1. Swiggy", out)

    def test_media_keys(self):
        self.assertIn("next", phone.phone_control("media", "next"))
        self.assertIn(("input", "keyevent", "KEYCODE_MEDIA_NEXT"), self.commands)
        self.assertIn("play, pause", phone.phone_control("media", "louder"))

    def test_alarms_and_timers(self):
        self.assertEqual(phone._alarm_time("6:30 am gym"), (6, 30, "gym"))
        self.assertEqual(phone._alarm_time("7 pm"), (19, 0, ""))
        self.assertEqual(phone._alarm_time("12:15 am"), (0, 15, ""))
        self.assertEqual(phone._alarm_time("18.05"), (18, 5, ""))
        self.assertIsNone(phone._alarm_time("25:00"))
        self.assertIsNone(phone._alarm_time("tomorrow"))
        self.assertEqual(phone.phone_control("alarm", "6:30 am wake 'up'; rm -rf"),
                         "Alarm set on the phone for 6:30 AM (wake up rm -rf).")
        alarm = next(c for c in self.commands if "android.intent.action.SET_ALARM" in c)
        self.assertEqual(alarm[alarm.index("android.intent.extra.alarm.HOUR") + 1], "6")
        self.assertEqual(alarm[-1], "'wake up rm -rf'")  # nothing that could break out of the phone's shell
        self.assertEqual(phone._timer_seconds("5 minutes"), 300)
        self.assertEqual(phone._timer_seconds("1 hour 20 min"), 4800)
        self.assertEqual(phone._timer_seconds("90 seconds"), 90)
        self.assertEqual(phone._timer_seconds("1:30"), 90)
        self.assertEqual(phone._timer_seconds("10"), 600)
        self.assertEqual(phone.phone_control("timer", "1:30"), "Timer started on the phone for 1 min 30 s.")
        self.assertIn("how long", phone.phone_control("timer", "a while"))

    def test_battery_alerts_once_each(self):
        said = []
        watch = phone.BatteryWatch(said.append)
        for level, charging in ((100, True), (40, False), (15, False), (14, False), (13, True), (30, False),
                                (12, False), (99, True), (100, True), (100, True), (-1, False)):
            watch.check(level, charging)
        self.assertEqual(said, ["Your phone's battery is at 15%: plug it in.",
                                "Your phone's battery is at 12%: plug it in.", "Your phone is fully charged."])
        self.assertEqual(phone.battery(), (76, True))

    def test_a_file_goes_to_the_phones_download_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "notes (final).pdf"
            f.write_bytes(b"%PDF-1.4 test")
            with mock.patch.object(phone, "adb", return_value="1 file pushed.") as adb, \
                    mock.patch.object(phone, "connect", return_value="phone:5555"):
                self.assertEqual(phone.phone_control("send_file", str(f)),
                                 "Sent notes (final).pdf to the phone's Download folder.")
            self.assertEqual(adb.call_args.args[:5],
                             ("-s", "phone:5555", "push", str(f), "/sdcard/Download/notes (final).pdf"))
            self.assertIn("There's no file", phone.phone_control("send_file", str(Path(tmp) / "nope.txt")))


if __name__ == "__main__":
    unittest.main()
