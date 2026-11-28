"""Long-term memory (facts about the user) and recent conversation history, both kept on disk."""
from __future__ import annotations

import datetime as _dt
import threading

from settings import DATA, read_json, write_json

MEMORY_FILE = DATA / "memory.json"
HISTORY_FILE = DATA / "history.json"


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

    def add(self, text: str) -> str:
        text = " ".join(text.split())
        if not text:
            return "Nothing to remember."
        with self.lock:
            for f in self.facts:
                if f["text"].lower() == text.lower():
                    return f"Already remembered as #{f['id']}."
            fact = {"id": self.next_id, "text": text, "added": _dt.date.today().isoformat()}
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

    def as_prompt(self) -> str:
        if not self.facts:
            return "You don't know anything about the user yet."
        return "\n".join(f"- #{f['id']} {f['text']}" for f in self.facts)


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
