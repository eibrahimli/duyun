# T07: second review checked

**Their words:** none since the last entry. This entry follows the review report.

**What I did:**

- **The review:** the subagent reported 5 important findings, 8 nits and 3 that predate T07 (from T03). It told me it checked them with probe scripts in the scratchpad and edited nothing in the repo.
- **What I checked myself:** I re-ran probes in the scratchpad, not in the repo, and confirmed these:
  - A rule with 10 long `requires` gets the same deny on every retry, and no rule is listed in it.
  - A fake token in a hand-written `requires` ends up in the session file.
  - `[ -f Makefile ] || exit 0; make lint` and `exec true; make lint` count lint as done; bash itself exits 0 for the first.
  - A background or interrupted `make lint` counts as done.
  - "@api/x.ts" in a prompt doesn't deliver an `api/**` keyword rule.
  - The "applys" wording, a rule line too long to show repeats on every command, a keyword written across a line break is missed, and a list `tool_name` raises (dispatch catches it).
- **Not checked by me:** the other nits and the T03 items. I am reporting them as the reviewer described them.
- I changed nothing, as asked.

**Files changed:** none. This log entry is the only new file, and it is not committed.

**Where it stands:** waiting for the user to decide which findings to fix on PR #9.
