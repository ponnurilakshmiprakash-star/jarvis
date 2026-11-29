---
name: jarvis-task-observer-review
description: Review what JARVIS noticed while working (corrections, repeats, failures, slow or stuck requests) and propose small, evidenced improvements for the owner to approve. Use when the owner asks to review observations, what JARVIS has noticed, or how it could do better.
---
<!-- Adapted from Task Observer, "One Skill to Rule Them All", by Eoghan Henn and contributors (CC BY 4.0),
github.com/rebelytics/one-skill-to-rule-them-all. New text for JARVIS following the original's method; see README.md. -->

# Reviewing observations

Below the instructions are the open observations, grouped by pattern, with how often each happened and examples, and
the requests the owner keeps repeating. Turn them into a few small improvements the owner can approve.

## Rules

- **Evidence first.** Every proposal names what happened and how often ("you corrected the weather city three times
  this week"). No evidence, no proposal.
- **One small change per pattern.** The smallest change that would have prevented it. Not rewrites, not vague
  advice ("be more careful").
- **A reason with each.** One sentence on why this change fixes the cause, not just the symptom.
- **Second time means a barrier.** If the same mistake keeps happening, propose something that makes it impossible
  or automatic (a saved fact, a routine, a setting, a code change), not a promise to remember.
- **Repeated work is an automation.** A request the owner repeats on several days is a candidate for a routine,
  watcher or learnt skill: propose it with the exact words that set it up (as JARVIS Setup would).
- **Simplify too.** If something keeps getting in the way or is never used, propose removing or turning it off.
- **Skip noise.** One-off failures (a website down once, the internet dropping) need no change: say they were noise,
  and offer to clear them.
- **Nothing changes until the owner says yes.** Then:
  - things JARVIS can do itself, do with the normal tools: a fact to memory (remember), a routine
    (schedule_routine), a watcher (watch), a learnt skill (skills), a setting;
  - things that need a code change (a tool that keeps failing, a slow step, a wrong habit in how JARVIS works): save
    them with task_observer action "report" (text = the approved proposals with their evidence), so the owner can
    hand the report to Claude Code;
  - then mark those observations dealt with (task_observer action "resolve", ids = their numbers).

## The spoken review

Short, the owner is listening:

"I noticed <N> things. The main one: <pattern, with evidence>. I suggest <change>, because <reason>.
Also: <next pattern and change>. <Anything that was just noise.>
Shall I go ahead with any of these?"

Then wait for the owner to choose. Put long detail in the reply text, not read out word for word.
