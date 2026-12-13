# Setup PR: second review handled, last check running

## Their words

are rules ready ?

## What I did

- The second review subagent reported serious problems, most of them in the data-integrity recovery scheme:
  - nested lock calls could clean up files still in use;
  - hashes weren't checked again before replacing;
  - the replace order could lose a block;
  - `state.json` could be both a target and the place the record is kept;
  - recovery trusted the paths stored in state;
  - readers had no fallback.
- It also found that one failing hook handler could cancel another's deny, and that the worktree steps contradicted the plan's task dependencies. I checked these against the plan and agreed with them.
- I fixed them in two separate commits, with no amending. `data-integrity.md` now states guarantees, a suggested mechanism for T04 and its pitfalls, aiming at process crashes rather than power loss. I also fixed `python.md`, `performance.md`, `testing.md`, `security.md` and `pull-requests.md`.
- `./check` showed only the two expected FAILs and no secrets.
- I started a third, narrow review subagent on the last two commits, asking for serious problems only. It is still running, and I haven't seen its findings.
- I answered that the rules aren't final until that review is done.

## Files changed

- .claude/rules/data-integrity.md, python.md, testing.md, performance.md, security.md, pull-requests.md
- .worklog/2026-12-13T105022Z-setup-rules-status.md

## Where it stands

Not finished: waiting for the third review. Then commit the work log entries, push `chore/project-setup`, open the PR and send the link.
