---
paths:
  - "solution/lib/**"
  - "tests/fixtures/**"
---
# Data integrity

Memory files belong to the user. A hand edit or a git merge is as valid as an `nsit` write and must survive every operation. The plan sets the mechanics (lock, re-read, hash check, `os.replace`, append-only history, conflict markers: T01, T04); these rules cover the gaps.

## Refused means unchanged

- Every check (fields, globs, secrets, duplicates, conflict markers, duplicate IDs) runs before the first byte is written. A refused or failed operation leaves every memory, history and state file byte-identical, and tests compare hashes.
- Never tidy what a person wrote: derived IDs, missing fields, duplicates and odd formatting are handled in memory, not rewritten. Only the block concerned changes; everything else, including CRLF, the trailing newline and invalid UTF-8 bytes, comes back byte-identical.

## Interrupted writes recover

- Each file write is atomic: the temporary file goes in `.state/` (same file system, ignored by git) and `os.replace` moves it into place, so a crash leaves the old file or the new one, never half of each. Leftover temporary files are deleted under the lock.
- A move between files (`end`, `replace`, expiry) touches two files, so it is journalled. Under the lock: record the pending move in `state.json` (rule ID, source and target file names only), write the target, write the source, clear the record.
- The next locked operation finishes any pending move first. Each step checks by rule ID whether it already happened, so a rerun never appends the block twice and never drops it. While a move is pending, readers treat the rule as moved.
- The lock is `fcntl.flock`, which the OS releases when a process dies, so a crashed writer never blocks the next one.
- `state.json` is written atomically too, so a pending move survives a crash. If state is corrupt anyway (a hand edit), it is reset; a rule left in both files then loads as a duplicate ID (D2), with nothing lost. Memory files are never reset.

## Fixtures

- Build CRLF and invalid-UTF-8 variants of fixtures at test time, so git and editors can't normalise them. Test interruption by stopping a write between its steps, then checking that the next operation recovers with no loss and no duplicate.
