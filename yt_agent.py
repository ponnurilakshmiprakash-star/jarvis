"""The YouTube agent skill pack inside JARVIS (github.com/Jakeschincariol/youtube-agent-skill, MIT, commit a2feb21).

The pack is eleven modes ("skills": yt-script, yt-package, yt-edit, ...), each an instruction sheet, and six small
Python tools with no dependencies. It is kept unchanged in youtube-agent-skill/, so a newer version can be copied over
it. JARVIS uses it two ways:
- the youtube_coach tool: the brain loads a mode's instructions (guide) and runs the tools: the hook scorer, the
  title + thumbnail linter, the edit decision list, chapters, the retention reader and the outlier ranking;
- the studio: every English Short's opening line and title/thumbnail are scored before the video is made, and a weak
  one gets one rewrite (youtube_studio._polish).
Nothing here publishes. The tools only read files the owner points at; the only file written is the voice profile.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import warnings
from pathlib import Path

from settings import DATA, HERE, log

PACK = HERE / "youtube-agent-skill"
SKILLS_DIR = PACK / "skills"
VOICE_FILE = DATA / "youtube_voice.md"
TIMEOUT = 60
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SKILLS = ("yt-script", "yt-package", "yt-edit", "yt-comment", "yt-plan", "yt-viral", "yt-retention", "yt-shorts",
          "yt-seo", "yt-chapters", "yt-audit")
TRANSCRIPTS = (".srt", ".vtt", ".json")
FILE_TOOLS = {  # action -> (the pack's script, the files it reads)
    "edit": ("yt-edit/deadair.py", TRANSCRIPTS),
    "chapters": ("yt-chapters/chapters.py", TRANSCRIPTS),
    "retention": ("yt-retention/retention.py", (".csv",)),
    "viral": ("yt-viral/swipe.py", (".json",)),
}
HEADER = """How to run this mode in JARVIS (it was written for Claude Code): instead of running the scripts, call
youtube_coach: hookscore.py -> action 'hook' (text = the hooks, one per line); title.py -> action 'title' (text = the
titles, one per line; thumb = the thumbnail words); deadair.py -> 'edit' (path = the transcript: .srt, .vtt or Whisper
.json); chapters.py -> 'chapters' (path; count = how many chapters); retention.py -> 'retention' (path = the CSV from
YouTube Studio; transcript = its transcript, optional; duration = the video's length in seconds); swipe.py -> 'viral'
(path = the collected JSON; min_multiple); hooks.json -> 'formulas'. A '/yt-...' mention means youtube_coach action
'guide' with that skill. The owner is listening: say the key result first and keep it short; long blocks (a full
script, a description, a chapter list) go in the reply text, not read out word for word. Nothing here publishes: the
owner uploads, or asks the studio (youtube_studio) to."""


def _skill(name: str) -> str:
    """'script', 'yt-script' or '/yt-script' -> 'yt-script' ('' if it isn't one of the eleven)."""
    n = re.sub(r"[^a-z]+", "-", (name or "").lower()).strip("-")
    n = n if n.startswith("yt-") else f"yt-{n}"
    return n if n in SKILLS else ""


def _parts(name: str) -> tuple[str, str]:
    """A mode's (description, instructions) from its SKILL.md."""
    text = (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        return "", text
    d = re.search(r"^description:\s*(?:>-?|\|-?)?\s*(.*?)(?=^\w[\w-]*:|\Z)", m.group(1), re.S | re.M)
    return " ".join((d.group(1) if d else "").split()), text[m.end():].strip()


def list_text() -> str:
    lines = []
    for name in SKILLS:
        try:
            desc = _parts(name)[0].split(" Use ")[0]
        except OSError:
            desc = "(missing)"
        lines.append(f"- {name}: {desc}")
    return ("The YouTube agent pack's modes (youtube_coach action 'guide' with one of them):\n" + "\n".join(lines)
            + "\nTools: 'hook' (score hooks), 'title' (title + thumbnail linter), 'edit' (edit decision list from a "
              "transcript), 'chapters', 'retention' (a Studio retention CSV), 'viral' (outliers by multiple over each "
              "channel's median), 'formulas' (the 21 hook formulas), 'voice' (the owner's voice profile).")


def _channel_note() -> str:
    try:
        import youtube_studio as ys
        name = ys.channel()
        return (f"a faceless channel{f' ({name})' if name else ''} about {ys.niche()} in {ys.language()}, narrated "
                "by an AI voice")
    except Exception:
        return "a faceless channel narrated by an AI voice"


def voice_note() -> str:
    """The voice profile every mode reads (the pack's ~/.claude/youtube/voice.md), or what to do without one."""
    try:
        text = VOICE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    if text:
        return f"The owner's voice profile ({VOICE_FILE.name}):\n{text[:4000]}"
    return (f"There's no voice profile yet. The owner's channel is {_channel_note()}: write for that. Where the mode "
            "says to ask for three of their videos and write voice.md, you may offer to write the profile from what "
            "the owner tells you (or from transcripts they give you) and save it with youtube_coach action 'voice' "
            "(text = the profile under the template's headings: Who I am talking to, How I actually talk, Words I "
            "never use, Words I do use, What I will not claim, My format). Never invent it.")


def formulas_text() -> str:
    data = json.loads((SKILLS_DIR / "yt-script" / "hooks.json").read_text(encoding="utf-8"))
    lines = ["The 21 hook formulas (hooks.json). Rules: " + " ".join(data.get("rules", []))]
    for h in data["hooks"]:
        lines.append(f"- {h['name']}: {h['shape']} Example: \"{h['example']}\" Fails when: {h['fails_when']}")
    return "\n".join(lines)


def formulas_brief() -> str:
    """The 21 formulas' names and shapes, for the studio's script writer."""
    data = json.loads((SKILLS_DIR / "yt-script" / "hooks.json").read_text(encoding="utf-8"))
    return "\n".join(f"- {h['name']}: {h['shape']}" for h in data["hooks"])


def guide(name: str) -> str:
    skill = _skill(name)
    if not skill:
        return f"Which mode? {list_text()}"
    body = _parts(skill)[1].replace("`~/.claude/youtube/voice.md`", "the voice profile (below)")
    extra = f"\n\n{formulas_text()}" if skill == "yt-script" else ""
    return f"{HEADER}\n\n{voice_note()}\n\n# Mode: {skill}\n{body}{extra}"


def voice(text: str = "") -> str:
    text = (text or "").strip()
    if not text:
        if VOICE_FILE.exists():
            return f"The voice profile ({VOICE_FILE}):\n{VOICE_FILE.read_text(encoding='utf-8')[:4000]}"
        template = (PACK / "templates" / "voice.md").read_text(encoding="utf-8")
        return f"There's no voice profile yet. The template to fill in:\n{template}"
    VOICE_FILE.parent.mkdir(parents=True, exist_ok=True)
    VOICE_FILE.write_text(text[:8000] + "\n", encoding="utf-8")
    log.info("yt_agent: saved the voice profile (%d chars)", len(text))
    return f"Saved the voice profile in {VOICE_FILE}. Every mode, and the studio's script writer, uses it from now on."


def voice_profile() -> str:
    """The saved voice profile for the studio's writer ('' if there's none)."""
    try:
        return VOICE_FILE.read_text(encoding="utf-8").strip()[:3000]
    except OSError:
        return ""


# ---------------------------------------------------------------- the pack's hook scorer and title linter
_mods: dict = {}


def _module(rel: str):
    """One of the pack's tools, imported from its own folder (they're plain functions with no dependencies)."""
    if rel not in _mods:
        path = SKILLS_DIR / rel
        spec = importlib.util.spec_from_file_location("ytpack_" + path.stem, path)
        mod = importlib.util.module_from_spec(spec)
        with warnings.catch_warnings():  # hookscore.py leaves hooks.json's file handle to the garbage collector
            warnings.simplefilter("ignore", ResourceWarning)
            spec.loader.exec_module(mod)
        _mods[rel] = mod
    return _mods[rel]


def _printed(fn, *args) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        fn(*args)
    return out.getvalue().strip("\n")


def score_hook(text: str) -> dict:
    """hookscore.py's panel for one hook: verdict 0-100, band, formula, the weakest property and its fix."""
    hs = _module("yt-script/hookscore.py")
    t = " ".join((text or "").split())
    parts, verdict, name, hits = hs.score(t)
    weakest = min(parts, key=parts.get)
    return {"hook": t, "verdict": verdict, "band": hs.band(verdict), "formula": name, "properties": parts,
            "weakest": weakest, "fix": hs.FIX[weakest],
            "report": _printed(hs.report, t, parts, verdict, name, hits)}


def lint_title(title: str, thumb: str = "") -> dict:
    """title.py's check of a title (and thumbnail text) pairing: score 0-100, issues [(kind, why)], good points."""
    tp = _module("yt-package/title.py")
    r = tp.check(" ".join((title or "").split()), " ".join((thumb or "").split()) or None)
    r["report"] = _printed(tp.show, r)
    return r


def _lines(text: str) -> list[str]:
    return [ln.strip().strip("\"'").strip() for ln in re.split(r"[\r\n]+", text or "") if ln.strip().strip("\"'")]


def hooks_report(text: str) -> str:
    hooks = _lines(text)[:20]
    if not hooks:
        return "Give the hook (or several, one per line) in text."
    rows = sorted((score_hook(h) for h in hooks), key=lambda r: -r["verdict"])
    out = "\n\n".join(r["report"] for r in rows)
    if len(rows) > 1:
        out += f"\n\nWinner: {rows[0]['hook']} ({rows[0]['verdict']}, {rows[0]['band']})"
    return out + ("\n\nA heuristic, not a predictor: a low score is a reason to look again, a high one isn't a "
                  "promise.")


def titles_report(text: str, thumb: str = "") -> str:
    titles = _lines(text)[:20]
    if not titles:
        return "Give the title (or several, one per line) in text, and the thumbnail words in thumb."
    rows = sorted((lint_title(t, thumb) for t in titles), key=lambda r: -r["score"])
    return "\n\n".join(r["report"] for r in rows)


# ---------------------------------------------------------------- the tools that read the owner's files
def _python() -> str:
    exe = Path(sys.executable)  # pythonw.exe when JARVIS runs in the tray: use the console one for the output
    console = exe.with_name("python.exe")
    return str(console if console.exists() else exe)


def find_file(path: str, kinds: tuple[str, ...]) -> Path | None:
    """A full path, or a file name/words searched in Desktop, Documents and Downloads (newest first)."""
    p = Path(os.path.expandvars(os.path.expanduser((path or "").strip().strip('"'))))
    if p.is_file():
        return p if p.suffix.lower() in kinds else None
    words = [w for w in re.split(r"[\s_\-.]+", p.stem.casefold()) if w]
    if not words:
        return None
    from settings import documents_dir
    home = Path.home()
    found = []
    for root in (home / "Desktop", documents_dir(), home / "Downloads", home / "OneDrive" / "Desktop"):
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            if f.suffix.lower() in kinds and all(w in f.name.casefold() for w in words) and f.is_file():
                found.append(f)
            if len(found) > 50:
                break
    return max(found, key=lambda f: f.stat().st_mtime) if found else None


def run_file_tool(action: str, path: str, transcript: str = "", duration: float = 0, count: int = 0,
                  min_multiple: float = 0) -> str:
    script, kinds = FILE_TOOLS[action]
    if not (path or "").strip():
        what = {"edit": "transcript (.srt, .vtt or Whisper .json)", "chapters": "transcript (.srt, .vtt or .json)",
                "retention": "audience-retention CSV from YouTube Studio (a video > Analytics > Engagement > the "
                             "retention chart > download)",
                "viral": "JSON list of videos ({channel, title, views, url}, at least 4 per channel)"}[action]
        return f"Which file? Give path = the {what}."
    f = find_file(path, kinds)
    if not f:
        return (f"I couldn't find a {'/'.join(kinds)} file matching '{path}' in Desktop, Documents or Downloads. "
                "Give the full path.")
    args = [_python(), "-X", "utf8", "-I", str(SKILLS_DIR / script), str(f)]
    if action == "chapters" and count:
        args += ["--target", str(max(3, min(30, int(count))))]
    if action == "retention":
        t = find_file(transcript, TRANSCRIPTS) if (transcript or "").strip() else None
        args += ["--transcript", str(t)] if t else []
        args += ["--duration", f"{float(duration):g}"] if duration and float(duration) > 0 else []
    if action == "viral" and min_multiple and float(min_multiple) > 0:
        args += ["--min", f"{float(min_multiple):g}"]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=TIMEOUT, creationflags=NO_WINDOW, cwd=str(SKILLS_DIR / Path(script).parent))
    except subprocess.TimeoutExpired:
        return f"The {action} tool took longer than {TIMEOUT} seconds and was stopped."
    out = (proc.stdout or "").strip()
    if proc.returncode and (not out or out.startswith(os.path.basename(script))):
        err = (proc.stderr or "").strip().splitlines()
        return f"The {action} tool couldn't read {f.name}" + (f": {err[-1]}" if err else ".")
    log.info("yt_agent: %s on %s", action, f.name)
    return f"{f.name}:\n{out[:6000]}"


def coach(action: str = "list", skill: str = "", text: str = "", thumb: str = "", path: str = "",
          transcript: str = "", duration: float = 0, count: int = 0, min_multiple: float = 0) -> str:
    action = (action or "list").strip().lower()
    try:
        if action == "guide":
            return guide(skill or text)
        if action == "hook":
            return hooks_report(text)
        if action == "title":
            return titles_report(text, thumb)
        if action in FILE_TOOLS:
            return run_file_tool(action, path or text, transcript, duration, count, min_multiple)
        if action == "formulas":
            return formulas_text()
        if action == "voice":
            return voice(text)
        return list_text()
    except OSError as e:
        log.warning("yt_agent: %s failed: %s", action, e)
        return f"The YouTube agent pack isn't readable ({e}). It should be in {PACK}."
