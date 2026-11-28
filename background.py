"""Background tasks: research jobs JARVIS works on while the conversation carries on.

Each job gets its own worker brain (the same AI providers, research tools only), runs on its own thread, saves a
report to the JARVIS Notes folder and tells the owner when it's done. At most MAX_JOBS run at once.
"""
from __future__ import annotations

import datetime as _dt
import logging
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from settings import notes_dir

log = logging.getLogger("jarvis")

MAX_JOBS = 3
RESEARCH_TOOLS = {"web_search", "read_webpage", "get_news", "get_weather", "deep_think"}
BRIEF = ("[Background research job: nobody is waiting on this, so be thorough. Use web_search (several searches in "
         "one turn when they're independent) and read_webpage on the best sources, cross-check facts, then write a "
         "complete, well-organised report in plain text: a short summary first, then the details, then the sources "
         "(titles and links). It will be saved as a note, not spoken.]\n")


@dataclass
class Job:
    id: int
    task: str
    started: _dt.datetime = field(default_factory=_dt.datetime.now)
    state: str = "running"      # running | done | failed | cancelled
    result: str = ""
    path: Path | None = None
    finished: _dt.datetime | None = None
    brain: object = None


class Jobs:
    def __init__(self, notify: Callable[[str], None] = lambda s: None, make_brain: Callable | None = None):
        self.notify = notify
        self.make_brain = make_brain or _worker_brain
        self.jobs: list[Job] = []
        self._next = 1
        self._lock = threading.Lock()

    def running(self) -> list[Job]:
        return [j for j in self.jobs if j.state == "running"]

    def start(self, task: str) -> str:
        task = (task or "").strip()
        if not task:
            return "What should I work on in the background?"
        with self._lock:
            if len(self.running()) >= MAX_JOBS:
                return (f"I'm already working on {MAX_JOBS} things in the background; I'll take this once one "
                        "finishes, or cancel one.")
            job = Job(self._next, task)
            self._next += 1
            self.jobs.append(job)
            del self.jobs[:-20]
        threading.Thread(target=self._run, args=(job,), name=f"job-{job.id}", daemon=True).start()
        log.info("background job #%d started", job.id)
        return f"Started background job #{job.id}. I'll tell you when it's done; carry on."

    def _run(self, job: Job):
        try:
            job.brain = self.make_brain()
            reply = job.brain.ask(BRIEF + job.task, origin="background")
            if job.state == "cancelled":
                return
            job.result = (reply or "").strip() or "(no result)"
            job.path = _save(job)
            job.state, job.finished = "done", _dt.datetime.now()
            log.info("background job #%d done (%d chars)", job.id, len(job.result))
            self.notify(f"Background job #{job.id} is done: {_title(job.task)}. "
                        f"{_first_lines(job.result)} The full report is saved in {job.path.name}.")
        except Exception as e:
            if job.state != "cancelled":
                job.state, job.finished, job.result = "failed", _dt.datetime.now(), f"{type(e).__name__}: {e}"
                log.exception("background job #%d failed", job.id)
                self.notify(f"Background job #{job.id} ({_title(job.task)}) failed: {type(e).__name__}.")

    def _pick(self, which: str) -> Job | None:
        which = (which or "").strip().lstrip("#").casefold()
        if not self.jobs:
            return None
        if which in ("", "last", "latest"):
            return self.jobs[-1]
        if which.isdigit():
            return next((j for j in self.jobs if j.id == int(which)), None)
        return next((j for j in reversed(self.jobs) if which in j.task.casefold()), None)

    def list_text(self) -> str:
        if not self.jobs:
            return "No background jobs yet."
        out = []
        for j in self.jobs[-8:]:
            when = j.started.strftime("%I:%M %p")
            out.append(f"#{j.id} {j.state} (started {when}): {_title(j.task)}")
        return "\n".join(out)

    def result(self, which: str = "") -> str:
        j = self._pick(which)
        if j is None:
            return "I don't have that background job."
        if j.state == "running":
            return f"Job #{j.id} is still running (started {j.started:%I:%M %p})."
        if j.state == "done":
            return f"Job #{j.id} report (saved at {j.path}):\n{j.result[:6000]}"
        return f"Job #{j.id} {j.state}. {j.result[:300]}"

    def cancel(self, which: str = "") -> str:
        j = self._pick(which) if which else (self.running() or [None])[-1]
        if j is None or j.state != "running":
            return "There's no running job like that."
        j.state, j.finished = "cancelled", _dt.datetime.now()
        if j.brain is not None:
            j.brain.cancelled.set()
        log.info("background job #%d cancelled", j.id)
        return f"Cancelled job #{j.id}."

    def stop(self):
        for j in self.running():
            self.cancel(str(j.id))


def _worker_brain():
    import brain
    import tools
    return brain.Brain(memory=tools.MEMORY, on_status=lambda s: None, on_tool=lambda s: None,
                       routes=brain.SHARED_ROUTES or brain.build_routes(), allowed_tools=RESEARCH_TOOLS)


def _title(task: str) -> str:
    t = re.sub(r"\s+", " ", task).strip()
    return t if len(t) <= 70 else t[:67] + "..."


def _first_lines(text: str) -> str:
    t = re.sub(r"[#*_`>]+", "", text)
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(t) <= 260 else t[:257].rsplit(" ", 1)[0] + "..."


def _save(job: Job) -> Path:
    name = re.sub(r"[^\w\- ]", "", _title(job.task))[:50].strip() or "research"
    path = notes_dir() / f"{job.started:%Y-%m-%d %H%M} {name}.md"
    path.write_text(f"# {_title(job.task)}\n\n_Background research by JARVIS, {job.started:%d %b %Y %I:%M %p}_\n\n"
                    f"{job.result}\n", encoding="utf-8")
    return path


JOBS: Jobs | None = None  # set by the app
