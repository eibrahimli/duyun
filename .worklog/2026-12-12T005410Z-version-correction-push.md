**Their words:**

Update the Claude Code version to 2.1.340 in the design and PR description. Commit and push the pending work log entries with the correction. Leave the merge to me.

**What I did:**

- I changed `docs/design.md` §10 from Claude Code 2.1.312 to 2.1.340 and added "hook payloads re-checked 2026-12-12". The only other 2.1.312 mention is in an earlier work log entry, which I did not touch.
- I changed the PR #1 description with `gh pr edit`: 2.1.312 became 2.1.340, nothing else. I read it back and it now says 2.1.340.
- I committed the correction together with the two earlier entries (PR review, re-run) as `0e9e571` and pushed `task/01-hook-checks`. PR #1 is still open with 4 commits.
- I did not merge. This entry is committed and pushed in a second commit.
- Only the hook payloads were re-run on 2.1.340. The skill `allowed-tools` and heredoc results (Step 4) come from the 2026-12-08 run and were not repeated.

**Files changed:**

- `docs/design.md`
- `.worklog/2026-12-12T004847Z-review-pr1-task1.md`
- `.worklog/2026-12-12T005217Z-rerun-posttoolusefailure-check.md`
- `.worklog/2026-12-12T005410Z-version-correction-push.md`

**Where it stands:** Done. PR #1 waits for the person to merge.
