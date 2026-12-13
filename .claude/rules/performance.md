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
- Heavy work happens at `SessionStart` and is cached in state, within the kinds T01 allows (IDs, hashes, paths, counters), never rule text; later hooks reuse it.
- Git calls are few, bounded (`--max-count`, the `run_git` timeout) and batched where git allows it (`cat-file --batch-check`, `for-each-ref`, one `blame` per file). Never one call per line; per-rule calls only where the plan makes them (expiry checks).
- Folder walks skip `.git`, `node_modules` and virtualenvs, and stop at the plan's depth where it sets one (`.env`: 3). Instruction files are found at any depth, within the RF5 budget.
- T00 records the cold-start time. A PR that changes the hook path compares against it and states the result.

## Context

- A hook says nothing when nothing applies.
- Injected text is the shortest useful form: title, why, and what would satisfy the rule.
- `SKILL.md` is read into context: its body holds only what Claude needs when using it.
