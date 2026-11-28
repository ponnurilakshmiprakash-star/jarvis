"""The phone app's server: the key, a request and its answer, yes/no questions, and the "stop" countdown.
Runs a real server on a spare local port; JARVIS's brain is replaced by the test itself."""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("JARVIS_LOG_FILE", str(Path(tempfile.gettempdir()) / "jarvis_test.log"))

import phone_app  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PhoneAppTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (mock.patch.object(phone_app, "PORT", free_port()),
                  mock.patch.object(phone_app, "KEY_FILE", Path(tmp.name) / "key.txt"),
                  mock.patch.object(phone_app, "WAIT", 2.0)):
            p.start()
            self.addCleanup(p.stop)
        self.asked = []
        self.app = phone_app.PhoneApp(submit=lambda text, origin: self.asked.append((text, origin)))
        self.assertTrue(self.app.start())
        self.addCleanup(self.app.stop)

    def call(self, path, body=None, key=True):
        req = urllib.request.Request(f"http://127.0.0.1:{phone_app.PORT}{path}",
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json",
                                              **({"X-Jarvis-Key": self.app.key} if key else {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read(), r.headers.get("Content-Type")
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers.get("Content-Type")

    def test_the_page_and_its_install_files_are_served(self):
        status, body, ctype = self.call("/", key=False)
        self.assertEqual((status, ctype), (200, "text/html; charset=utf-8"))
        self.assertIn(b"J.A.R.V.I.S.", body)
        status, body, _ = self.call("/manifest.webmanifest", key=False)
        self.assertEqual(json.loads(body)["short_name"], "JARVIS")
        status, body, ctype = self.call("/icon-192.png", key=False)
        self.assertEqual((status, ctype, body[:4]), (200, "image/png", b"\x89PNG"))

    def test_without_the_key_nothing_is_asked(self):
        self.assertEqual(self.call("/hello", key=False)[0], 403)
        self.assertEqual(self.call("/ask", {"text": "hi"}, key=False)[0], 403)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.call("/hello")[0], 200)

    def test_a_request_and_its_answer(self):
        def answer():
            while not self.asked:
                time.sleep(0.02)
            self.app.deliver(self.asked[0][1].split(":", 1)[1], "It's 31 degrees in Chennai, sir.")
        threading.Thread(target=answer, daemon=True).start()
        status, body, _ = self.call("/ask", {"text": "weather in Chennai"})
        data = json.loads(body)
        self.assertEqual((status, data["state"], data["reply"]), (200, "done", "It's 31 degrees in Chennai, sir."))
        self.assertEqual(self.asked[0][0], "weather in Chennai")
        self.assertTrue(self.asked[0][1].startswith("phone_app:"))

    def test_slow_answers_are_polled(self):
        status, body, _ = self.call("/ask", {"text": "a long job"})
        first = json.loads(body)
        self.assertEqual(first["state"], "working")
        self.app.deliver(first["id"], "Done.")
        data = json.loads(self.call(f"/poll?id={first['id']}&seen=working")[1])
        self.assertEqual((data["state"], data["reply"]), ("done", "Done."))

    def test_yes_no_questions_come_to_the_phone(self):
        first = json.loads(self.call("/ask", {"text": "send hi to the test chat"})[1])
        result = []
        t = threading.Thread(target=lambda: result.append(self.app.ask(first["id"], "Tap Send on your phone?")))
        t.start()
        data = json.loads(self.call(f"/poll?id={first['id']}&seen=working")[1])
        self.assertEqual(data["state"], "question")
        q = data["question"]
        self.assertEqual((q["text"], q["kind"]), ("Tap Send on your phone?", "yesno"))
        self.assertEqual(self.call("/answer", {"id": first["id"], "qid": "wrong", "yes": True})[0], 409)
        self.assertEqual(self.call("/answer", {"id": first["id"], "qid": q["qid"], "yes": False})[0], 200)
        t.join(5)
        self.assertEqual(result, [False])

    def test_nobody_answering_in_time_is_none(self):
        first = json.loads(self.call("/ask", {"text": "x"})[1])
        self.assertIsNone(self.app.ask(first["id"], "Sending in 1 second", "last_chance", 0.3))

    def test_the_key_is_kept(self):
        again = phone_app.PhoneApp(submit=lambda *a: None)
        self.assertEqual(again.key, self.app.key)
        self.assertIn(self.app.key, self.app.link)


if __name__ == "__main__":
    unittest.main()
