---
paths:
  - "solution/**"
  - "tests/test_contract.py"
---

# Performance

Source: design §3, §7; plan *Global Constraints*, Task 14.

## Plugin at runtime

- A hook with nothing to do exits after a file check. The target is 50 ms per hook.
- Keep the matchers and events of design §3, with the plan's timeouts: `SessionStart` 10 s, `SessionEnd` 2 s, all others 5 s. Do not widen them.
- Run git only at session start and before a pause or block. Cache results per session and `HEAD`. Parse instruction files once per content change (`session.cached`, keyed on mtime and size).
- One state file per session, no shared counters. Take the store lock only to write (0.5 s timeout in hooks).
- Output budget: digest at most 12 lines, at most 3 rules per delivery, nudges one line, the `Stop` follow-up once per prompt and only when nothing was recorded, no output when nothing applies. The skill body is at most 60 lines.
- Keep scans bounded: at most 20 000 files walked, 5 000 folders, and state lists capped at the sizes the plan gives.

## Tests

- `tests/test_contract.py` fails above a 150 ms median for `pre-tool-use` and prints the figure. The 50 ms target is not a test limit.
