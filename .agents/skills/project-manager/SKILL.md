---
name: project-manager
description: Delegate substantial repository tasks to the custom project-manager agent for coordinated design, implementation, review, and testing.
---

When this skill is invoked, the orchestrating Codex session should start the
custom agent type `project-manager` from `.codex/agents/project-manager.toml`
and forward the user's request plus relevant project context, constraints,
files, and acceptance criteria.

Use it for multi-stage work that benefits from architecture, research,
implementation, review, or testing handoffs. For a small, isolated change,
the main session may work directly instead.

The delegated agent coordinates the other custom agents and must respect the
configured five-thread limit. It should return the plan, handoff results,
verification status, changed files, and blockers. It must not silently expand
scope or overwrite unrelated user changes.

If the orchestrating session cannot start the custom type, report that blocker.
