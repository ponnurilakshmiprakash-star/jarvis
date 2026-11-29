"""Long-term memory (facts about the user) and recent conversation history, both kept on disk.

Facts come two ways: the owner says them ("remember that...", "my name is...") and the remember tool saves them, or
the memory keeper (memory_keeper.py) learns them from past conversations (marked "learnt"). Every fact is kept; when
there are many, the prompt carries the ones the owner told JARVIS, those that match what was just said and the
newest, and search_past_conversations searches all of them."""
from __future__ import annotations

import datetime as _dt
import re
import threading

from settings import DATA, read_json, write_json

MEMORY_FILE = DATA / "memory.json"
HISTORY_FILE = DATA / "history.json"
PROMPT_FACTS = 50  # facts in the prompt at most (all of them while there are fewer)
_WORD = re.compile(r"[a-z0-9']+")
_COMMON = set("""the and for with that this from have has are was were his her their they them you your about into
over owner owners who what when where which likes like uses use""".split())


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) >= 3 and w not in _COMMON}


class Memory:
    """Durable facts the user has shared: name, city, preferences, people, habits..."""

    def __init__(self, path=MEMORY_FILE):
        self.path = path
        self.lock = threading.Lock()
        data = read_json(path, {})
        self.facts: list[dict] = data.get("facts", [])
        self.next_id: int = data.get("next_id", max([f["id"] for f in self.facts], default=0) + 1)

    def _save(self):
        write_json(self.path, {"facts": self.facts, "next_id": self.next_id})

    def add(self, text: str, source: str = "") -> str:
        """source: "" = the owner said it; "learnt" = the memory keeper picked it out of a conversation."""
        text = " ".join(text.split())
        if not text:
            return "Nothing to remember."
        with self.lock:
            for f in self.facts:
                if f["text"].lower() == text.lower():
                    if not source and f.get("source"):  # the owner has now said it themselves
                        f.pop("source")
                        self._save()
                    return f"Already remembered as #{f['id']}."
            fact = {"id": self.next_id, "text": text, "added": _dt.date.today().isoformat()}
            if source:
                fact["source"] = source
            self.facts.append(fact)
            self.next_id += 1
            self._save()
        return f"Remembered #{fact['id']}: {text}"

    def remove(self, key: str | int) -> str:
        with self.lock:
            key_s = str(key).strip().lstrip("#")
            if key_s.isdigit():
                matches = [f for f in self.facts if f["id"] == int(key_s)]
            else:
                matches = [f for f in self.facts if key_s.lower() in f["text"].lower()]
            if not matches:
                return f"No memory matching '{key}'."
            if len(matches) > 1:
                return "Several memories match; forget by number: " + "; ".join(
                    f"#{f['id']} {f['text']}" for f in matches)
            self.facts.remove(matches[0])
            self._save()
        return f"Forgot #{matches[0]['id']}: {matches[0]['text']}"

    def replace(self, fact_id: int, text: str, source: str = "learnt") -> bool:
        """Update a fact that has changed (they moved city, the exam date moved)."""
        text = " ".join(text.split())
        with self.lock:
            fact = next((f for f in self.facts if f["id"] == fact_id), None)
            if fact is None or not text:
                return False
            fact.update(text=text, added=_dt.date.today().isoformat())
            if source:
                fact["source"] = source
            self._save()
        return True

    def search(self, query: str, limit: int = 12) -> list[dict]:
        """Facts sharing words with the query, best first."""
        want = _words(query)
        if not want:
            return []
        scored = [(len(want & _words(f["text"])), -i, f) for i, f in enumerate(self.facts)]
        return [f for n, _, f in sorted(scored, key=lambda s: s[:2], reverse=True) if n][:limit]

    def as_prompt(self, query: str = "") -> str:
        """The facts for the system prompt: all of them, or once there are more than PROMPT_FACTS, the ones the owner
        told JARVIS, those that match what they just said and the newest learnt ones."""
        facts = list(self.facts)
        if not facts:
            return "You don't know anything about the user yet."
        more = []
        if len(facts) > PROMPT_FACTS:
            told = [f for f in facts if not f.get("source")][-(PROMPT_FACTS * 3 // 5):]
            picked = {f["id"] for f in told} | {f["id"] for f in self.search(query, 10)}
            for f in reversed(facts):
                if len(picked) >= PROMPT_FACTS:
                    break
                picked.add(f["id"])
            hidden = len(facts) - len(picked)
            facts = [f for f in facts if f["id"] in picked]
            more = [f"- (and {hidden} more saved facts: search_past_conversations searches them)"]
        return "\n".join([f"- #{f['id']}{' (learnt)' if f.get('source') else ''} {f['text']}" for f in facts] + more)


class History:
    """The last few spoken/typed exchanges, so JARVIS keeps context across restarts."""

    def __init__(self, path=HISTORY_FILE, keep: int = 40):
        self.path = path
        self.keep = keep
        self.lock = threading.Lock()
        self.items: list[dict] = read_json(path, [])

    def add(self, role: str, text: str):
        with self.lock:
            self.items.append({"role": role, "content": text, "t": _dt.datetime.now().isoformat(timespec="seconds")})
            self.items = self.items[-self.keep:]
            write_json(self.path, self.items)

    def recent(self, n: int = 16) -> list[dict]:
        items = self.items[-n:]
        while items and items[0]["role"] != "user":  # always start on a user turn
            items = items[1:]
        return [{"role": i["role"], "content": i["content"]} for i in items]

    def clear(self):
        with self.lock:
            self.items = []
            write_json(self.path, [])
