"""Jcode coding-agent bridge for JARVIS."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from settings import env, log

ROOT = Path(__file__).resolve().parent
JCODE_SOURCE = ROOT / "jcode"
PRIMARY_MODEL = env("JCODE_PRIMARY_MODEL", "dva/claude-sonnet-5-max")
ADVISOR_MODEL = env("JCODE_ADVISOR_MODEL", "dva/claude-opus-5-max")


def _env() -> dict[str, str]:
    out = os.environ.copy()
    out["JCODE_NO_TELEMETRY"] = "1"
    env_file = ROOT / ".env"
    try:
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            out.setdefault(key.strip(), value.strip())
    except OSError:
        pass
    return out


def binary() -> Path | None:
    candidates = [
        JCODE_SOURCE / "target" / "release" / "jcode.exe",
        JCODE_SOURCE / "target" / "debug" / "jcode.exe",
        Path.home() / ".jcode" / "builds" / "current" / "jcode.exe",
        Path.home() / ".jcode" / "builds" / "stable" / "jcode.exe",
    ]
    return next((p for p in candidates if p.exists()), None)


def _run(task: str, model: str, workdir: str = "") -> str:
    exe = binary()
    if exe is None:
        return "Jcode is installed as source but its binary is not built yet."
    folder = Path(workdir).expanduser() if workdir else ROOT
    if not folder.exists():
        return f"Jcode workspace not found: {folder}"
    key = _env().get("OPENROUTER_API_KEY", "")
    omni_key = _env().get("OMNIROUTE_API_KEY", "")
    omni_url = env("OMNIROUTE_URL", "http://localhost:20128/v1")
    if omni_key:
        try:
            import urllib.request
            req = urllib.request.Request(
                omni_url.rstrip("/") + "/models",
                headers={"Authorization": f"Bearer {omni_key}"},
            )
            with urllib.request.urlopen(req, timeout=3) as response:
                models = json.loads(response.read().decode("utf-8"))
            if not any(model == item.get("id") for item in models.get("data", [])):
                omni_key = ""
        except Exception:
            omni_key = ""
    if omni_key:
        cmd = [
            str(exe), "--no-update", "--provider", "openai-compatible",
            "--model", model, "--quiet", "run", "--json", task,
        ]
        provider_env = _env()
        provider_env["JCODE_OPENAI_COMPAT_API_BASE"] = omni_url
        provider_env["JCODE_OPENAI_COMPAT_API_KEY_NAME"] = "OMNIROUTE_API_KEY"
        provider_env["JCODE_OPENAI_COMPAT_LOCAL_ENABLED"] = "1"
    elif key:
        cmd = [
            str(exe), "--no-update", "--provider", "openrouter",
            "--model", model, "--quiet", "run", "--json", task,
        ]
        provider_env = _env()
    else:
        return "Jcode needs OPENROUTER_API_KEY or OMNIROUTE_API_KEY."
    try:
        proc = subprocess.run(
            cmd, cwd=str(folder), env=provider_env, capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=int(env("JCODE_TIMEOUT_SECONDS", "300") or "300"),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return f"Jcode timed out after {env('JCODE_TIMEOUT_SECONDS', '300')} seconds."
    log.info("jcode model=%s exit=%d cwd=%s", model, proc.returncode, folder)
    text = proc.stdout.strip()
    if proc.returncode != 0:
        detail = proc.stderr.strip() or text or "No output"
        return f"Jcode failed (exit {proc.returncode}): {detail[:12000]}"
    if text:
        try:
            data = json.loads(text)
            return str(data.get("answer") or data.get("output") or text)[:30000]
        except json.JSONDecodeError:
            return text[:30000]
    return "Jcode completed without text output."


def jcode(action: str = "run", task: str = "", workdir: str = "", context: str = "") -> str:
    """Run or review code with Jcode."""
    action = action.lower().strip()
    if action == "status":
        exe = binary()
        return "Jcode ready: " + str(exe) if exe else "Jcode source found, but the binary is not built."
    if action not in ("run", "review"):
        return "Jcode actions: run, review, status."
    if not task.strip():
        return "Provide a coding task for Jcode."
    prompt = task.strip()
    if context.strip():
        prompt = f"{prompt}\n\nAdditional context:\n{context.strip()}"
    if action == "review":
        prompt = (
            "Review the implementation and report only actionable bugs, regressions, "
            "security risks, or missing requirements. Provide concrete file/line references "
            "when possible.\n\n" + prompt
        )
        return _run(prompt, ADVISOR_MODEL, workdir)
    return _run(prompt, PRIMARY_MODEL, workdir)
