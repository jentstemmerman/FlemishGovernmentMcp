---
name: git
description: Delegate Git operations to the project's custom git subagent.
---

When this skill is invoked, the orchestrating Codex session should start the
custom agent type `git` from `.codex/agents/git.toml` and forward the user's
request plus the target branch, paths, remote, and authorized operation when
relevant.

The delegated `git` agent performs the requested Git operation directly. It
must not spawn another git agent or delegate this skill again. It should report
the resulting repository state and any blockers.

If the orchestrating session cannot start the custom type, report that blocker.
