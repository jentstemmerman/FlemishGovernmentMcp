---
name: coder
description: Explicitly delegate a request to the project's custom coder subagent.
---

When this skill is invoked, the orchestrating Codex session should start the
custom agent type `coder` from `.codex/agents/coder.toml` and forward the
user's request plus relevant project context, constraints, files, and
acceptance criteria.

The delegated `coder` agent performs the implementation directly. It must not
spawn another coder or delegate this skill again. It should report changed
files, checks performed, and any remaining blockers.

If the orchestrating session cannot start the custom type, report that blocker.
