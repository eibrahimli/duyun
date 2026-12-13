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
- Heavy work happens at `SessionStart` and is cached in state, within T01's list of what state may hold, never rule text; later hooks reuse it.
- Git calls are few, bounded (`--max-count`, the `run_git` timeout) and batched where git allows it (`cat-file --batch-check`, `for-each-ref`, one `blame` per file). Never one call per line; per-rule calls only where the plan makes them (expiry checks).
- Instruction files are found at any depth: in a repo with one `git ls-files -co --exclude-standard` (which also leaves out git-ignored files, private under O2), otherwise by a walk that skips `.git`, `node_modules` and virtualenvs. Other walks keep the plan's depth limits.
- Hold the store lock only for the write itself: git calls and secret checks happen before it (`data-integrity.md`).
- T00 records the cold-start time. A PR that changes the hook path compares against it and states the result.

## Context

- A hook says nothing when nothing applies.
- Injected text is the shortest useful form: title, why, and what would satisfy the rule. What doesn't fit a limit becomes a count, never a rule cut in half.
- `SKILL.md` is read into context: its body holds only what Claude needs when using it.
