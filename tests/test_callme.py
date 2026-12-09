"""callme: CallMeBot replies seen on 2026-11-28 (FLOOD after "Autorization OK", not authorized, two calls within
65 s) with background retries, and Twilio calls (request shape, TwiML, error hints, the no-answer check, fallback to
CallMeBot). All network calls are stubbed; nothing rings."""
import os
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import callme  # noqa: E402
import tools  # noqa: E402

JS = '<script>window.dataLayer = window.dataLayer || []; function gtag(){dataLayer.push(arguments);}</script>'
HEAD = (JS + "<p>Checking Authorization for @someone_test...</p><p>Using bot: @CallMeBot_API16 Autorization OK "
        "User:@someone_test Text to speech:Hello Converting mp3 file. Starting Telegram Audio Call.</p>"
        "<p>Checking if line is busy... Script started!</p><p>Script ended before Timeout.</p>")
FLOOD = HEAD + ("<p>Error: FLOOD - Too many users making calls at this time. This call was skipped. If the issue "
                "persist, please contact support@callmebot.com</p><p>End.-</p>")
GOOD = HEAD + "<p>End.-</p>"
NOAUTH = (JS + "<p>Checking Authorization for @someone_test... Using bot: @CallMeBot_API Authorization for user "
               "@someone_test is not received. Warning! User not authorized. </p>")
TWO = JS + "<p>ERROR: Two calls to the same user (@someone_test) within 65 seconds is not allowed.</p>"
DISABLED = HEAD + "<p>Error: Calls disabled in the Telegram Security Settings</p>"
ENV = ("JARVIS_CALL_ME", "JARVIS_CALL_PROVIDER", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER",
       "JARVIS_CALL_PHONE", "JARVIS_NTFY_TOPIC", "JARVIS_NTFY_SERVER", "JARVIS_NTFY_TOKEN")


def settle(name):
    for _ in range(300):
        if not any(t.name == name and t.is_alive() for t in threading.enumerate()):
            return
        time.sleep(0.02)
    raise AssertionError(f"{name} thread still running")


