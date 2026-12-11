# Project agents

## Invoke an agent in VS Code

Open this project in VS Code and start a Codex chat from the project root.
Type `$` and select the skill in the composer, then add your request.

```text
$architect Design the authentication mechanism.
$researcher Investigate the Belgian government's public APIs.
$coder Implement the approved architecture.
$reviewer Review the implementation for security issues.
$tester Verify the implementation against the acceptance criteria.
$git Show the working tree status and summarize the staged changes.
$project-manager Coordinate a substantial task across design, implementation, review, and testing.
```

Each skill from `.agents/skills/` asks the main thread to spawn the matching
custom subagent, forward the request and context, wait, and relay the result.
The role instructions live in `.codex/agents/`. If the skill picker is
unavailable, ask directly in chat, for example, “Spawn the custom `architect`
subagent to design authentication, then wait for its result.” If the named
agent cannot spawn, report the blocker.

Project settings in `.codex/config.toml` apply in a trusted Codex project.
The configured limit is five open subagent threads in addition to the main
thread. If the skills or settings are missing, check project trust and
reopen the Codex session.

## Coordinate multiple agents

The primary agent owns scope, handoffs, and the final result. When delegating
a multi-stage change:

1. Run `architect` and `researcher` in parallel when their assignments are
   independent. Collect both results and resolve dependencies before coding.
2. Give `coder` the approved design, file scope, and acceptance criteria.
3. Once the changes are stable, run `reviewer` and `tester` independently
   in parallel. Give both the relevant diff and acceptance criteria.
4. Send confirmed issues to `coder`. Ask `reviewer` and `tester` to recheck
   the affected behavior after fixes, and repeat as needed.
5. Delegate requested Git operations to `git`. Coordinate commits, branch
   switches, and merges with agents working in the same checkout.

Assign distinct file ownership to agents editing in parallel. Sequence
assignments that need to modify the same files. Close finished threads when
their results have been collected and no follow-up is pending.
