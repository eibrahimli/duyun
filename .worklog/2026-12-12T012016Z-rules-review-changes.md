**Their words:**

[pasted: change request, about 10 lines: remove the hardcoded Opus 5.5 requirement from the plan and leave commit attribution to Claude Code's default; keep CLAUDE_PLUGIN_ROOT only for locating the hook launcher in Task 14 and align design, plan and security rule; keep invalid UTF-8 data intact when rewriting files; separate plugin runtime restrictions from test requirements; make PR format and review order recommendations; update PR #2 without new functionality or rewriting commits; wait for review]

**What I did:**

- I removed the `Co-Authored-By: Claude Opus 5.5` clause from the plan's Global Constraints. It now says attribution follows Claude Code's default and the person chooses the model per task. Earlier work log entries still mention the old trailer; I did not touch them.
- I changed `CLAUDE_PLUGIN_ROOT` in design §6, the plan's Global Constraints and `security.md`: it appears only in `hooks.json` to locate the hook launcher, and Python never reads it.
- For invalid UTF-8, I changed design §4, plan Review Focus 3, Task 2 and Task 7, and `data-integrity.md`. A rewrite now keeps undecodable bytes unchanged (read as bytes, `surrogateescape` both ways); `errors="replace"` is only for text never written back. I added one Task 2 test and extended the Task 7 test. I have not run any of it: there is no code yet.
- I split `security.md` and `performance.md` into runtime and repo/tests sections. In `pull-requests.md` I split "Required" from "Recommended"; the PR body format and review order are under "Recommended".
- I committed `59290a4` on top of the earlier commits, pushed without force, and rewrote the PR #2 description with `gh pr edit`, adding a "Changes after review" section. `./check` shows only the two expected FAILs.
- I did not merge and did not start Task 2.

**Files changed:**

- `docs/design.md`
- `docs/implementation-plan.md`
- `.claude/rules/security.md`
- `.claude/rules/performance.md`
- `.claude/rules/data-integrity.md`
- `.claude/rules/pull-requests.md`
- `.worklog/2026-12-12T012016Z-rules-review-changes.md`

**Where it stands:** Done. PR #2 waits for the person's review. Task 2 not started.