class CallMeTest(unittest.TestCase):
    def setUp(self):
        self.saved = {k: os.environ.get(k) for k in ENV}
        for k in ENV:
            os.environ.pop(k, None)
        os.environ["JARVIS_CALL_ME"] = "@someone_test"
        self.patch = {n: getattr(callme, n) for n in ("MIN_GAP", "BUSY_WAIT", "WATCH_WAITS", "_get",
                                                      "_twilio_request", "_ntfy_post")}
        callme.MIN_GAP, callme.BUSY_WAIT, callme.WATCH_WAITS = 0, 0, (0, 0)
        self.told = []
        self.notify = tools.NOTIFY
        tools.NOTIFY = self.told.append

    def tearDown(self):
        settle("call-me-retry")
        settle("call-me-watch")
        for n, v in self.patch.items():
            setattr(callme, n, v)
        tools.NOTIFY = self.notify
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def replies(self, *bodies):
        seq, calls = list(bodies), []

        def get(url, timeout=30):
            calls.append(url)
            return 200, seq.pop(0)
        callme._get = get
        return calls

    # ---- CallMeBot
    def test_good_call(self):
        self.replies(GOOD)
        self.assertEqual(callme.call_now("hi"), "Calling your phone on Telegram now.")

    def test_not_authorized_gives_setup_hint(self):
        self.replies(NOAUTH)
        r = callme.call_now("hi")
        self.assertTrue(r.startswith("The call didn't go through"), r)
        self.assertIn("/start", r)
        self.assertNotIn("gtag", r)

    def test_error_after_authorization_is_a_failure(self):
        calls = self.replies(DISABLED)
        r = callme.call_now("hi")
        self.assertIn("Calls disabled in the Telegram Security Settings", r)
        self.assertEqual(len(calls), 1)

    def test_flood_then_through(self):
        calls = self.replies(FLOOD, GOOD)
        r = callme.call_now("hi")
        self.assertTrue(r.startswith(callme.BUSY_NOTE), r)
        settle("call-me-retry")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.told, ["The call got through on another try: your phone is ringing on Telegram."])

    def test_flood_every_time(self):
        calls = self.replies(*[FLOOD] * callme.BUSY_TRIES)
        callme.call_now("hi")
        settle("call-me-retry")
        self.assertEqual(len(calls), callme.BUSY_TRIES)
        self.assertEqual(len(self.told), 1)
        self.assertTrue(self.told[0].startswith("I couldn't call you") and "FLOOD" in self.told[0], self.told)

    def test_two_calls_within_65s_is_busy(self):
        calls = self.replies(TWO, GOOD)
        self.assertTrue(callme.call_now("hi").startswith(callme.BUSY_NOTE))
        settle("call-me-retry")
        self.assertEqual(len(calls), 2)

    def test_scheduled_call_on_busy_line_reports_once(self):
        self.replies(FLOOD, GOOD)
        callme.call_later("hi", 0.0005)
        time.sleep(0.3)
        settle("call-me-retry")
        self.assertEqual(self.told, ["The call got through on another try: your phone is ringing on Telegram."])

    # ---- Twilio
    def twilio_on(self, provider=None):
        os.environ.update(TWILIO_ACCOUNT_SID="ACtest", TWILIO_AUTH_TOKEN="tok", TWILIO_FROM_NUMBER="+1 555 010 0000",
                          JARVIS_CALL_PHONE="918000000000")
        if provider:
            os.environ["JARVIS_CALL_PROVIDER"] = provider

    def twilio_replies(self, *answers):
        seq, calls = list(answers), []

        def req(path, fields=None, timeout=30):
            calls.append((path, fields))
            return seq.pop(0)
        callme._twilio_request = req
        return calls

    def test_provider_choice(self):
        self.assertEqual(callme.provider(), "callmebot")
        self.twilio_on()
        self.assertEqual(callme.provider(), "twilio")
        os.environ["JARVIS_CALL_PROVIDER"] = "callmebot"
        self.assertEqual(callme.provider(), "callmebot")

    def test_twilio_call_and_answered(self):
        self.twilio_on()
        calls = self.twilio_replies((201, {"sid": "CA1", "status": "queued"}), (200, {"status": "completed"}))
        self.assertEqual(callme.call_now("Leave for the exam <now> & go"), "Calling your phone now.")
        settle("call-me-watch")
        path, fields = calls[0]
        self.assertEqual(path, "Calls.json")
        self.assertEqual((fields["To"], fields["From"]), ("+918000000000", "+15550100000"))
        self.assertIn("Leave for the exam &lt;now&gt; &amp; go", fields["Twiml"])
        self.assertEqual(fields["Twiml"].count("<Say "), callme.REPEAT)
        self.assertTrue(fields["Twiml"].startswith("<Response>") and fields["Twiml"].endswith("</Response>"))
        self.assertEqual(calls[1], ("Calls/CA1.json", None))
        self.assertEqual(self.told, [])

    def test_twilio_no_answer_is_told(self):
        self.twilio_on()
        self.twilio_replies((201, {"sid": "CA2"}), (200, {"status": "ringing"}), (200, {"status": "no-answer"}))
        callme.call_now("Time to leave")
        settle("call-me-watch")
        self.assertEqual(self.told, ["I called your phone but nobody answered. The message was: Time to leave"])

    def test_twilio_trial_unverified_number_hint_and_fallback(self):
        self.twilio_on()
        self.twilio_replies((400, {"code": 21219, "message": "The number +918000000000 is unverified."}))
        self.replies(GOOD)
        r = callme.call_now("hi")
        self.assertIn("Twilio 21219", r)
        self.assertIn("Verified Caller IDs", r)
        self.assertTrue(r.endswith("Trying a Telegram call instead: Calling your phone on Telegram now."), r)

    def test_twilio_only_no_fallback(self):
        self.twilio_on("twilio")
        self.twilio_replies((401, {"code": 20003, "message": "Authenticate"}))
        calls = self.replies(GOOD)
        r = callme.call_now("hi")
        self.assertIn("Account SID or Auth Token", r)
        self.assertEqual(calls, [])

    def test_status_hides_most_of_the_number(self):
        self.twilio_on()
        s = callme.call_me("status")
        self.assertIn("+91800000****", s)
        self.assertNotIn("+918000000000", s)

    # ---- ntfy
    def ntfy_on(self, ok=True):
        os.environ["JARVIS_NTFY_TOPIC"] = "jarvis-test-topic"
        sent = []

        def post(url, text, headers, timeout=20):
            sent.append((url, text, headers))
            if ok:
                return 200, '{"id":"x1"}'
            return 429, '{"code":42901,"http":429,"error":"limit reached: too many requests"}'
        callme._ntfy_post = post
        return sent

    def test_ntfy_when_callmebot_is_busy(self):
        sent = self.ntfy_on()
        calls = self.replies(FLOOD, GOOD)
        r = callme.call_now("Wake up")
        self.assertEqual(r, f"{callme.BUSY_NOTE}, so I sent you an urgent alert through ntfy instead.")
        settle("call-me-retry")
        self.assertEqual(len(calls), 1)  # no more tries once the alert went out
        url, text, headers = sent[0]
        self.assertEqual((url, text), ("https://ntfy.sh/jarvis-test-topic", "Wake up"))
        self.assertEqual((headers["Priority"], headers["Title"]), ("5", "JARVIS is calling"))
        self.assertNotIn("Authorization", headers)

    def test_ntfy_failing_keeps_retrying_the_call(self):
        self.ntfy_on(ok=False)
        calls = self.replies(FLOOD, GOOD)
        self.assertTrue(callme.call_now("hi").startswith(callme.BUSY_NOTE + " (too many calls)"))
        settle("call-me-retry")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.told, ["The call got through on another try: your phone is ringing on Telegram."])

    def test_ntfy_after_a_failed_call(self):
        sent = self.ntfy_on()
        self.replies(NOAUTH)
        r = callme.call_now("hi")
        self.assertTrue(r.startswith("The call didn't go through"), r)
        self.assertTrue(r.endswith("Sent an urgent alert to your phone (ntfy)."), r)
        self.assertEqual(len(sent), 1)

    def test_ntfy_only_without_telegram(self):
        os.environ.pop("JARVIS_CALL_ME")
        sent = self.ntfy_on()
        calls = self.replies()
        self.assertEqual(callme.provider(), "ntfy")
        self.assertTrue(callme.can_call())
        self.assertEqual(callme.call_now("hi"), "Sent an urgent alert to your phone (ntfy).")
        self.assertEqual((len(sent), calls), (1, []))

    def test_scheduled_ntfy_alert_is_not_a_failure(self):
        os.environ.pop("JARVIS_CALL_ME")
        sent = self.ntfy_on()
        callme.call_later("hi", 0.0005)
        time.sleep(0.3)
        self.assertEqual((len(sent), self.told), (1, []))

    def test_one_named_service_means_no_ntfy(self):
        sent = self.ntfy_on()
        os.environ["JARVIS_CALL_PROVIDER"] = "callmebot"
        self.replies(NOAUTH)
        callme.call_now("hi")
        self.assertEqual(sent, [])

    def test_twilio_failing_without_telegram_sends_ntfy(self):
        os.environ.pop("JARVIS_CALL_ME")
        self.twilio_on()
        sent = self.ntfy_on()
        self.twilio_replies((400, {"code": 21219, "message": "unverified"}))
        r = callme.call_now("hi")
        self.assertIn("Twilio 21219", r)
        self.assertTrue(r.endswith("Sent an urgent alert to your phone (ntfy)."), r)
        self.assertEqual(len(sent), 1)

    def test_ntfy_error_and_status_hides_the_topic(self):
        os.environ.pop("JARVIS_CALL_ME")
        self.ntfy_on(ok=False)
        r = callme.call_now("hi")
        self.assertIn("ntfy 429: limit reached", r)
        s = callme.call_me("status")
        self.assertIn("jarvis-****", s)
        self.assertNotIn("jarvis-test-topic", s)
        os.environ["JARVIS_CALL_ME"] = "@someone_test"
        s = callme.call_me("status")
        self.assertIn("@someone_test", s)
        self.assertIn("urgent alert through ntfy (topic jarvis-****)", s)


