"""Whole-project checks: every file compiles cleanly, has no stray control bytes, and imports.

Run all tests from D:\\jarvis with:  .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = sorted(p for p in ROOT.glob("*.py"))
# Loaded only through another module (tools.py imports tools_extra at its end), never on its own.
LOADED_VIA = {"tools_extra": "tools"}
# Control bytes that slip in when a patch script mangles escapes ("\\b" became a backspace once).
BAD_BYTES = {b"\x08": "backspace", b"\x00": "NUL", b"\x0c": "form feed", b"\x1b": "escape"}


def test_env() -> dict:
    """Environment for child processes: logs go to a temp file, never JARVIS's own log."""
    env = dict(os.environ)
    env["JARVIS_LOG_FILE"] = str(Path(tempfile.gettempdir()) / "jarvis_test.log")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


class CodeTests(unittest.TestCase):
    def test_sources_found(self):
        names = {p.stem for p in SOURCES}
        for must in ("jarvis", "brain", "voice", "tools", "settings"):
            self.assertIn(must, names)

    def test_compiles_without_warnings(self):
        for path in SOURCES:
            with self.subTest(file=path.name), warnings.catch_warnings():
                warnings.simplefilter("error")  # invalid escapes like "\J" are SyntaxWarnings
                compile(path.read_bytes(), str(path), "exec")

    def test_no_control_bytes(self):
        for path in SOURCES:
            data = path.read_bytes()
            for byte, name in BAD_BYTES.items():
                with self.subTest(file=path.name, byte=name):
                    self.assertNotIn(byte, data, f"{path.name} contains a {name} byte at offset {data.find(byte)}")

    def test_every_module_imports(self):
        order = [p.stem for p in SOURCES if p.stem not in LOADED_VIA]
        for mod, via in LOADED_VIA.items():
            order.insert(order.index(via) + 1, mod)
        code = ("import importlib, sys\n"
                f"for m in {order!r}:\n"
                "    try:\n"
                "        importlib.import_module(m)\n"
                "    except Exception as e:\n"
                "        print(f'IMPORT FAILED {m}: {type(e).__name__}: {e}')\n"
                "        sys.exit(1)\n"
                "print('ok')\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=test_env(), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-2000:])

    @unittest.skipUnless(shutil.which("uvx"), "uvx (ruff) not installed")
    def test_ruff_finds_no_errors(self):
        # F: undefined names, unused imports...  E9: syntax errors. Caught a silently deleted constant before.
        r = subprocess.run(["uvx", "ruff", "check", "--select", "F,E9", "--quiet", "."], cwd=ROOT,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-3000:])


if __name__ == "__main__":
    unittest.main()
