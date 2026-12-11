---
name: tester
description: Explicitly delegate a request to the project's custom tester subagent.
---

When this skill is invoked, the orchestrating Codex session should start the
custom agent type `tester` from `.codex/agents/tester.toml` and forward the
user's request plus relevant project context, constraints, files, and
acceptance criteria.

The delegated `tester` agent performs the testing directly. It must not spawn
another tester or delegate this skill again. It should report test results,
evidence, verification gaps, and blockers.

If the orchestrating session cannot start the custom type, report that blocker.
