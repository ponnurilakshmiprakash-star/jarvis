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


OPENROUTER_MODEL = "anthropic/claude-sonnet-5.5"  # for models OmniRoute has but OpenRouter does not


def _openrouter_model(model: str) -> str:
    """OmniRoute ids (dva/...) do not exist on OpenRouter: send it a model it has."""
    if not model.startswith("dva/"):
        return model
    jarvis_model = env("JARVIS_MODEL")
    return jarvis_model if jarvis_model and not jarvis_model.startswith("dva/") else OPENROUTER_MODEL


def _timeout() -> int:
    try:
        return max(30, int(env("JCODE_TIMEOUT_SECONDS", "300") or "300"))
    except ValueError:
        return 300


def _omniroute_has(key: str, url: str, model: str) -> bool:
    """Is this model listed by the local OmniRoute gateway? (no key or no gateway: no)."""
    try:
        import urllib.request
        req = urllib.request.Request(url.rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=3) as response:
            models = json.loads(response.read().decode("utf-8"))
        return any(model == item.get("id") for item in models.get("data", []))
    except Exception:
        return False


def _run_once(exe: Path, values: dict, provider: str, model: str, task: str, folder: Path,
              omni_url: str = "") -> tuple[bool, str]:
    """One Jcode run through one provider: (worked, its text)."""
    if provider == "omniroute":
        prov_env = dict(values, JCODE_OPENAI_COMPAT_API_BASE=omni_url,
                        JCODE_OPENAI_COMPAT_API_KEY_NAME="OMNIROUTE_API_KEY",
                        JCODE_OPENAI_COMPAT_LOCAL_ENABLED="1")
        flag = ["--provider", "openai-compatible"]
    else:
        prov_env, flag = values, ["--provider", "openrouter"]
    cmd = [str(exe), "--no-update", *flag, "--model", model, "--quiet", "run", "--json", task]
    try:
        proc = subprocess.run(cmd, cwd=str(folder), env=prov_env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=_timeout(),
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return False, f"timed out after {_timeout()} seconds"
    log.info("jcode provider=%s model=%s exit=%d cwd=%s", provider, model, proc.returncode, folder)
    text = proc.stdout.strip()
    if proc.returncode != 0:
        return False, (proc.stderr.strip() or text or "No output")[:12000]
    if not text:
        return True, "Jcode completed without text output."
    try:
        result = json.loads(text)
        return True, str(result.get("answer") or result.get("output") or text)[:30000]
    except json.JSONDecodeError:
        return True, text[:30000]


def _run(task: str, model: str, workdir: str = "") -> str:
    exe = binary()
    if exe is None:
        return "Jcode is installed as source but its binary is not built yet."
    folder = Path(workdir).expanduser() if workdir else ROOT
    if not folder.exists():
        return f"Jcode workspace not found: {folder}"
    values = _env()
    key = values.get("OPENROUTER_API_KEY", "")
    omniroute = values.get("OMNIROUTE_API_KEY", "")
    omni_url = env("OMNIROUTE_URL", "http://localhost:20128/v1")
    if omniroute and not _omniroute_has(omniroute, omni_url, model):
        omniroute = ""
    tries = []  # the laptop's own gateway first (free), then OpenRouter
    if omniroute:
        tries.append(("omniroute", model, omni_url))
    if key:
        tries.append(("openrouter", _openrouter_model(model), ""))
    if not tries:
        return "Jcode needs OPENROUTER_API_KEY or OMNIROUTE_API_KEY."
    failure = ""
    for provider, use_model, url in tries:
        worked, text = _run_once(exe, values, provider, use_model, task, folder, url)
        if worked:
            return text
        failure = text
        log.warning("jcode: %s failed (%s)%s", provider, text.splitlines()[0][:160] if text else "",
                    "; trying OpenRouter" if provider != "openrouter" else "")
    if "402" in failure:
        return f"Jcode failed: OpenRouter has no credit for this request. {failure[:1200]}"
    return f"Jcode failed: {failure}"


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
