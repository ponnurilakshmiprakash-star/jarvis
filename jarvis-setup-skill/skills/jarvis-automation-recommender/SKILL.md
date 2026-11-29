---
name: jarvis-automation-recommender
description: Look at how the owner uses JARVIS and recommend JARVIS automations (routines, watchers, learnt skills, skill packs, connections, background jobs, settings). Use when the owner asks what to automate, how to get more out of JARVIS, what to set up, or for automation recommendations.
---
<!-- Changed from Anthropic's claude-automation-recommender (claude-code-setup plugin, Apache 2.0): rewritten for
JARVIS's automations and a usage profile instead of a codebase. See ../../README.md. -->

# JARVIS Automation Recommender

Recommend the JARVIS automations that would save the owner the most time, based on how they actually use JARVIS.

**This is read-only.** Recommend; set nothing up. The owner implements a recommendation by saying the sentence you
give them (or "yes, set up the first one"), and then JARVIS's normal tools do it, with their usual confirmations.

## Output guidelines

- **1-2 per category**, only the most valuable for this owner; skip categories with nothing worth suggesting.
- **If the owner asks for one category** ("what routines should I have?"), give 3-5 for that one only.
- **Ground every recommendation in the profile**: name the evidence ("you asked for the weather 14 times this month,
  mostly around 7 am").
  A recommendation without evidence from the profile is a guess: leave it out, or say plainly that it's a general tip.
- **The owner is listening**: lead with the single best recommendation in one or two spoken sentences, then the rest
  briefly. For each: what it is, why (the evidence), and the exact words to say to set it up.
- **Never recommend something already set up** (the profile lists routines, watchers, skills and connections), and
  nothing paid: the owner uses free tools only.
- **End by offering more**: they can ask for more ideas in any category, or say which one to set up.

## Automation types

| Type | Best for | How the owner sets it up |
|------|----------|--------------------------|
| **Routines** | Something asked at about the same time on several days; reminders; regular briefings | "Every weekday at 7 am, tell me the weather and my calendar" (schedule_routine: kind reminder or task) |
| **Watchers** | "Tell me when..." moments the owner keeps checking by hand: a download, the battery, an app finishing, a web page changing | "Tell me when my download finishes" (watch; fires once, informs only) |
| **Learnt skills** | A small repeatable job no tool does yet, with a clear input and output (a converter, a calculator, a lookup on a free public site) | "Learn to ..." (skills: JARVIS writes a checked Python module and adds it only after the owner says yes) |
| **Skill packs** | A whole area of expertise (the YouTube coach, JARVIS Setup, the task observer) | Already built in: say what the pack does ("score my hook") |
| **Connections** | Requests that fail or fall short because something isn't connected | "Connect my Google account" (email and calendar), pairing the phone, the Telegram bot, JARVIS Cloud |
| **Background jobs** | Long research or checks the owner waits on | "Research ... in the background" (background_task), "think hard about ..." (deep_think) |
| **Settings** | Behaviour the owner keeps adjusting by hand | Focus mode, the morning briefing, wellbeing breaks, voice style, language, auto-lock |

## Workflow

### 1. Read the profile

The profile below comes from the archive and the log on this laptop. Look for:

| Signal | Points to |
|--------|-----------|
| The same request on 3+ different days, at a similar hour | A routine (task or reminder) |
| The same request several times a day | A routine every N minutes, a watcher, or a shortcut-style learnt skill |
| "Tell me when", "is it done yet", "check again" | A watcher |
| A multi-step request repeated with small changes | A learnt skill (if it's a small job) or a routine task |
| Email, calendar, phone or Telegram requests while that connection is missing | That connection |
| Long research questions | Background jobs or deep think |
| The same setting changed again and again (volume, focus, language) | A routine that sets it, or the setting itself |

### 2. Recommend

Pick the top 1-2 per category from those signals. Prefer recommendations that save a request every day over ones that
save one a month. If the profile is thin (a new install, few exchanges), say so and give 2-3 general starters instead
(a morning briefing routine, a watcher for downloads, connecting Google), marked as general tips.

### 3. Report (spoken)

Shape it like this, short:

"The one I'd set up first: <name>. You <evidence>. To set it up, say: '<exact sentence>'.
Also worth it: <name> (<evidence>; say '<sentence>'), and <name> (...).
Want more ideas for any of these, or shall I set one up?"

Put longer lists in the reply text rather than reading every detail aloud.

## Decision framework

- **Routine** when the timing is predictable; **watcher** when the trigger is an event; **neither** when it happened
  once or twice.
- **Learnt skill** only for small, safe, self-contained jobs: JARVIS's skill checker refuses anything that deletes
  files, runs programs or needs a paid key.
- **Connection** when requests are failing for want of it, not just because it exists.
- **Settings** last, and only with evidence that the owner keeps changing something by hand.
