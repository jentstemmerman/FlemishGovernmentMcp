---
name: reviewer
description: Explicitly delegate a request to the project's custom reviewer subagent.
---

When this skill is invoked, the orchestrating Codex session should start the
custom agent type `reviewer` from `.codex/agents/reviewer.toml` and forward the
user's request plus relevant project context, constraints, files, and
acceptance criteria.

The delegated `reviewer` agent performs the review directly. It must not spawn
another reviewer or delegate this skill again. It should report findings,
verification gaps, and blockers.

If the orchestrating session cannot start the custom type, report that blocker.
