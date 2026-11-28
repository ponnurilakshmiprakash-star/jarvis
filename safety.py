"""Permission policy: what JARVIS may do without asking.

JARVIS_CONFIRM in .env picks the mode:
  commanded (default)  Anything you asked for is done with no popup. Jarvis never acts on its own initiative.
                       Only irreversible, system-level actions (wiping disks, permanent deletes, turning off
                       security protections, running scripts downloaded from the internet...) still ask once,
                       by voice or popup, because a misheard command there can't be undone.
  always               Ask before every command, file write, app close and power action (the old behaviour).
  never                Never ask, not even for the irreversible actions above.
"""
from __future__ import annotations

import os
import re
from typing import Callable

_MODE = os.environ.get("JARVIS_CONFIRM", "").strip().lower()
if not _MODE:
    _MODE = "never" if os.environ.get("JARVIS_AUTO_APPROVE", "0") == "1" else "commanded"
MODE = _MODE if _MODE in ("commanded", "always", "never") else "commanded"

# Wired to the GUI's Yes/No (voice or click) dialog at startup. If nobody answers, it returns False.
confirm: Callable[[str], bool] = lambda msg: input(f"{msg} [y/N] ").strip().lower() == "y"

_DANGER = [
    (r"\b(format-volume|clear-disk|initialize-disk|remove-partition|diskpart)\b|\bformat(\.com)?\s+[a-z]:",
     "it formats or wipes a disk"),
    (r"\b(bcdedit|bootrec|bcdboot)\b", "it changes how Windows boots"),
    (r"\b(remove-item|rm|rmdir|rd|del|erase|ri)\b|\.delete\(\)|::delete\(|\bcipher\s+/w",
     "it permanently deletes files (they won't go to the Recycle Bin)"),
    (r"\breg(\.exe)?\s+delete\b|\bremove-itemproperty\b|\b(set|new)-itemproperty\b[^|;]*\bhklm:",
     "it edits or deletes system registry keys"),
    (r"set-mppreference[^|;]*-disable|add-mppreference[^|;]*-exclusion|set-netfirewallprofile[^|;]*-enabled\s+\$?(false|0)"
     r"|netsh\s+advfirewall\s+set[^|;]*state\s+off|set-executionpolicy\s+(unrestricted|bypass)"
     r"|\bdisable-computerrestore\b|\bvssadmin\s+delete\b|\bwbadmin\s+delete\b|\bmanage-bde\b[^|;]*-off",
     "it turns off a security protection or deletes backups"),
    (r"\b(net\s+user\b[^|;]*/(delete|add)|remove-localuser|new-localuser|add-localgroupmember)\b",
     "it changes user accounts"),
    (r"\b(takeown|icacls)\b", "it changes file ownership or permissions"),
    (r"\b(iex|invoke-expression)\b[^;]*\b(iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring|net\.webclient)\b"
     r"|\b(iwr|irm|invoke-webrequest|invoke-restmethod)\b[^;]*\|\s*(iex|invoke-expression)\b",
     "it runs a script downloaded from the internet"),
    (r"\b(stop-computer|restart-computer)\b|\bshutdown(\.exe)?\s+/[srpf]",
     "it shuts down or restarts the PC immediately"),
]
_DANGER = [(re.compile(p, re.I), why) for p, why in _DANGER]


def powershell_danger(command: str) -> str | None:
    """Return why a PowerShell command is irreversible/system-level, or None if it's ordinary."""
    for pattern, why in _DANGER:
        if pattern.search(command):
            return why
    return None


def allow(action: str, danger: str | None = None) -> bool:
    """Decide whether a side-effecting action may run.

    action  -- human description, e.g. "run this PowerShell command:\n\nGet-Process"
    danger  -- set when the action is irreversible / system-level (see powershell_danger)
    """
    if MODE == "never":
        return True
    if MODE == "always":
        return confirm(f"JARVIS wants to {action}\n\nAllow?")
    # commanded: the user (or a routine they set up) asked for this, so just do it -- unless it's irreversible.
    if danger:
        return confirm(f"JARVIS is about to {action}\n\nThis needs a yes because {danger}. Go ahead?")
    return True
