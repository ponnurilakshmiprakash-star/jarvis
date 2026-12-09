"""YouTube autopilot reliability: quick retries, catching up after JARVIS was off, failures and the owner's own videos
not using up the day, no rendering without sources, re-uploading a made video whose upload failed, and the evening /
next-day notes. Everything runs on a temporary state file and studio folder; nothing is made, uploaded or sent."""
import asyncio
import datetime as dt
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import youtube_studio as ys

TODAY = dt.date.today()


def at(hour, minute=0, day=TODAY):
    return dt.datetime.combine(day, dt.time(hour, minute))


class AutopilotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jarvis-autopilot-test-"))
        (self.tmp / "studio").mkdir()
        self.keys = {"JARVIS_STUDIO_AUTOPILOT": "on", "JARVIS_STUDIO_AUTOPILOT_VISIBILITY": "private",
                     "JARVIS_STUDIO_REPORT": "off", "JARVIS_STUDIO_KEEP_DAYS": "0"}
        names = ("STATE_FILE", "AUTO_LOCK", "_key", "studio_dir", "_notify", "_auto_topic", "write_script",
                 "_auto_review", "_make", "_upload", "_set_thumbnail", "_watch_visibility", "_in_use", "_take_lock",
                 "_stay_awake", "AI_VIDEO_CONTENT_ENABLED")
        self.saved = {n: getattr(ys, n) for n in names}
        ys.STATE_FILE = self.tmp / "state.json"
        ys.AUTO_LOCK = self.tmp / "autopilot.lock"
        ys.AI_VIDEO_CONTENT_ENABLED = True
        ys._key = lambda name: self.keys.get(name, "")
        ys.studio_dir = lambda: self.tmp / "studio"
        self.told, self.made, self.uploads = [], [], []
        self.upload_privacies = []
        ys._notify = self.told.append
        ys._auto_topic = lambda: ("How fridges stay cold", "")
        ys._auto_review = lambda data: []
        ys._set_thumbnail = lambda vid, project: ""
        self.sources = [{"title": "Fridge basics", "url": "https://example.org/fridge"}]
        ys.write_script = self.fake_script
        ys._make = self.fake_make
        ys._upload = self.fake_upload
        ys._watch_visibility = lambda *args: None
        self.upload_error = None
        self.using = True
        ys._in_use = lambda: self.using
        ys._take_lock = lambda: True
        ys._stay_awake = lambda on: None

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(ys, n, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- fakes
    def fake_script(self, topic, fmt, angle=""):
        project = self.tmp / "studio" / f"video-{len(list((self.tmp / 'studio').iterdir())) + 1}"
        project.mkdir()
        data = {"title": topic.title(), "topic": topic, "format": fmt, "scenes": [{"narration": "x"}], "outro": "o",
                "description": "d", "sources": list(self.sources)}
        (project / "script.json").write_text(json.dumps(data), encoding="utf-8")
        return project, data

    def fake_make(self, topic, fmt, project, reference, angle):
        self.made.append(project.name)
        (project / "video.mp4").write_bytes(b"\0" * 250_000)
        (project / "meta.json").write_text(json.dumps({"title": "Fridges", "description": "d", "seconds": 40,
                                                       "tags": []}), encoding="utf-8")
        return "made"

    def fake_upload(self, project, meta, privacy="private"):
        self.uploads.append(project.name)
        self.upload_privacies.append(privacy)
        if self.upload_error:
            raise ys.StudioError(self.upload_error)
        return f"VID{len(self.uploads)}"

    def log(self, *entries):
        """entries: (datetime, ok[, extra dict])"""
        rows = []
        for e in entries:
            when, ok = e[0], e[1]
            row = {"day": when.date().isoformat(), "at": when.isoformat(timespec="seconds"), "ok": ok}
            if not ok:
                row["error"] = "something failed"
            row.update(e[2] if len(e) > 2 else {})
            rows.append(row)
        st = ys._state()
        st.setdefault("autopilot", {}).update(log=rows, cleanup_day=TODAY.isoformat())  # today's start-of-day jobs ran
        ys.write_json(ys.STATE_FILE, st)

    def test_default_niche_tracks_the_ai_and_technology_strategy(self):
        self.assertIn("AI tools", ys.niche())
        self.assertIn("everyday technology", ys.niche())
        self.assertIn("business ideas", ys.niche())

    def test_owner_can_enable_autopilot(self):
        message = ys.autopilot_switch(True)
        self.assertIn("The YouTube autopilot is on", message)
        self.assertTrue(ys.autopilot_enabled())
        self.assertTrue(ys._auto()["enabled"])

    def test_no_ai_content_policy_blocks_creation_upload_and_reenable(self):
        ys.AI_VIDEO_CONTENT_ENABLED = False
        self.assertFalse(ys.autopilot_enabled())
        with self.assertRaisesRegex(ys.StudioError, "no-AI-content preference"):
            self.saved["write_script"]("a topic")
        with self.assertRaisesRegex(ys.StudioError, "no-AI-content preference"):
            self.saved["_upload"](self.tmp, {})
        with self.assertRaisesRegex(ys.StudioError, "no-AI-content preference"):
            self.saved["_make"]("a topic", "short", None, "", "")
        for action in (lambda: ys._tts("words", self.tmp / "voice.mp3"),
                       lambda: asyncio.run(ys._tts_async("words", self.tmp / "voice.mp3")),
                       lambda: ys._ai_image("a scene", "short", self.tmp / "scene.jpg"),
                       lambda: ys._polish({}, []),
                       lambda: ys._polish_long_package({}, []),
                       lambda: ys._description({}, [], None, False)):
            with self.assertRaisesRegex(ys.StudioError, "no-AI-content preference"):
                action()
        with self.assertRaisesRegex(ys.StudioError, "no-AI-content preference"):
            ys.schedule_long("a project", TODAY.isoformat())
        self.assertIn("no-AI-content preference", ys.make("a topic"))
        self.assertIn("no-AI-content preference", ys.upload_private("a project"))
        self.assertIn("no-AI-content preference", ys.auto_run(at(9)))
        self.assertIn("disabled", ys.autopilot_switch(True).lower())
        self.assertFalse(ys.autopilot_enabled())

    def test_no_ai_content_policy_cancels_a_pending_long_release(self):
        ys.AI_VIDEO_CONTENT_ENABLED = False
        entry = {"slug": "old-long-video", "date": TODAY.isoformat(), "status": "scheduled"}
        ys._auto_save(long_schedule=[entry])
        self.assertEqual(ys._pending_long_schedules(at(9)), [])
        self.assertIn("was not released", ys._scheduled_long_run(entry, at(9)))
        self.assertEqual(ys._long_schedules()[0]["status"], "cancelled_no_ai_content")
        self.assertEqual(self.uploads, [])

    def test_autopilot_topic_and_review_use_the_channel_promise(self):
        prompts = []
        saved_complete, saved_research = ys._complete, ys.research

        def fake_complete(prompt, **kwargs):
            prompts.append(prompt)
            if prompt.startswith("You choose"):
                return json.dumps({"topic": "How AI routers manage connections",
                                   "angle": "Explain the everyday trade-off in plain language."})
            return json.dumps({"ok": True, "problems": []})

        try:
            ys._complete = fake_complete
            ys.research = lambda: "Original topics based on research."
            topic, _ = self.saved["_auto_topic"]()
            self.assertEqual(topic, "How AI routers manage connections")
            self.assertIn(ys.CHANNEL_PROMISE, prompts[0])

            data = {"title": "How AI Routers Manage Connections", "scenes": [{"narration": "A sourced claim."}],
                    "outro": "What do you think?", "description": "Understand your router.",
                    "sources": [{"title": "Router documentation", "url": "https://example.org/router"}]}
            self.assertEqual(self.saved["_auto_review"](data), [])
            self.assertIn(ys.CHANNEL_PROMISE, prompts[1])
            self.assertIn("Router documentation", prompts[1])
        finally:
            ys._complete, ys.research = saved_complete, saved_research

    def ready_long(self):
        project = self.tmp / "studio" / "long-video"
        project.mkdir()
        (project / "script.json").write_text(json.dumps({"format": "long"}), encoding="utf-8")
        (project / "meta.json").write_text(json.dumps({"format": "long", "title": "A long explainer",
                                                       "description": "A description", "youtube_id": ""}),
                                           encoding="utf-8")
        (project / "video.mp4").write_bytes(b"\0" * 250_000)
        return project

    # ---- when the next video is due
    def test_on_schedule_spacing(self):
        self.assertEqual(ys.auto_next(at(8)), at(9))
        self.log((at(9), True))
        self.assertEqual(ys.auto_next(at(9, 10)), at(14))

    def test_failed_try_is_retried_in_15_minutes(self):
        self.log((at(9), False))
        self.assertEqual(ys.auto_next(at(9, 5)), at(9, 15))

    def test_catches_up_when_jarvis_was_off(self):
        self.log((at(18), True))  # the 09:00 video, made at 18:00: 14:00's time has passed
        self.assertEqual(ys.auto_next(at(18, 5)), at(18, 20))
        self.log((at(18), True), (at(18, 20), True))  # the 19:00 one is still ahead: the usual hour apart
        self.assertEqual(ys.auto_next(at(18, 25)), at(19, 20))

    def test_failures_and_own_videos_dont_use_up_the_day(self):
        st = ys._state()
        st["made"] = [TODAY.isoformat()] * 5  # the owner's own videos and failed ones
        ys.write_json(ys.STATE_FILE, st)
        self.log((at(9), False), (at(9, 15), True), (at(14), False), (at(14, 15), True), (at(19), False))
        self.assertEqual(ys.auto_next(at(19, 5)), at(19, 15))

    def test_stops_after_the_extra_tries(self):
        self.log(*[(at(9) + dt.timedelta(minutes=15 * i), False) for i in range(3 + ys.AUTO_EXTRA_TRIES)])
        self.assertIsNone(ys.auto_next(at(12)))

    def test_done_for_the_day(self):
        self.log((at(9), True), (at(14), True), (at(19), True))
        self.assertIsNone(ys.auto_next(at(19, 30)))

    # ---- a run
    def test_no_sources_means_nothing_is_made(self):
        self.sources = []
        msg = ys.auto_run(at(9))
        self.assertIn("has no sources", msg)
        self.assertEqual(self.made, [])
        self.assertFalse(ys._auto_entries(TODAY.isoformat())[-1]["ok"])

    def test_upload_failure_then_the_same_video_is_uploaded(self):
        self.upload_error = "Couldn't reach YouTube (URLError)"
        self.assertIn("no video this time", ys.auto_run(at(9)))
        self.assertEqual(len(self.made), 1)
        ys._auto_topic = lambda: self.fail("a new topic was chosen instead of uploading the made video")
        self.upload_error = None
        msg = ys.auto_run(at(9, 15))
        self.assertIn("is on YouTube", msg)
        self.assertEqual(len(self.made), 1)  # not made again
        self.assertEqual(self.uploads, [self.made[0], self.made[0]])
        meta = ys.read_json(self.tmp / "studio" / self.made[0] / "meta.json", {})
        self.assertEqual(meta.get("youtube_id"), "VID2")
        self.assertEqual(sum(1 for e in ys._auto_entries(TODAY.isoformat()) if e.get("ok")), 1)

    def test_made_video_given_up_after_upload_tries(self):
        self.upload_error = "YouTube said 500"
        for i in range(ys.UPLOAD_TRIES):
            ys.auto_run(at(9, 15 * i))
        self.assertEqual(len(self.made), 1)
        self.upload_error = None
        ys.auto_run(at(10))
        self.assertEqual(len(self.made), 2)  # a fresh video this time

    def test_good_run(self):
        msg = ys.auto_run(at(9))
        self.assertIn("is on YouTube", msg)
        self.assertEqual(len(self.made), 1)
        self.assertEqual(ys.auto_next(at(9, 30)), at(14))

    # ---- telling the owner
    def test_evening_warning_once(self):
        self.log((at(9), True), (at(14), False))
        self.assertIn("behind", ys.daily_jobs(at(20, 5)))
        self.assertIn("only 1 of 3 Shorts are up today", self.told[-1])
        self.assertIn("something failed", self.told[-1])
        self.assertNotIn("behind", ys.daily_jobs(at(20, 10)))
        self.assertEqual(len(self.told), 1)

    def test_no_warning_when_on_track(self):
        self.log((at(9), True), (at(14), True), (at(19), True))
        ys.daily_jobs(at(20, 5))
        self.assertEqual(self.told, [])

    def test_next_day_note_when_nobody_was_told(self):
        yday = TODAY - dt.timedelta(days=1)
        self.log((at(9, day=yday), True))
        st = ys._state()
        st["autopilot"]["cleanup_day"] = yday.isoformat()
        ys.write_json(ys.STATE_FILE, st)
        self.assertIn("missed", ys.daily_jobs(at(8)))
        self.assertIn("yesterday only 1 of 3", self.told[-1])
        self.assertIn("wasn't running", self.told[-1])

    def test_no_next_day_note_after_the_evening_warning(self):
        yday = TODAY - dt.timedelta(days=1)
        self.log((at(9, day=yday), True))
        st = ys._state()
        st["autopilot"].update(cleanup_day=yday.isoformat(), behind_day=yday.isoformat())
        ys.write_json(ys.STATE_FILE, st)
        self.assertNotIn("missed", ys.daily_jobs(at(8)))
        self.assertEqual(self.told, [])

    # ---- the "open" schedule: start when the owner first uses the laptop, 30 minutes apart
    def open_mode(self):
        self.keys.update(JARVIS_STUDIO_AUTOPILOT_TIMES="open", JARVIS_STUDIO_AUTOPILOT_GAP="30")

    def test_open_waits_for_first_use_then_30_minutes_apart(self):
        self.open_mode()
        self.assertEqual(ys.auto_next(at(8)), at(12))  # nobody yet: noon at the latest
        ys._note_open(at(8, 40))
        self.assertEqual(ys.auto_next(at(8, 41)), at(8, 40))
        self.log((at(8, 40), True))
        self.assertEqual(ys.auto_next(at(8, 50)), at(9, 10))
        self.log((at(8, 40), True), (at(9, 10), True))
        self.assertEqual(ys.auto_next(at(9, 20)), at(9, 40))
        self.log((at(8, 40), True), (at(9, 10), True), (at(9, 40), True))
        self.assertIsNone(ys.auto_next(at(9, 50)))

    def test_open_ignores_late_nights_and_a_locked_or_idle_laptop(self):
        self.open_mode()
        ys._note_open(at(1))
        self.using = False
        ys._note_open(at(7))
        self.assertEqual(ys.auto_next(at(7, 5)), at(12))
        self.using = True
        ys._note_open(at(7, 30))
        ys._note_open(at(10))  # only the first use counts
        self.assertEqual(ys.auto_next(at(10, 5)), at(7, 30))

    def test_open_with_a_video_already_up_today(self):
        self.open_mode()
        self.log((at(9, 21), True))
        ys._note_open(at(11))
        self.assertEqual(ys.auto_next(at(11, 1)), at(11))

    def test_open_failure_retried_in_15_minutes(self):
        self.open_mode()
        ys._note_open(at(8))
        self.log((at(8), False))
        self.assertEqual(ys.auto_next(at(8, 5)), at(8, 15))

    def test_open_status(self):
        self.open_mode()
        s = ys.autopilot_status()
        self.assertIn("first use the laptop", s)
        self.assertIn("30 minutes apart", s)

    def test_scheduled_long_releases_before_shorts_after_first_use(self):
        self.open_mode()
        project = self.ready_long()
        message = ys.schedule_long(project.name, TODAY.isoformat())
        self.assertIn("Shorts will wait until the long video is released", message)
        self.assertIsNone(ys.auto_next(at(8, 41)))

        ys._auto_save(opened_day=TODAY.isoformat(), opened_at=at(8, 40).isoformat(timespec="seconds"))
        self.assertIn("is on YouTube (public)", ys.AUTOPILOT.tick(at(8, 41)))
        self.assertEqual(self.upload_privacies, ["public"])
        self.assertEqual(ys.auto_next(at(8, 41)), at(8, 40))
        self.assertEqual(ys.read_json(project / "meta.json", {})["youtube_id"], "VID1")

    def test_failed_scheduled_long_holds_shorts_and_retries(self):
        self.open_mode()
        project = self.ready_long()
        ys.schedule_long(project.name, TODAY.isoformat())
        ys._note_open(at(8, 0))
        self.upload_error = "YouTube said 500"
        entry, _ = ys._next_scheduled_long(at(8, 0))

        self.assertIn("Shorts are held", ys._scheduled_long_run(entry, at(8, 0)))
        self.assertIsNone(ys.auto_next(at(8, 5)))
        _, retry = ys._next_scheduled_long(at(8, 5))
        self.assertEqual(retry, at(8, 15))

    def test_schedule_long_rejects_non_long_or_unfinished_projects(self):
        project, _ = self.fake_script("A short", "short")
        (project / "video.mp4").write_bytes(b"\0" * 250_000)
        (project / "meta.json").write_text(json.dumps({"format": "short", "title": "A short"}),
                                           encoding="utf-8")
        with self.assertRaises(ys.StudioError):
            ys.schedule_long(project.name, TODAY.isoformat())
        with self.assertRaises(ys.StudioError):
            ys.schedule_long(project.name, "not-a-date")

    def test_gap_setting_in_the_fixed_times_schedule(self):
        self.keys["JARVIS_STUDIO_AUTOPILOT_GAP"] = "30"
        self.log((at(18), True))
        self.assertEqual(ys.auto_next(at(18, 5)), at(18, 20))
        self.log((at(13, 50), True))
        self.assertEqual(ys.auto_next(at(13, 55)), at(14, 20))

    def test_stay_awake_is_harmless(self):
        ys._stay_awake(True)
        ys._stay_awake(False)


if __name__ == "__main__":
    unittest.main()
