---
paths:
  - "solution/lib/**"
  - "tests/**"
---

# Data integrity

Source: design §4–§6; plan Task 2 and *Review Focus*.

- The CLI and the hooks are the only writers of `.claude/project-memory/`, and only through `store.Store`: exclusive lock, content check against what was read, temp file, `fsync`, `os.replace`. State files are also written atomically, and only when something changed. Lock order: session lock, then store lock.
- People may hand-edit memory files; they are never silently rewritten. A file with problems (conflict markers, missing `why`, duplicate ids) is not rewritten, its entries never pause or block, and one attention line names it.
- History is append-only and still accepts appends in a damaged file. Ended, replaced and revoked entries move to history; none disappears.
- Validate before saving (`validate_entry`, secret gate, duplicates). `why` is required: `not stated` when no reason was given, never invented. Every entry carries id, author, time and commit.
- Ids are random, with no counters, so entries from parallel branches merge.
- Round-trip what you did not write: unknown keys, non-ASCII text, CRLF, invalid UTF-8. A file that is rewritten is read as bytes and decoded with `surrogateescape`, then encoded the same way, so undecodable bytes survive unchanged. `errors="replace"` is only for text that is read and never written back. An in-place `CLAUDE.md` replacement changes exactly one matching line and keeps its indent, list marker and line ending; no match or several matches change nothing.
- Never end or block a rule on a guess. A `confirm` condition ends only on the person's answer; without git, `merged` stays active. A block needs the rule active, its condition unmet, the action really matching and, for a written rule, its source line unchanged. A command that cannot be parsed yields no segments.
- Runtime state is ignored JSON in `.state/`. A missing or corrupt state file means a fresh one, never an error.
