"""The YouTube agent skill pack in JARVIS: the youtube_coach modes and tools (yt_agent.py), and the studio's hook and
title/thumbnail check with its one rewrite (youtube_studio._polish). Temporary files only; the AI is stubbed, so
nothing is sent anywhere, and nothing is made or uploaded."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import yt_agent  # noqa: E402
import youtube_studio as ys  # noqa: E402

SRT = """1
00:00:00,000 --> 00:00:03,000
Your router is not the reason your Wi-Fi is slow.

2
00:00:03,100 --> 00:00:04,000
um

3
00:00:06,500 --> 00:00:09,000
The real reason is the channel your neighbours share.

4
00:00:09,200 --> 00:00:12,000
The real reason is the channel everyone around you shares.
"""


def long_srt() -> str:
    """Three clear sections, a long pause between each, about 75 seconds."""
    topics = [("router antenna signal walls distance", 0), ("channel neighbours interference crowded spectrum", 26),
              ("upgrade mesh settings restart firmware", 52)]
    cues, n = [], 1
    for words, start in topics:
        for k in range(7):
            a = start + k * 3
            cues.append(f"{n}\n00:00:{a:02d},000 --> 00:00:{a + 2:02d},500\n{words} part {k} {words.split()[k % 5]}\n")
            n += 1
    return "\n".join(cues)


class CoachTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="jarvis-ytagent-test-"))
        self.saved_voice = yt_agent.VOICE_FILE
        yt_agent.VOICE_FILE = self.tmp / "youtube_voice.md"

    def tearDown(self):
        yt_agent.VOICE_FILE = self.saved_voice
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_lists_the_eleven_modes(self):
        text = yt_agent.coach("list")
        for name in yt_agent.SKILLS:
            self.assertIn(f"- {name}: ", text)
        self.assertEqual(len(yt_agent.SKILLS), 11)
        self.assertNotIn("(missing)", text)

    def test_guide_is_adapted_for_jarvis(self):
        text = yt_agent.coach("guide", skill="script")  # 'script', 'yt-script' and '/yt-script' all work
        self.assertIn("youtube_coach", text)
        self.assertIn("# Mode: yt-script", text)
        self.assertIn("The 21 hook formulas", text)
        self.assertIn("The Statistic", text)
        self.assertNotIn("~/.claude/youtube/voice.md", text)
        self.assertIn("no voice profile yet", text)
        edit = yt_agent.guide("yt-edit")
        self.assertIn("# Mode: yt-edit", edit)
        self.assertNotIn("~/.claude/youtube/voice.md", edit)
        self.assertIn("no voice profile yet", edit)
        self.assertEqual(yt_agent._skill("/yt-package"), "yt-package")
        self.assertIn("Which mode?", yt_agent.coach("guide", skill="dance"))
        self.assertNotIn("The 21 hook formulas", yt_agent.guide("yt-seo"))

    def test_voice_profile_saved_and_read_by_every_mode(self):
        self.assertIn("template", yt_agent.coach("voice"))
        self.assertIn("Saved", yt_agent.coach("voice", text="## Who I am talking to\nStudents new to tech."))
        self.assertIn("Students new to tech.", yt_agent.guide("yt-comment"))
        self.assertIn("Students new to tech.", yt_agent.voice_profile())

    def test_hooks_ranked_with_their_weakest_property(self):
        text = yt_agent.coach("hook", text="In this video we will talk about AI.\n"
                                           "Your first 30 seconds are why nobody finishes your videos.")
        self.assertIn("Winner: Your first 30 seconds", text)
        self.assertIn("weakest", text)
        self.assertIn("WEAK", text)
        self.assertIn("Give the hook", yt_agent.coach("hook"))
        r = yt_agent.score_hook("You lose 40% of viewers in 30 seconds. Here is why nobody stays.")
        self.assertGreater(r["verdict"], yt_agent.score_hook("Hello and welcome to my channel")["verdict"])
        self.assertIn(r["band"], ("STRONG", "WORKABLE", "WEAK"))

    def test_title_and_thumbnail_linted_as_a_pair(self):
        text = yt_agent.coach("title", text="Why AI Data Centers Are Moving to Space", thumb="AI in Space")
        self.assertIn("duplicate", text)
        r = yt_agent.lint_title("Why AI Data Centers Are Moving to Space", "ORBIT POWER")
        self.assertNotIn("duplicate", [k for k, _ in r["issues"]])

    def test_edit_decision_list_from_a_transcript(self):
        (self.tmp / "take one.srt").write_text(SRT, encoding="utf-8")
        text = yt_agent.coach("edit", path=str(self.tmp / "take one.srt"))
        self.assertIn("take one.srt", text)
        self.assertIn("FILLER", text)
        self.assertIn("DEAD", text)
        self.assertIn("REPEAT", text)

    def test_chapters_follow_youtubes_rules(self):
        (self.tmp / "long.srt").write_text(long_srt(), encoding="utf-8")
        text = yt_agent.coach("chapters", path=str(self.tmp / "long.srt"), count=3)
        self.assertIn("0:00", text)
        self.assertIn("3 chapters", text)
        self.assertNotIn("INVALID", text)

    def test_retention_and_viral(self):
        rows = ["Video position (%),Audience retention (%)"] + [f"{x},{100 - x * 0.4 - (15 if x >= 5 else 0)}"
                                                               for x in range(0, 101, 5)]
        (self.tmp / "retention.csv").write_text("\n".join(rows), encoding="utf-8")
        text = yt_agent.coach("retention", path=str(self.tmp / "retention.csv"), duration=60)
        self.assertIn("HOOK LEAK", text)
        self.assertIn("CLIFFS", text)
        vids = [{"channel": "A", "title": f"Video {i}", "views": v, "url": ""} for i, v in
                enumerate([1000, 1200, 900, 1100, 9000])]
        vids += [{"channel": "B", "title": "Only one", "views": 50, "url": ""}]
        (self.tmp / "niche.json").write_text(json.dumps(vids), encoding="utf-8")
        text = yt_agent.coach("viral", path=str(self.tmp / "niche.json"), min_multiple=2)
        self.assertIn("Video 4", text)
        self.assertIn("skipped 1 channel", text)

    def test_missing_or_wrong_files(self):
        self.assertIn("Which file?", yt_agent.coach("edit"))
        self.assertIn("couldn't find", yt_agent.coach("edit", path=str(self.tmp / "nope.srt")))
        (self.tmp / "notes.txt").write_text("hi", encoding="utf-8")
        self.assertIn("couldn't find", yt_agent.coach("retention", path=str(self.tmp / "notes.txt")))

    def test_registered_as_a_tool(self):
        import brain
        import tools_extra
        self.assertIn("youtube_coach", tools_extra.FUNCTIONS)
        spec = next(t for t in tools_extra.TOOLS if t["name"] == "youtube_coach")
        self.assertIn("guide", spec["input_schema"]["properties"]["action"]["enum"])
        self.assertTrue(brain.ACTION_CUES["youtube_coach"].search("score my hook"))
        self.assertTrue(brain.ACTION_CUES["youtube_coach"].search("run /yt-audit on my channel"))
        self.assertIn("Winner", tools_extra.youtube_coach("hook", text="Why nobody watches\nYou lose 3 in 4 viewers"))


def script(hook="A qubit isn't a spinning coin.", title="How Quantum Superposition Actually Works",
           thumb="Quantum Superposition"):
    return {"title": title, "thumbnail_text": thumb,
            "scenes": [{"narration": hook, "search": "coin", "image_prompt": "a coin"},
                       {"narration": "So what is it really doing while nobody is looking at it?", "search": "lab",
                        "image_prompt": "a lab"}],
            "outro": "Did you think it was a coin?", "description": "How superposition works.", "tags": [],
            "sources": []}


NOTES = [{"title": "Superposition basics", "url": "https://example.org/q", "text": "A qubit holds two states."}]
PROFILE = """## Who I am talking to
Curious phone users.

