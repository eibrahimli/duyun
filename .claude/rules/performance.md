---
paths:
  - "solution/hooks/**"
  - "solution/lib/**"
  - "solution/skills/**"
---
# Hook performance and context

Hooks run on every prompt and tool call. The plan sets the budgets (Errors and speed, Context limits, RF5); these habits keep within them.

## Speed

- Import only what the event needs: `dispatch.py` loads handler modules lazily, and module top levels make no git calls, file walks or file reads.
- Heavy work happens at `SessionStart` and is cached in state; later hooks reuse it.
- Git calls are few, batched and bounded (`--max-count`, the `run_git` timeout). Never one call per rule or per line.
- Folder walks are bounded in depth and skip `.git`, `node_modules` and virtualenvs.
- T00 records the cold-start time. A PR that changes the hook path compares against it and states the result.

## Context

- A hook says nothing when nothing applies.
- Injected text is the shortest useful form: title, why, and what would satisfy the rule. What doesn't fit the limit is never a rule cut in half.
- `SKILL.md` is read into context: its body holds only what Claude needs when using it.
