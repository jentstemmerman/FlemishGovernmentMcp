---
name: architect
description: Explicitly delegate a request to the project's custom architect subagent.
---

When this skill is invoked, the orchestrating Codex session should start the
custom agent type `architect` from `.codex/agents/architect.toml` and forward
the user's request plus relevant project context, constraints, files, and
acceptance criteria.

The delegated `architect` agent performs the design work directly. It must not
spawn another architect or delegate this skill again. It should return the
proposed architecture, tradeoffs, implementation sequence, acceptance
criteria, and verification gaps without editing repository files unless
explicitly asked.

If the orchestrating session cannot start the custom type, report that blocker.
