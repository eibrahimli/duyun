# Git workflow, reviews and work log

Loaded in every session. `docs/implementation-plan.md` is the source of truth: read the task, the Global constraints and the Review focus before starting. Only `solution/` and the root `.claude-plugin/marketplace.json` ship; `.claude/`, `docs/`, `dev/` and `tests/` are for development and stay outside `solution/`.

## One task, one branch, one PR

1. Fresh session per task. Start from the latest `origin/main`: `git switch main && git pull --ff-only`, then `git switch -c task/NN-<word>` (for example `task/00-hooks`). A task that runs alongside another (T03 with T02 or T04; T08, T10 and T11 once their dependencies are merged) gets its own worktree instead: `git fetch origin && git worktree add -b task/NN-<word> ../duyun-tNN origin/main`. A task starts only after its dependencies' PRs are merged.
2. Build only that task, within its Files list and acceptance criteria. Report anything outside it (a plan gap, a bug elsewhere) instead of fixing it in passing. Change the plan only when the user asks, or where the task's Files list includes it (T00's Verified behaviour section).
3. Verify: from T01 on, `dev/test` passes. T00 has no `dev/test`; it is verified by running the probe in real sessions, recording every checklist item in the plan's "Verified behaviour" section, `claude plugin validate dev/probe`, and checking that `dev/probe/out/` holds metadata only and is ignored, and that `tests/fixtures/hooks/*.json` are synthetic. `./check` shows no FAIL beyond the expected ones (below).
4. Commit the work locally, then review: start a fresh subagent that took no part in the work. Give it `git diff main...HEAD`, the task section, the Global constraints, Architecture, Interfaces, Review focus and Decisions, and the paths of `.claude/rules/` (subagents may not load them), and ask for findings with `file:line` and a concrete failure scenario. It reports; it doesn't edit.
5. Verify each finding against the code before acting, ideally with a failing test. Fix confirmed ones in separate commits, never by amending. Note rejected ones with the reason. Rerun step 3. If the fixes are large, review again.
6. Push the branch and open the PR on our repo only: `gh pr create --repo eibrahimli/duyun --base main`. The description lists what changed, each acceptance criterion with its test or manual evidence, review findings fixed and rejected, and open questions.
7. Never merge and never push to `main`. The user reviews and merges with a merge commit.

The user approved this flow: within a task, commit, push the task branch and open its PR without asking again. Never push to, or open a PR in, `upstream` (the starter repo, kept as a read-only reference).

## Git

- Never amend, squash, rebase or force-push. To pick up a newer `main`, `git merge origin/main`.
- Small commits, subject in the imperative, starting with the task: `T03: parse heredocs in command_parts`.
- Never commit `.env` files, `dev/probe/out/`, `.state/` or anything `./check` flags.
- The plugin's read-only git rule is about plugin code; this workflow fetches, commits and pushes as above.

## Work log

- The `<work-log>` block in `CLAUDE.md` decides what goes in an entry. Never edit that block or the `check` script.
- Name entries `.worklog/<UTC>-tNN-<word>.md` for task work (for example `…Z-t00-hooks.md`) and `.worklog/<UTC>-<word>.md` otherwise. Names stay independent of branch names.
- Commit entries on the task branch. The entry written after the PR opens goes to the same branch while the PR is open; anything left over is committed on the next branch.
- Run `./check` after adding each entry and before every push. Until T01 the empty-plugin FAIL is expected, and until T12 the README FAIL; any other FAIL, a secret above all, stops the push. Read every WARN.
