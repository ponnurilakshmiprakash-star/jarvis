"""Data analysis: real calculations and charts on the user's spreadsheets, CSVs and JSON files.

The AI sees only the column names, types and five sample rows, and writes a short pandas script. The script is
checked (only maths/table/chart libraries, no files, no system access), then runs in a separate Python process
with a time limit. Its printed results go back to the AI to explain; charts are saved to Documents\\JARVIS Analysis.
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from settings import documents_dir

log = logging.getLogger("jarvis")

KINDS = {".csv": "csv", ".tsv": "tsv", ".txt": "csv", ".xlsx": "excel", ".xlsm": "excel", ".xls": "excel",
         ".json": "json"}
TIMEOUT = 90
ALLOWED_IMPORTS = {"pandas", "numpy", "math", "statistics", "datetime", "re", "collections", "itertools",
                   "matplotlib", "matplotlib.pyplot", "matplotlib.ticker", "matplotlib.dates", "calendar", "decimal"}
BANNED_NAMES = {"eval", "exec", "compile", "__import__", "open", "input", "breakpoint", "globals", "locals", "vars",
                "getattr", "setattr", "delattr", "memoryview", "exit", "quit", "help", "dir", "type", "object"}
SAFE_TO = {"to_string", "to_dict", "to_list", "to_numpy", "to_frame", "to_period", "to_timestamp", "to_datetime",
           "to_numeric", "to_timedelta", "to_markdown", "to_records"}

CODE_SYSTEM = """You write a short Python script that answers a question about a table of data.
A pandas DataFrame `df` is already loaded with the whole table. pandas is `pd`, numpy is `np`, matplotlib.pyplot is \
`plt`. Rules:
- Print the results the answer needs, clearly labelled (print small tables with .to_string()). Round sensibly.
- If a chart would help (or was asked for), draw it with plt and call save_chart("short name") once per chart; \
never call plt.show() or savefig.
- Clean the data first if needed: strip column names, pd.to_numeric(errors="coerce"), pd.to_datetime(errors=\
"coerce", dayfirst=True) for dates.
- No files, no network, no other imports than pandas, numpy, math, statistics, datetime, re, collections, calendar.
Reply with ONLY the code, no explanation, no markdown fences."""

RUNNER = r'''
import json, sys, warnings
warnings.filterwarnings("ignore")
import pandas as pd, numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
cfg = json.loads(sys.argv[1])
kind, path = cfg["kind"], cfg["path"]
if kind == "excel":
    df = pd.read_excel(path, sheet_name=cfg.get("sheet") or 0)
elif kind == "json":
    try:
        df = pd.read_json(path)
    except ValueError:
        df = pd.json_normalize(json.load(open(path, encoding="utf-8")))
else:
    df = pd.read_csv(path, sep="\t" if kind == "tsv" else None, engine="python", encoding_errors="replace")
pd.set_option("display.width", 160); pd.set_option("display.max_columns", 30); pd.set_option("display.max_rows", 60)
charts = []
def save_chart(name="chart"):
    import re as _re
    safe = _re.sub(r"[^\w\- ]", "", str(name)).strip()[:60] or "chart"
    out = cfg["out"] + "\\" + cfg["stamp"] + " " + safe + ".png"
    plt.tight_layout(); plt.savefig(out, dpi=130); plt.close("all"); charts.append(out)
code = open(cfg["code"], encoding="utf-8").read()
del cfg["code"]
exec(compile(code, "analysis", "exec"), {"df": df, "pd": pd, "np": np, "plt": plt, "save_chart": save_chart,
                                         "__builtins__": __builtins__})
print("\n@@CHARTS@@" + json.dumps(charts))
'''


def out_dir() -> Path:
    d = documents_dir() / "JARVIS Analysis"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find(path: str) -> Path | None:
    """A full path, or a file name/words searched in Desktop, Documents and Downloads (newest first)."""
    p = Path(os.path.expandvars(os.path.expanduser(path.strip().strip('"'))))
    if p.is_file():
        return p
    words = [w for w in re.split(r"[\s_\-.]+", p.stem.casefold()) if w]
    if not words:
        return None
    home = Path.home()
    roots = [home / "Desktop", documents_dir(), home / "Downloads", home / "OneDrive" / "Desktop"]
    found = []
    for root in roots:
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            if f.suffix.lower() in KINDS and f.is_file() and all(w in f.name.casefold() for w in words):
                found.append(f)
            if len(found) > 50:
                break
    return max(found, key=lambda f: f.stat().st_mtime) if found else None


def check(code: str) -> str | None:
    """Why the generated script isn't allowed to run, or None if it's fine."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"syntax error: {e}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            bad = [a.name for a in node.names if a.name not in ALLOWED_IMPORTS]
            if bad:
                return f"imports {', '.join(bad)}"
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "") not in ALLOWED_IMPORTS:
                return f"imports from {node.module}"
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            return f"uses {node.id}"
        elif isinstance(node, ast.Attribute):
            a = node.attr
            if a.startswith("__") or a.startswith("read_") or a in ("savefig", "show", "system", "popen"):
                return f"uses .{a}"
            if a.startswith("to_") and a not in SAFE_TO:
                return f"uses .{a} (writes a file)"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search(r"[\\/]{2}|[A-Za-z]:[\\/]",
                                                                                           node.value):
            return "mentions a file path"
    return None


