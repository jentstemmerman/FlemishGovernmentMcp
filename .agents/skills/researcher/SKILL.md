---
name: researcher
description: Explicitly delegate a request to the project's custom researcher subagent.
---

When this skill is invoked, the orchestrating Codex session should start the
custom agent type `researcher` from `.codex/agents/researcher.toml` and forward
the user's request plus relevant project context, constraints, files, and
acceptance criteria.

The delegated `researcher` agent performs the investigation directly. It must
not spawn another researcher or delegate this skill again. It should return
source-backed findings, uncertainty, verification gaps, and blockers without
editing repository files unless explicitly asked.

If the orchestrating session cannot start the custom type, report that blocker.