class TwilioVoiceSettingTest(unittest.TestCase):
    """TWILIO_VOICE is the Twilio voice; an older JARVIS_CALL_VOICE with a Twilio voice name still works."""

    def test_twilio_voice_wins_when_both_are_set(self):
        self.assertEqual(callme._pick_voice("Polly.Joanna", "Polly.Brian"), ("Polly.Joanna", ""))

    def test_old_call_voice_is_kept_for_twilio_and_noted(self):
        voice, note = callme._pick_voice("", "Polly.Brian")
        self.assertEqual(voice, "Polly.Brian")
        self.assertIn("JARVIS_CALL_VOICE=Polly.Brian", note)
        self.assertIn("TWILIO_VOICE", note)

    def test_an_edge_tts_voice_never_reaches_twilio(self):
        for edge in ("en-GB-RyanNeural", "en-US-AndrewNeural", "en-IN-NeerjaNeural"):
            self.assertEqual(callme._pick_voice("", edge), ("Polly.Brian", ""), edge)

    def test_default_voice(self):
        self.assertEqual(callme._pick_voice("", ""), ("Polly.Brian", ""))

    def test_twiml_carries_the_chosen_voice(self):
        saved = callme.TWILIO_VOICE
        callme.TWILIO_VOICE = "Polly.Joanna"
        try:
            self.assertIn('<Say voice="Polly.Joanna"', callme._twiml("hi"))
        finally:
            callme.TWILIO_VOICE = saved

    def test_startup_honours_the_old_setting_and_logs_it(self):
        import importlib
        saved = {k: os.environ.get(k) for k in ("TWILIO_VOICE", "JARVIS_CALL_VOICE")}
        os.environ.pop("TWILIO_VOICE", None)
        os.environ["JARVIS_CALL_VOICE"] = "Polly.Brian"
        try:
            with self.assertLogs("jarvis", level="INFO") as logs:
                importlib.reload(callme)
            self.assertEqual(callme.TWILIO_VOICE, "Polly.Brian")
            self.assertTrue(any("JARVIS_CALL_VOICE=Polly.Brian" in line for line in logs.output), logs.output)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            importlib.reload(callme)


if __name__ == "__main__":
    unittest.main()