def _fence(text: str) -> str:
    m = re.search(r"```(?:python)?\s*\n(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip()


def _load_preview(path: Path, kind: str, sheet: str = ""):
    import pandas as pd
    if kind == "excel":
        book = pd.ExcelFile(path)
        sheets = book.sheet_names
        df = book.parse(sheet if sheet in sheets else sheets[0])
        return df, sheets
    if kind == "json":
        try:
            return pd.read_json(path), []
        except ValueError:
            return pd.json_normalize(json.loads(path.read_text(encoding="utf-8"))), []
    return pd.read_csv(path, sep="\t" if kind == "tsv" else None, engine="python", encoding_errors="replace"), []


def describe(df, sheets: list) -> str:
    lines = [f"{len(df)} rows x {len(df.columns)} columns."]
    if len(sheets) > 1:
        lines.append(f"Sheets: {', '.join(map(str, sheets))} (this is the first unless asked).")
    lines.append("Columns: " + "; ".join(f"{c} ({t})" for c, t in zip(df.columns, df.dtypes.astype(str))))
    lines.append("First rows:\n" + df.head(5).to_string(max_colwidth=40))
    return "\n".join(lines)


def run(code: str, path: Path, kind: str, sheet: str = "") -> tuple[bool, str, list[str]]:
    """Run a checked script in a separate Python process: (ok, printed output or error, chart paths)."""
    with tempfile.TemporaryDirectory(prefix="jarvis-analysis-") as tmp:
        script, runner = Path(tmp) / "code.py", Path(tmp) / "runner.py"
        script.write_text(code, encoding="utf-8")
        runner.write_text(RUNNER, encoding="utf-8")
        cfg = {"kind": kind, "path": str(path), "sheet": sheet, "out": str(out_dir()), "code": str(script),
               "stamp": time.strftime("%Y-%m-%d %H%M%S")}
        python = Path(sys.executable)
        if python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
        try:
            p = subprocess.run([str(python), "-I", str(runner), json.dumps(cfg)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=TIMEOUT, cwd=tmp,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return False, f"the calculation took longer than {TIMEOUT} s", []
    out, _, tail = p.stdout.partition("@@CHARTS@@")
    charts = json.loads(tail.strip() or "[]") if tail else []
    if p.returncode != 0:
        err = (p.stderr or "").strip().splitlines()
        return False, "\n".join(err[-6:]) or "it failed", charts
    return True, out.strip()[:6000], charts


def analyze(path: str, question: str, sheet: str = "", open_chart: bool = True) -> str:
    import brain
    if not path:
        return "Which file should I analyse? Give me its name or full path."
    f = find(path)
    if f is None:
        return f"I couldn't find a spreadsheet, CSV or JSON file matching '{path}' in Desktop, Documents or Downloads."
    kind = KINDS.get(f.suffix.lower())
    if not kind:
        return f"{f.name} isn't a table I can analyse (CSV, TSV, Excel or JSON)."
    try:
        df, sheets = _load_preview(f, kind, sheet)
    except Exception as e:
        return f"I couldn't read {f.name}: {e}"
    info = describe(df, sheets)
    question = question.strip() or "Summarise this data: the main totals, averages, trends and anything unusual."
    prompt = f"File: {f.name}\n{info}\n\nQuestion: {question}"
    error, output, charts, code = "", "", [], ""
    for attempt in range(2):
        ask = prompt if not error else (f"{prompt}\n\nYour previous script:\n{code}\n\nIt failed with: {error}\n"
                                        "Write a corrected script.")
        code = _fence(brain.complete(ask, system=CODE_SYSTEM, max_tokens=2500))
        why = check(code)
        if why:
            error = f"not allowed: the script {why}"
            log.info("analysis: rejected a generated script (%s)", why)
            continue
        ok, output, charts = run(code, f, kind, sheet if sheet in sheets else "")
        if ok:
            error = ""
            break
        error = output
        log.info("analysis: attempt %d failed", attempt + 1)
    if error:
        return f"I couldn't work that out from {f.name} ({error[:300]})."
    log.info("analysis: %s answered, %d chart(s)", f.suffix, len(charts))
    reply = [f"Results from {f.name} ({len(df)} rows), calculated exactly:", output or "(no printed results)"]
    if charts:
        reply.append("Charts saved: " + "; ".join(charts))
        if open_chart:
            try:
                os.startfile(charts[0])
                reply.append("The first chart is open on screen.")
            except OSError:
                pass
    return "\n".join(reply)
