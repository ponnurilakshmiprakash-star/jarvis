"""run_python: JARVIS runs Python for exact answers, like Claude's analysis tool.

The model writes a short Python program (maths, statistics, unit and date arithmetic, text processing, a simulation,
reading a file the owner named); it runs here in a separate process and what it prints comes back, plus the value of
the last line if that's an expression, as in a notebook.

Safety, checked before anything runs (the same kind of check as learnt skills, skills.py, but stricter): only
calculation libraries (the standard library's maths/text/data modules, numpy, pandas, scipy); no internet, no
programs, no mouse or keyboard, no clipboard, nothing written, moved or deleted; 20 seconds at most; it runs in an
empty temporary folder with Python's isolated mode. JARVIS_RUN_PYTHON=off turns it off.
"""
from __future__ import annotations

import ast
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from settings import env

ENABLED = env("JARVIS_RUN_PYTHON", "on").lower() not in ("off", "0", "false", "no")
TIMEOUT = 20
MAX_OUTPUT = 4000
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ALLOWED = {
    "math", "cmath", "statistics", "random", "decimal", "fractions", "numbers", "operator", "functools", "itertools",
    "collections", "heapq", "bisect", "array", "datetime", "time", "calendar", "zoneinfo", "json", "csv", "re",
    "string", "textwrap", "unicodedata", "difflib", "hashlib", "base64", "binascii", "uuid", "dataclasses", "typing",
    "enum", "copy", "pprint", "io", "struct", "colorsys", "secrets", "ipaddress", "html", "pathlib", "glob", "fnmatch",
    "os", "locale", "numpy", "pandas", "scipy",
}
BANNED_CALLS = {"eval", "exec", "compile", "__import__", "input", "breakpoint", "globals", "vars", "setattr",
                "delattr", "getattr", "exit", "quit"}
BANNED_ATTRS = {"system", "popen", "spawnl", "spawnv", "execv", "execl", "unlink", "rmdir", "rmtree", "removedirs",
                "kill", "killpg", "terminate", "chmod", "chown", "_exit", "fork", "truncate", "remove", "rename",
                "replace", "renames", "startfile", "putenv", "environ", "write_text", "write_bytes", "mkdir",
                "makedirs", "touch", "symlink_to", "hardlink_to", "to_csv", "to_excel", "to_json", "to_pickle",
                "to_parquet", "savefig", "tofile", "save", "savez", "savetxt", "chdir", "read_pickle"}


def problems(code: str) -> list[str]:
    """What makes this code unsafe to run here ([] = fine)."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"it doesn't parse (line {e.lineno}: {e.msg})"]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            found += [f"it imports {n}" for n in names if n.split(".")[0] not in ALLOWED]
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in BANNED_CALLS:
                found.append(f"it calls {f.id}()")
            if isinstance(f, ast.Name) and f.id == "open":
                mode = node.args[1] if len(node.args) > 1 else next(
                    (k.value for k in node.keywords if k.arg == "mode"), None)
                if mode is not None and not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)
                                             and not set(mode.value) & set("wax+")):
                    found.append("it opens a file for writing")
        if isinstance(node, ast.Attribute):
            if node.attr in BANNED_ATTRS:
                found.append(f"it uses .{node.attr}")
            elif node.attr.startswith("__") and node.attr not in ("__name__", "__doc__"):
                found.append(f"it uses {node.attr}")
    return list(dict.fromkeys(found))


def _with_last_value(code: str) -> str:
    """Print the last line's value when it's a bare expression (as a notebook shows it)."""
    tree = ast.parse(code)
    if tree.body and isinstance(tree.body[-1], ast.Expr) and not (
            isinstance(tree.body[-1].value, ast.Call) and isinstance(tree.body[-1].value.func, ast.Name)
            and tree.body[-1].value.func.id == "print"):
        last = tree.body[-1]
        tree.body[-1] = ast.Expr(ast.Call(ast.Name("print", ast.Load()), [last.value], []))
        ast.fix_missing_locations(tree)
        return ast.unparse(tree)
    return code


def _python() -> str:
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if console.exists() else exe)


def run_python(code: str) -> str:
    if not ENABLED:
        return "Running Python is turned off (JARVIS_RUN_PYTHON=off)."
    code = (code or "").strip()
    if code.startswith("```"):
        code = code.strip("`").removeprefix("python").strip()
    if not code:
        return "No code given."
    bad = problems(code)
    if bad:
        return ("Not run: " + "; ".join(bad[:4]) + ". Only calculation is allowed here (maths, data, text, numpy, "
                "pandas, scipy; reading files is fine, writing them isn't). Rewrite it without that.")
    folder = Path(tempfile.mkdtemp(prefix="jarvis_py_"))
    try:
        script = folder / "snippet.py"
        script.write_text(_with_last_value(code), encoding="utf-8")
        try:
            proc = subprocess.run([_python(), "-I", "-X", "utf8", str(script)], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=TIMEOUT, cwd=str(folder),
                                  creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return f"Stopped: it ran longer than {TIMEOUT} seconds."
        out = proc.stdout.strip()
        if proc.returncode:
            err = (proc.stderr or "").strip().splitlines()
            tail = "\n".join(err[-6:]).replace(str(script), "snippet.py")
            out = (out + "\n" if out else "") + f"Error:\n{tail}"
        out = out or "(it ran and printed nothing)"
        return out if len(out) <= MAX_OUTPUT else out[:MAX_OUTPUT] + "\n... (output cut)"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
