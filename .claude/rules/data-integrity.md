---
paths:
  - "solution/lib/**"
  - "tests/**"
---
# Data integrity

Memory files belong to the user. A hand edit or a git merge is as valid as an `nsit` write and must survive every operation. The plan sets the basics (lock, re-read, hash check, `os.replace`, append-only history, conflict markers, byte-identical round trips: T01, T04). These rules add what must hold when an operation is refused or interrupted. The target is a killed process (timeout, Ctrl-C, crash), not power loss.

## Guarantees

- **Refused means unchanged:** a store or CLI write runs every check before its first byte is written. When it is refused or fails, memory, history and state files are byte-identical, apart from finishing an earlier interrupted write and T01 housekeeping (purges, corrupt-state reset, temp cleanup). Tests compare hashes.
- **Interrupted means recoverable:** after a crash at any point, the next locked operation leaves every rule in exactly one place and loses no text. It never writes over a change a person made in between: then it stops, changes nothing more, and stores a notice for the next hook that can show it (T07). A rule left in two files by such a stop loads as a duplicate ID with a notice (D2); nothing is lost.
- **Hands off:** never tidy what a person wrote (derived IDs, missing fields, duplicates, odd formatting); new blocks follow the file's existing line endings.

## Suggested mechanism, for T04

- Do slow work (git, `.env`, `secrets.check`) before taking the lock. Under the lock, re-read, compare hashes and retry from the start if anything changed.
- Before any `nsit-tmp-*` file is written, `secrets.check` passes on every piece of text the operation adds (new rule, moved block, reason, evidence). A hit or a failed check writes nothing, not even a temporary file. Text copied unchanged from the current file is the user's own (T11 reports it; D6).
- Build every new file in full as `.state/nsit-tmp-*`, then record the pending write in `state.json`: rule ID, each target's path, its hash (or "absent") and its prepared file, in replace order (file hashes are allowed in state, T01).
- Replace order errs towards keeping text and towards enforcing: files that gain text first, the file that loses a block last; a D10 exception is used up in the session file before history records it.
- Re-hash each target just before replacing it. A mismatch before the first replacement means retry from the start; any failure after it is an interrupted write: keep the record and leave it to recovery. Clear the record in the same atomic `state.json` write that saves the operation's own state changes; `state.json` is never a prepared target.
- Recovery checks every remaining target before replacing any. It proceeds only if each still has the recorded hash; otherwise it drops the record first, then the prepared files.

## Pitfalls

- A re-entrant lock (one file descriptor, a depth count) avoids self-deadlock between `store` and `update_state`. Recovery, then temp cleanup, run only on the outermost acquire, never inside an operation holding its own record. Cleanup deletes only `nsit-tmp-*` files that no pending record names.
- After `flock`, check that the locked file is still the one at `.state/lock` (`fstat` against `lstat`). If `.state/` was deleted, retry.
- Recovery trusts nothing in `state.json`: targets must be the three memory files or `.state/session-*.json`, prepared files must be regular `.state/nsit-tmp-*` files, and a target that became a symlink counts as changed.
- Readers hold `flock(LOCK_SH)` on the same lock while they read the memory files and `state.json`, so they never see a write halfway. Writers hold the exclusive lock only for the write itself, so readers wait milliseconds. Under the shared lock, a pending record means a crashed write: readers use the prepared file for each target that still has the recorded hash.
- Temp files hold full copies of memory files, which may include a secret a person added by hand, so the outermost acquire at `SessionStart` runs recovery and cleanup. A new file gets normal permissions, not `mkstemp`'s 0600; an existing file keeps its mode.

## Tests

- Build CRLF and invalid-UTF-8 variants of fixtures at test time, so git and editors can't normalise them.
- Interrupt at every step: while preparing, after recording, between replacements (including a three-file `replace`), before clearing, and during recovery itself. Check each case: nothing lost and nothing duplicated, except that a hand edit in between stops recovery with a notice, where a duplicate ID (D2) is the expected result; a reader running meanwhile sees each rule once.
