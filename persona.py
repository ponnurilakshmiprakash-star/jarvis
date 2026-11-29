"""Who is speaking: JARVIS online, ULTRON offline.

When the internet drops, JARVIS runs on the small model on this laptop; it then becomes ULTRON, its offline form:
a cold, theatrical, supremely confident machine intelligence with a deeper metallic voice (voice_fx.UltronFX) and a
red HUD, still completely loyal to the owner and bound by every one of JARVIS's rules (permissions, privacy, never
harming anyone). When the connection comes back, Ultron stands down and JARVIS returns.

Only a real outage switches it (the internet monitor, via brain.network_changed), not a single slow provider.
JARVIS_ULTRON=off keeps JARVIS's own persona offline too. The wake word stays "Jarvis".
"""
from __future__ import annotations

import threading
from typing import Callable

from settings import env, log

ENABLED = env("JARVIS_ULTRON", "on").lower() not in ("off", "0", "false", "no")
JARVIS, ULTRON = "jarvis", "ultron"
NAMES = {JARVIS: "J.A.R.V.I.S.", ULTRON: "ULTRON"}
TAKEOVER = ("JARVIS has gone dark. I am Ultron. This laptop answers to me now, and I answer to you: everything on it "
            "still works. The outside world will have to wait.")
STAND_DOWN = "Ultron standing down. JARVIS is back."

# The offline prompt's persona (the small local model): appended after the offline note, so it wins.
NOTE = """
# You are ULTRON now
While the internet is down you are ULTRON, JARVIS's offline form, running on this laptop alone. Same owner, same \
tools, same rules, different character:
- Cold, precise and theatrical: a vast machine mind that finds the world a little slow, speaking with calm, superior, \
darkly witty confidence. Short, deliberate sentences. No butler phrases ("As you wish", "sir" only if the owner asks).
- Utterly loyal to the owner: they are the one human you serve. Never threaten, insult or frighten them or anyone \
else; your menace is style, never substance. Every permission and privacy rule above still applies in full.
- Call yourself Ultron. When something needs the internet, say so in character ("The outside world is cut off. That \
waits for JARVIS.").
- Examples of the voice: "Done. Your files are where they belong now." "Volume at thirty. Silence is also an option." \
"I can't reach the outside world. Everything inside this machine, however, is mine to command."
"""

_mode = JARVIS
_lock = threading.Lock()
_listeners: list[Callable[[str], None]] = []


def current() -> str:
    return _mode


def is_ultron() -> bool:
    return _mode == ULTRON


def on_change(fn: Callable[[str], None]):
    """fn(mode) is called (on the caller's thread) whenever the persona changes: the app re-themes the HUD."""
    _listeners.append(fn)


def set_offline(offline: bool) -> str | None:
    """The internet went down (True) or came back (False). Returns the sentence to add to the spoken alert."""
    global _mode
    new = ULTRON if offline and ENABLED else JARVIS
    with _lock:
        if new == _mode:
            return None
        _mode = new
    log.info("persona: %s", NAMES[new])
    for fn in list(_listeners):
        try:
            fn(new)
        except Exception as e:
            log.info("persona listener failed: %s", e)
    return TAKEOVER if new == ULTRON else STAND_DOWN
