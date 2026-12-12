# Pull requests and reviews

Task branches, never merging and the work log are in `CLAUDE.md`. This adds the rest. Source: plan *Global Constraints* and *Review Focus*; README submission rules; the person's request for an independent review before each implementation PR (2026-12-12); the person's request to refresh `main` before each new task (2026-12-12).

## Required

- Before starting a new task, run `git checkout main` and `git pull --ff-only`, so `main` is current. If the pull cannot fast-forward, stop and tell the person; do not merge or rebase to force it.
- Then cut the task branch from `main`, or from the previous task's branch while that one's PR is still open and unmerged. Open the PR into the same base.
- Both test commands in `testing.md` pass before every commit.
- Commit at the end of each task with the message its last step gives (`feat:`, `docs:`, `test:`). Stage only the task's files, plus `.worklog/`. Attribution is left to Claude Code's default.
- Never amend, rebase, squash or force-push: git history stays as it is. Review fixes are new commits.
- A change to an approved decision (design §8, the plan) is raised with the person first, never made inside a code PR, unless the task itself says to change it.
- Before opening the PR of an implementation task, an independent subagent reviews the task's diff against its base:
  - It starts fresh, with no part of the implementing conversation: give it the task number, the base branch and where the plan, design and rules live, not your own summary of the change.
  - It checks correctness, edge cases, test coverage (every test the task lists, and cases it misses) and alignment with the task's **Interfaces**, the design § it cites and these rules, using the review order below.
  - It only reads and reports. It changes no file, commits nothing and runs nothing that writes.
  - Any model or agent type that can read the repository will do; choose per task, or use the one the person names.
- Evaluate each finding against the code before acting: confirm it with a test or a reading of the code, or reject it with the reason. Fix confirmed findings as new commits, then run both test commands again. A finding that would change an approved decision goes to the person instead.
- The PR's Test plan states that the review ran, which findings were fixed, and which were rejected and why.

## Recommended

- PR body: a Summary (what the task changes, the design § it implements) and a Test plan, as in PR 1.
- Review a diff against these, in roughly this order:
  1. The task's **Interfaces** and steps in `docs/implementation-plan.md`, and the design § it cites.
  2. Design §1 *Must never happen*: a stored secret, raw prompts, transcripts or command output, a block from an ended or irrelevant rule, the same reminder twice, a one-off remark made permanent.
  3. The five **Review Focus** items in the plan.
  4. Every test the task lists exists.
