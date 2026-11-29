# JARVIS Setup (adapted from Claude Code Setup)

Looks at how the owner uses JARVIS and recommends the top 1-2 JARVIS automations in each category: routines,
watchers, learnt skills, skill packs, connections, background jobs and settings. Like the original, it is
**read-only**: it recommends, and the owner decides. Nothing is set up until the owner asks for it, and then JARVIS's
normal tools do it, with their usual confirmations.

## Where it comes from

Adapted from Anthropic's **Claude Code Setup** plugin (`claude-code-setup`, the `claude-automation-recommender`
skill), github.com/anthropics/claude-plugins-official, `plugins/claude-code-setup`, commit fc49e68, by Isabella He.
Licensed under the Apache License 2.0 (see `LICENSE`, copied unchanged).

## What was changed (Apache 2.0, section 4b)

The original analyses a codebase and recommends Claude Code automations. This version analyses a person's use of a
voice assistant and recommends JARVIS automations:

- `skills/jarvis-automation-recommender/SKILL.md` is a rewrite of `claude-automation-recommender/SKILL.md`: the same
  idea and shape (read-only; 1-2 recommendations per category, 3-5 when one category is asked for; a profile, then
  recommendations, then an offer to help), with Claude Code's automation types swapped for JARVIS's:

  | Claude Code | JARVIS |
  |---|---|
  | Hooks (actions on events) | Watchers ("tell me when...") and routines (scheduled reminders and tasks) |
  | Skills | Learnt skills ("learn to...": a small checked Python module the owner approves) |
  | Plugins | Skill packs (like the YouTube coach, this one and the task observer) |
  | MCP servers | Connections (Google account, phone, Telegram, JARVIS Cloud) |
  | Subagents | Background jobs (background_task) and deep think |

  Codebase analysis (`ls package.json`...) is replaced by a usage profile that JARVIS builds on the laptop from its
  own conversation archive and log (setup_advisor.py): repeated requests and when they happen, the tools used most,
  what's already set up. The report is written to be heard, not read.
- The five `references/` files (hooks patterns, MCP servers, plugins, skills, subagent templates) are about Claude
  Code and were left out; `SKILL.md` carries JARVIS's own catalogue instead.
- The example screenshot was left out.

The instructions are loaded by the `jarvis_setup` tool (setup_advisor.py), which adds the usage profile.