## Words I never use
massive, insane, mind-blowing, "the secret", magic or
magically, "dive in", "in this video", "you won't believe". Never "actually", "literally" or "just" as filler.
"Most people miss" at most once a video.

## My format
Shorts."""


class PolishTest(unittest.TestCase):
    def setUp(self):
        self.saved = {n: getattr(ys, n) for n in ("_complete", "_key", "_voice_profile",
                                                    "AI_VIDEO_CONTENT_ENABLED")}
        ys.AI_VIDEO_CONTENT_ENABLED = True
        self.keys = {}
        ys._key = lambda name: self.keys.get(name, "")
        ys._voice_profile = lambda: PROFILE  # not the owner's own file
        self.asked = []
        self.reply = ""

        def fake_complete(prompt, system="", **kw):
            self.asked.append(prompt)
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply
        ys._complete = fake_complete

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(ys, n, v)

    def test_weak_hook_and_duplicate_thumbnail_rewritten(self):
        self.reply = json.dumps({"hook": "You probably picture a spinning coin, but that is why qubits confuse you.",
                                 "title": "How Quantum Superposition Actually Works",
                                 "thumbnail_text": "NOT A COIN"})
        data = script()
        pkg = ys._polish(data, NOTES)
        self.assertEqual(len(self.asked), 1)
        self.assertIn("weakest", self.asked[0])
        self.assertIn("hook", pkg["changed"])
        self.assertIn("thumbnail text", pkg["changed"])
        self.assertTrue(data["scenes"][0]["narration"].startswith("You probably picture"))
        self.assertEqual(data["thumbnail_text"], "NOT A COIN")
        self.assertGreater(pkg["hook"], pkg["before"]["hook"])
        self.assertGreater(pkg["title"], pkg["before"]["title"])

    def test_invented_numbers_are_refused(self):
        self.reply = json.dumps({"hook": "You lose 87% of the picture when you think of qubits as coins.",
                                 "title": "Quantum Superposition in 3 Steps", "thumbnail_text": "93% WRONG"})
        data = script()
        pkg = ys._polish(data, NOTES)
        self.assertEqual(pkg["changed"], [])
        self.assertEqual(data, script())

    def test_a_failed_rewrite_keeps_the_script(self):
        self.reply = RuntimeError("no model answered")
        data = script()
        pkg = ys._polish(data, NOTES)
        self.assertEqual(data, script())
        self.assertEqual(pkg["changed"], [])
        self.assertIn("band", pkg)
        self.reply = "not json at all"
        self.assertEqual(ys._polish(script(), NOTES)["changed"], [])

    def test_a_strong_opening_isnt_touched(self):
        data = script(hook="You lose 40% of viewers in 30 seconds because of one mistake. Why do you never notice?",
                      title="Why 40% of Viewers Leave in 30 Seconds?", thumb="THE FIRST LINE")
        pkg = ys._polish(data, NOTES)
        self.assertEqual(self.asked, [])
        self.assertEqual(pkg["changed"], [])

    def test_copied_wording_reverts_the_rewrite(self):
        copied = "You picture a spinning coin but every qubit you meet holds both answers at once"
        self.reply = json.dumps({"hook": copied, "title": "How Quantum Superposition Actually Works",
                                 "thumbnail_text": "Quantum Superposition"})
        data = script()
        pkg = ys._polish(data, NOTES + [{"title": "a blog", "url": "https://example.org/b", "text": copied}])
        self.assertEqual(pkg["changed"], [])
        self.assertEqual(data, script())

    def test_the_writers_options_are_picked_without_another_ai_call(self):
        options = {"hooks": ["You waste years picturing a spinning coin. Why does nobody tell you it is wrong?",
                             "You lose 90% of the picture when you think of coins."],  # 90 isn't in the script
                   "titles": ["Quantum Superposition Without the Coin Myth"], "thumbs": ["NOT A COIN"]}
        data = script()
        pkg = ys._polish(data, NOTES, options)
        self.assertEqual(self.asked, [])  # good enough already: no rewrite
        self.assertTrue(data["scenes"][0]["narration"].startswith("You waste years"))
        self.assertEqual(data["thumbnail_text"], "NOT A COIN")
        self.assertEqual(pkg["options"], 4)
        self.assertFalse(pkg["rewrite"])
        self.assertIn("hook", pkg["changed"])

    def test_banned_words_come_from_the_voice_profile(self):
        hard, filler = ys._banned()
        for w in ("massive", "mind-blowing", "the secret", "magic", "magically", "dive in", "you won't believe"):
            self.assertIn(w, hard)
        self.assertEqual(filler, ["actually", "literally", "just"])
        self.assertNotIn("most people miss", " ".join(hard))  # a limit, not a ban
        self.assertEqual(ys._hits("This mind blowing chip is MASSIVE.", hard), ["massive", "mind-blowing"])
        self.assertEqual(ys._hits("Unlock your phone with a secret key and magical glue.", hard), [])

    def test_banned_words_are_rewritten(self):
        data = script(title="How Quantum Superposition Actually Works")
        data["scenes"][1]["narration"] = "So what is this massive machine doing while nobody is looking at it?"
        clean = script(title="How Quantum Superposition Works")
        clean["scenes"][1]["narration"] = "So what is this machine doing while nobody is looking at it?"
        self.reply = json.dumps(clean)
        style = ys._style_check(data, NOTES, "quantum")
        self.assertEqual(style, {"found": ["actually", "massive"], "left": [], "rewritten": True})
        self.assertIn('"massive"', self.asked[0])
        self.assertEqual(data["title"], "How Quantum Superposition Works")
        self.assertNotIn("massive", data["scenes"][1]["narration"])
        self.asked.clear()
        self.assertEqual(ys._style_check(script(title="How Quantum Superposition Works"), NOTES, "quantum"), {})
        self.assertEqual(self.asked, [])

    def test_a_failed_or_worse_style_rewrite_keeps_the_script(self):
        data = script(hook="You won't believe what a qubit really does.")
        self.reply = RuntimeError("no model answered")
        self.assertFalse(ys._style_check(data, NOTES, "quantum")["rewritten"])
        self.assertEqual(data, script(hook="You won't believe what a qubit really does."))
        worse = script(hook="You won't believe this massive qubit.")
        self.reply = json.dumps(worse)
        self.assertFalse(ys._style_check(data, NOTES, "quantum")["rewritten"])
        self.assertEqual(data["scenes"][0]["narration"], "You won't believe what a qubit really does.")
        short = script()
        short["scenes"] = short["scenes"][:1] + [{"narration": "Only one more.", "search": "x", "image_prompt": "x"}] * 2
        self.reply = json.dumps(short)  # a different number of scenes: not kept
        self.assertFalse(ys._style_check(data, NOTES, "quantum")["rewritten"])

    def test_the_pack_never_picks_a_banned_word(self):
        options = {"hooks": ["You waste years picturing a massive spinning coin. Why does nobody tell you?"],
                   "titles": ["The Secret of Quantum Superposition", "Quantum Superposition Is Literally a Blend"],
                   "thumbs": ["NOT A COIN"]}
        data = script(hook="You waste years picturing a spinning coin. Why does nobody tell you it is wrong?")
        ys._polish(data, NOTES, options)
        self.assertNotIn("massive", data["scenes"][0]["narration"])
        self.assertNotIn("Secret", data["title"])
        self.assertNotIn("Literally", data["title"])

    def test_topic_research_prompt_uses_the_channel_promise(self):
        import tools

        tmp = Path(tempfile.mkdtemp(prefix="jarvis-ytagent-research-"))
        tmp.mkdir(exist_ok=True)
        saved = {"trending": ys.trending, "studio_dir": ys.studio_dir, "web_search": tools.web_search,
                 "read_webpage": tools.read_webpage}
        try:
            ys.trending = lambda *args: []
            ys.studio_dir = lambda: tmp
            tools.web_search = lambda *args: ""
            tools.read_webpage = lambda *args: ""
            self.reply = "1. A practical AI workflow"
            ys.research("AI tools", "short")
            self.assertIn(ys.CHANNEL_PROMISE, self.asked[0])
        finally:
            for name, value in saved.items():
                if name in ("web_search", "read_webpage"):
                    setattr(tools, name, value)
                else:
                    setattr(ys, name, value)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_script_is_not_saved_without_web_sources(self):
        tmp = Path(tempfile.mkdtemp(prefix="jarvis-ytagent-no-sources-"))
        saved = {n: getattr(ys, n) for n in ("_gather", "studio_dir", "STATE_FILE")}
        try:
            ys._gather = lambda topic, reference="": (
                [{"title": "Owner notes", "url": "", "text": "Personal research notes.", "kind": "owner"}], "")
            ys.studio_dir = lambda: tmp
            ys.STATE_FILE = tmp / "state.json"
            self.keys["JARVIS_STUDIO_HOOK_CHECK"] = "off"
            self.reply = json.dumps(script())
            with self.assertRaisesRegex(ys.StudioError, "No readable web sources"):
                ys.write_script("quantum superposition", "short")
            self.assertFalse(any(tmp.glob("*/script.json")))
        finally:
            for name, value in saved.items():
                setattr(ys, name, value)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_write_script_asks_for_options_off_the_formulas(self):
        tmp = Path(tempfile.mkdtemp(prefix="jarvis-ytagent-prompt-"))
        saved = {n: getattr(ys, n) for n in ("_gather", "studio_dir", "STATE_FILE")}
        prompts, systems = [], []
        try:
            ys._gather = lambda topic, reference="": ([dict(NOTES[0], kind="web")], "")
            ys.studio_dir = lambda: tmp
            ys.STATE_FILE = tmp / "state.json"
            reply = dict(script(hook="You lose 40% of viewers in 30 seconds because of one mistake. Why?",
                                title="Why 40% of Viewers Leave in 30 Seconds?", thumb="THE FIRST LINE"),
                         sources=[{"title": "x", "url": "https://example.org/q"}],
                         hook_options=["Short."], title_options=[], thumbnail_options=[])

            def fake(prompt, system="", **kw):
                prompts.append(prompt)
                systems.append(system)
                return json.dumps(reply)
            ys._complete = fake
            project, data = ys.write_script("quantum superposition", "short")
            self.assertIn("hook_options", prompts[0])
            self.assertIn("The Statistic", prompts[0])
            self.assertIn(ys.CHANNEL_PROMISE, systems[0])
            self.assertIn("primary documentation", systems[0])
            self.assertNotIn("options", json.loads((project / "script.json").read_text(encoding="utf-8")))
            prompts.clear()
            reply["scenes"] = reply["scenes"] * 3
            long_project, long_data = ys.write_script("quantum superposition", "long")
            self.assertNotIn("hook_options", prompts[0])
            self.assertNotIn("The Statistic", prompts[0])
            self.assertIn("title_options", prompts[0])
            self.assertIn("deeper treatment, not a stretched Short", prompts[0])
            self.assertIn("title_check", long_data)
            self.assertIn("Long-form title and thumbnail check",
                          (long_project / "script.md").read_text(encoding="utf-8"))
        finally:
            for n, v in saved.items():
                setattr(ys, n, v)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_write_script_saves_the_check(self):
        tmp = Path(tempfile.mkdtemp(prefix="jarvis-ytagent-studio-"))
        saved = {n: getattr(ys, n) for n in ("_gather", "studio_dir", "STATE_FILE")}
        try:
            ys._gather = lambda topic, reference="": (
                [dict(NOTES[0], kind="web")], "https://example.org/q Superposition basics")
            ys.studio_dir = lambda: tmp
            ys.STATE_FILE = tmp / "state.json"
            first = dict(script(title="How Quantum Superposition Works"),
                         sources=[{"title": "Superposition basics", "url": "https://example.org/q"}])
            replies = [json.dumps(first), json.dumps({"hook": "You probably picture a spinning coin, but that is "
                                                              "why qubits confuse you.",
                                                      "title": "How Quantum Superposition Actually Works",
                                                      "thumbnail_text": "NOT A COIN"})]
            ys._complete = lambda prompt, system="", **kw: replies.pop(0)
            project, data = ys.write_script("quantum superposition", "short")
            self.assertEqual(replies, [])
            saved_json = json.loads((project / "script.json").read_text(encoding="utf-8"))
            self.assertIn("hook", saved_json["package"]["changed"])
            self.assertTrue(saved_json["scenes"][0]["narration"].startswith("You probably picture"))
            self.assertIn("Hook and packaging check", (project / "script.md").read_text(encoding="utf-8"))
            self.keys["JARVIS_STUDIO_HOOK_CHECK"] = "off"
            ys._complete = lambda prompt, system="", **kw: json.dumps(first)
            self.assertNotIn("package", ys.write_script("quantum superposition", "short")[1])
        finally:
            for n, v in saved.items():
                setattr(ys, n, v)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_video_descriptions_require_and_link_research_sources(self):
        data = {"description": "Learn how this works.", "sources": [{"title": "Primary source",
                "url": "https://example.org/source"}], "tags": [], "format": "short"}
        description = ys._description(data, [], None, False)
        self.assertIn("Sources:\n- Primary source: https://example.org/source", description)
        with self.assertRaises(ys.StudioError):
            ys._description({**data, "sources": []}, [], None, False)

    def test_long_form_title_linter_selects_a_better_title_thumbnail_pair(self):
        data = script(title="A Very Long Question About Why Quantum Superposition Works In The First Place",
                      thumb="Quantum Superposition")
        check = ys._polish_long_package(
            data, NOTES, {"titles": ["How Qubits Hold Two States"], "thumbs": ["NOT A COIN"]})
        self.assertEqual(data["title"], "How Qubits Hold Two States")
        self.assertGreater(check["score"], check["before"])
        self.assertEqual(check["changed"], ["title"])


if __name__ == "__main__":
    unittest.main()
