# JARVIS Task Observer (adapted from Task Observer, "One Skill to Rule Them All")

JARVIS notices where it falls short while it works: when the owner corrects it, says the same thing again, a tool
fails, no model answers, a request runs out of steps or takes too long. It logs each one with its evidence, on this
laptop only. On request ("review your observations", "what have you noticed?"), it groups them and proposes small,
evidenced improvements. Nothing changes until the owner approves; changes JARVIS can't make itself (code) go into a
report the owner can hand to Claude Code.

## Attribution (CC BY 4.0)

Adapted from **Task Observer — One Skill to Rule Them All** by Eoghan Henn and contributors
(rebelytics.com), github.com/rebelytics/one-skill-to-rule-them-all, version 3.13.0, commit 48a5ee9.
Copyright (c) 2026 Eoghan Henn / rebelytics.com. Licensed under the Creative Commons Attribution 4.0 International
licence (see `LICENSE`, copied unchanged): https://creativecommons.org/licenses/by/4.0/
The original is provided as-is, without warranties; see the licence's disclaimer.

## What was changed

The original is a Claude Code / Cowork meta-skill (a 40 KB `SKILL.md`, about 700 KB of references and bash scripts)
that watches agent work sessions and improves the agent's skill files. JARVIS is a voice assistant with no skill
files to edit in that way, so the method was carried over and the machinery rewritten:

- **Kept**: improvement comes from friction noticed during real work; every observation is logged with its source
  and evidence; corrections, failures, repeated workflows and judgement calls are the signals; a review turns
  patterns into small changes, each with its evidence and a written reason; nothing changes until the owner
  approves; repeating work becomes a candidate for a new skill (here: a JARVIS automation); a mistake made a second
  time needs a barrier, not a louder rule; unused things are candidates for removal.
- **Changed**: observations are logged by JARVIS's own code (task_observer.py), not by the model following a
  session-start protocol; the log is one local file (`data/observations.jsonl`) instead of a folder of Markdown files;
  the review is spoken and short; approved changes JARVIS can make itself (routines, watchers, learnt skills, memory
  facts, settings) go through its normal tools, and code changes go into `data/observer_report.md`.
- **Left out**: the session-start protocol, workspace anchoring, the bash scripts, evals, migration, the skill
  authoring guide, the starter principles and the weekly-review machinery (all specific to Claude Code skill files).
- `SKILL.md` here is new text written for JARVIS, following the original's method.
