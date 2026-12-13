---
paths:
  - "solution/lib/**"
  - "tests/**"
---
# Data integrity

Memory files belong to the user. A hand edit or a git merge is as valid as an `nsit` write and must survive every operation. The plan sets the basics (lock, re-read, hash check, `os.replace`, append-only history, conflict markers, byte-identical round trips: T01, T04); these rules fill the gaps.

## Refused means unchanged

- A store or CLI write runs every check before its first byte is written. When it is refused or fails, memory, history and state files are byte-identical to how they were after any pending write was finished (below), and tests compare hashes. Hook bookkeeping that the plan requires on a denial, such as recording a pause, is not a refusal.
- Never tidy what a person wrote: derived IDs, missing fields, duplicates and odd formatting are handled in memory, not rewritten.

## Interrupted writes recover

- One lock per process: `env` provides a re-entrant lock (one file descriptor, a depth count) that `store` and `update_state` both use, because a second `flock` on a new descriptor in the same process blocks forever.
- Single-file write: the temporary file goes in `.state/` (created as in T01 if missing) with an `nsit-tmp-` prefix, takes the target's file mode, is `fsync`ed, then `os.replace`d into place. Cleanup under the lock deletes only `nsit-tmp-` files that no pending record names.
- Any operation that writes more than one file (`end`, `replace`, expiry, an exception used under D10) prepares first and replaces second, under the lock:
  1. Build every new file in full as an `nsit-tmp-` file. Reason, evidence and the new rule live in these files, never in state.
  2. Record the pending write in `state.json`: the operation's rule ID and, for each target, its path, its current hash and its prepared file's path. This is the one addition to what `state.json` holds, and it stays within T01's kinds.
  3. Replace each target, history first, then clear the record.
- The next locked operation finishes a pending record before anything else. For each target: if the prepared file still exists and the target's hash matches the recorded one, replace it; if the prepared file is gone, that step is done; if the target has changed since (a hand edit, conflict markers), stop: leave every target as it is, drop the record and its prepared files, and show a notice naming the rule (a rule left in both files is then a D2 duplicate). Recovery replaces whole files after a hash check, so it never parses, never appends twice and never drops a block.
- Readers that find a pending record read the prepared file in place of each target not yet replaced, so a rule never shows in two places.
- If the record itself is lost (hand-edited state reset as corrupt) halfway, a rule may sit in both files. It then loads as a duplicate ID with a notice (D2), and nothing is lost.

## Fixtures

- Build CRLF and invalid-UTF-8 variants of fixtures at test time, so git and editors can't normalise them. Test interruption by stopping between steps 2 and 3 and between the two replacements, then checking that the next operation recovers with nothing lost and nothing duplicated, and that a hand edit made in between stops the recovery.
