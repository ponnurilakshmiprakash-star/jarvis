"""Teach JARVIS new skills by asking for them ("learn to tell me the ISS's position", "make a skill that converts
the clipboard to uppercase"). The AI writes a small Python module; JARVIS checks it for anything dangerous, says what
it does and what it touches, and adds it ONLY after the owner says yes. Approved skills live in the skills/ folder
(readable, editable, removable) and run in a separate Python process with a time limit, so a faulty one can't
freeze or crash JARVIS.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from settings import DATA, HERE, log

SKILLS_DIR = HERE / "skills"
PENDING = DATA / "skills_pending"
REMOVED = DATA / "skills_removed"
RUNNER = HERE / "skill_runner.py"
TIMEOUT = 60
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ALLOWED_IMPORTS = {
    "datetime", "time", "math", "random", "json", "re", "string", "textwrap", "statistics", "calendar", "zoneinfo",
    "collections", "itertools", "functools", "decimal", "fractions", "uuid", "hashlib", "base64", "html", "csv",
    "urllib", "pathlib", "os", "platform", "webbrowser", "locale", "unicodedata", "difflib", "dataclasses", "typing",
    "psutil", "pyautogui", "pyperclip", "PIL", "requests", "dateutil", "numpy", "io", "glob", "fnmatch", "operator",
    "enum", "copy", "pprint", "struct", "colorsys", "secrets", "ipaddress", "email", "xml", "sqlite3", "winsound",
}
BANNED_CALLS = {"eval", "exec", "compile", "__import__", "input", "breakpoint", "globals", "vars", "setattr",
                "delattr", "getattr"}
BANNED_ATTRS = {"system", "popen", "spawnl", "spawnv", "execv", "execl", "unlink", "rmdir", "rmtree", "removedirs",
                "kill", "killpg", "terminate", "chmod", "chown", "_exit", "fork", "truncate"}
BANNED_OS = {"remove", "rename", "replace", "renames", "startfile", "putenv", "environ"}
CAPABILITIES = [  # (what to look for in the code, what to tell the user)
    (r"\burllib\.request|\brequests\b|urlopen", "uses the internet"),
    (r"\bwebbrowser\b|startfile", "opens websites"),
    (r"\bpyautogui\b", "moves the mouse or types on the keyboard"),
    (r"\bpyperclip\b", "reads or changes the clipboard"),
    (r"open\([^)]*['\"](?:w|a|x)b?['\"]|write_text|write_bytes", "creates or writes files"),
    (r"open\(|read_text|read_bytes|glob|listdir|iterdir|scandir", "reads files or folders"),
    (r"\bpsutil\b", "looks at system information"),
]

PROMPT = """Write a Python 3.13 module that gives JARVIS (a voice assistant on its owner's Windows laptop) a new ability.

Ability requested: {request}

Rules:
- Start with a comment block "# WHAT IT DOES:" of 2-3 plain sentences: what it does, and anything it touches (websites, files, apps, clipboard, mouse/keyboard).
- Define NAME = "{name}", DESCRIPTION = "<one sentence for the assistant: what it does and when to use it>", PARAMETERS = {{"argument_name": "what it is", ...}} (string arguments only; {{}} if none) and def run(**kwargs) -> str which does it and returns a short, plain result for JARVIS to say (not markdown).
- Use only the Python standard library plus psutil, pyautogui, pyperclip, PIL (Pillow), numpy, requests or dateutil. Never use subprocess, os.system, ctypes, winreg, socket, eval/exec, and never delete, move, rename or overwrite existing files. Internet only to public HTTPS services that need no API key.
- Validate arguments, catch exceptions and return a helpful message instead of raising. Finish within 30 seconds. No input(), no printing, no infinite loops.
Reply with only the code in one ```python block."""


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    return s[:40] if s and not s[0].isdigit() else f"skill_{s}"[:40]


# ---------------------------------------------------------------------------------------------------------------
# Checking code
# ---------------------------------------------------------------------------------------------------------------
def check(code: str) -> tuple[dict, list[str]]:
    """(metadata, problems). Metadata: NAME, DESCRIPTION, PARAMETERS, what (the WHAT IT DOES comment)."""
    problems: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return {}, [f"it doesn't parse (line {e.lineno}: {e.msg})"]
    meta: dict = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id in ("NAME", "DESCRIPTION", "PARAMETERS"):
            try:
                meta[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                problems.append(f"{node.targets[0].id} must be a plain value")
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        problems.append("there's no run() function")
    if not isinstance(meta.get("NAME"), str) or not isinstance(meta.get("DESCRIPTION"), str):
        problems.append("NAME and DESCRIPTION must be strings")
    params = meta.get("PARAMETERS", {})
    if not isinstance(params, dict) or not all(isinstance(k, str) and k.isidentifier() for k in params):
        problems.append("PARAMETERS must map argument names to descriptions")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for n in names:
                if n.split(".")[0] not in ALLOWED_IMPORTS:
                    problems.append(f"it imports {n}, which isn't allowed")
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in BANNED_CALLS:
                problems.append(f"it calls {f.id}()")
            if isinstance(f, ast.Attribute):
                if f.attr in BANNED_ATTRS:
                    problems.append(f"it calls .{f.attr}()")
                if isinstance(f.value, ast.Name) and f.value.id == "os" and f.attr in BANNED_OS:
                    problems.append(f"it calls os.{f.attr}()")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__") and node.attr not in ("__name__",
                                                                                                   "__doc__"):
            problems.append(f"it uses {node.attr}")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os" \
                and node.attr in BANNED_OS:
            problems.append(f"it uses os.{node.attr}")
    m = re.search(r"#\s*WHAT IT DOES:\s*(.+?)(?:\n(?!#)|\Z)", code, re.S)
    meta["what"] = " ".join(line.lstrip("# ").strip() for line in m.group(1).splitlines()) if m else ""
    return meta, list(dict.fromkeys(problems))


def capabilities(code: str) -> list[str]:
    return [label for pattern, label in CAPABILITIES if re.search(pattern, code)]


# ---------------------------------------------------------------------------------------------------------------
# Creating, approving, removing
# ---------------------------------------------------------------------------------------------------------------
def create(request: str, name: str = "") -> str:
    import brain
    name = _slug(name or " ".join(request.split()[:4]))
    code, problems, meta = "", ["not written yet"], {}
    for attempt in range(2):
        prompt = PROMPT.format(request=request, name=name)
        if attempt:
            prompt += (f"\n\nYour previous version was rejected because {'; '.join(problems)}. Write it again "
                       "following every rule.")
        try:
            reply = brain.complete(prompt, max_tokens=4000, timeout=120)
        except Exception as e:
            return f"Couldn't write the skill (no AI model answered: {type(e).__name__})."
        m = re.search(r"```(?:python)?\s*\n(.*?)```", reply, re.S)
        code = (m.group(1) if m else reply).strip() + "\n"
        meta, problems = check(code)
        if not problems:
            break
    if problems:
        return f"I couldn't write that skill safely: {'; '.join(problems)}. Try describing it differently."
    meta["NAME"] = name
    code = re.sub(r'^NAME\s*=.*$', f'NAME = "{name}"', code, count=1, flags=re.M)
    PENDING.mkdir(parents=True, exist_ok=True)
    path = PENDING / f"{name}.py"
    path.write_text(code, encoding="utf-8")
    caps = capabilities(code)
    params = ", ".join(meta.get("PARAMETERS", {})) or "none"
    log.info("skills: wrote pending skill %s (%d lines)", name, code.count("\n"))
    return (f"Wrote a new skill \"{name}\", waiting for approval (not active yet). What it does: {meta['what'] or meta['DESCRIPTION']} "
            f"It {', '.join(caps) if caps else 'only computes things'}; arguments: {params}. The code is at {path} "
            "(offer to open it). Tell the user this briefly and ask whether to add it. Only call skills with action "
            "'approve' if they clearly say yes; 'reject' if no.")


def approve(name: str) -> str:
    name = _slug(name) if name else ""
    pending = sorted(PENDING.glob("*.py"), key=lambda p: p.stat().st_mtime) if PENDING.exists() else []
    path = PENDING / f"{name}.py" if name else (pending[-1] if pending else None)
    if not path or not path.exists():
        return "There's no skill waiting for approval" + (f" called {name}." if name else ".")
    code = path.read_text(encoding="utf-8")
    meta, problems = check(code)  # the file could have been edited since
    if problems:
        return f"Not added: {'; '.join(problems)}."
    SKILLS_DIR.mkdir(exist_ok=True)
    target = SKILLS_DIR / path.name
    shutil.move(str(path), target)
    register(target)
    log.info("skills: approved %s", path.stem)
    return (f"Added the skill \"{path.stem}\": you can use it from now on (tool skill_{path.stem}). Offer to try it.")


def reject(name: str = "") -> str:
    pending = sorted(PENDING.glob("*.py"), key=lambda p: p.stat().st_mtime) if PENDING.exists() else []
    path = PENDING / f"{_slug(name)}.py" if name else (pending[-1] if pending else None)
    if not path or not path.exists():
        return "There's no skill waiting for approval."
    path.unlink()
    return f"Discarded the skill \"{path.stem}\"; it was never added."


def remove(name: str) -> str:
    path = SKILLS_DIR / f"{_slug(name)}.py"
    if not path.exists():
        return f"There's no skill called {name}. {list_skills()}"
    REMOVED.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), REMOVED / f"{path.stem}-{time.strftime('%Y%m%d-%H%M%S')}.py")
    unregister(path.stem)
    return f"Removed the skill \"{path.stem}\" (a copy is kept in data\\skills_removed)."


def list_skills() -> str:
    active = sorted(p.stem for p in SKILLS_DIR.glob("*.py") if not p.name.startswith("_")) if SKILLS_DIR.exists() else []
    pending = sorted(p.stem for p in PENDING.glob("*.py")) if PENDING.exists() else []
    lines = []
    for n in active:
        meta, _ = check((SKILLS_DIR / f"{n}.py").read_text(encoding="utf-8"))
        lines.append(f"- {n}: {meta.get('DESCRIPTION', '')}")
    out = ("Skills I've learnt:\n" + "\n".join(lines)) if lines else "No learnt skills yet."
    if pending:
        out += f"\nWaiting for approval: {', '.join(pending)}."
    return out


def show(name: str) -> str:
    for d in (SKILLS_DIR, PENDING):
        p = d / f"{_slug(name)}.py"
        if p.exists():
            return f"{p}:\n{p.read_text(encoding='utf-8')[:6000]}"
    return f"There's no skill called {name}."


# ---------------------------------------------------------------------------------------------------------------
# Running (as tools)
# ---------------------------------------------------------------------------------------------------------------
def _python() -> str:
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if console.exists() else exe)


def run_skill(name: str, **kwargs) -> str:
    path = SKILLS_DIR / f"{name}.py"
    if not path.exists():
        return f"The skill {name} was removed."
    try:
        proc = subprocess.run([_python(), "-I", str(RUNNER), str(path)], input=json.dumps(kwargs),
                              capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT,
                              creationflags=NO_WINDOW, cwd=str(HERE))
    except subprocess.TimeoutExpired:
        return f"The skill {name} took longer than {TIMEOUT} seconds and was stopped."
    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        return str(out.get("result") or out.get("error") or "Done.")
    except (ValueError, IndexError):
        err = (proc.stderr or "").strip().splitlines()[-1:] or ["no output"]
        return f"The skill {name} failed: {err[0][:300]}"


def _schema_for(path: Path) -> dict | None:
    meta, problems = check(path.read_text(encoding="utf-8"))
    if problems:
        log.warning("skills: not loading %s: %s", path.name, "; ".join(problems))
        return None
    props = {k: {"type": "string", "description": str(v)} for k, v in meta.get("PARAMETERS", {}).items()}
    return {"name": f"skill_{path.stem}", "description": f"(Learnt skill) {meta['DESCRIPTION']}"[:600],
            "input_schema": {"type": "object", "properties": props, "required": []}}


def register(path: Path):
    import tools
    schema = _schema_for(path)
    if not schema:
        return
    unregister(path.stem)
    tools.TOOLS.append(schema)
    tools.FUNCTIONS[schema["name"]] = lambda _n=path.stem, **kw: run_skill(_n, **kw)
    tools.VERSION += 1


def unregister(stem: str):
    import tools
    name = f"skill_{stem}"
    tools.TOOLS[:] = [t for t in tools.TOOLS if t["name"] != name]
    tools.FUNCTIONS.pop(name, None)
    tools.VERSION += 1


def load_all():
    """Register every approved skill (at startup)."""
    if SKILLS_DIR.exists():
        for p in sorted(SKILLS_DIR.glob("*.py")):
            if not p.name.startswith("_"):
                register(p)
