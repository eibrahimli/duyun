# Work log: refresh main before each task

## Their words

/caveman:caveman Update our pull request rules so that before starting a new task, you switch to main and pull the latest changes using git pull --ff-only before creating the task branch. If the previous PR is still open, follow our existing branching strategy.

no need a PR , directly push changes to main branch

## What I did

- I switched from `task/02-entry-store` to `main` and ran `git pull --ff-only`. It fast-forwarded 2 commits (the merged Task 2 work).
- I edited `.claude/rules/pull-requests.md`: added a rule to run `git checkout main` and `git pull --ff-only` before each new task, stop and tell the person if it cannot fast-forward, and kept the existing "branch from the previous task's branch while its PR is open" strategy. I added the request to the file's source line.
- As the person asked, I am committing and pushing this straight to `main`, with no PR. This is a rules change, not a task branch.

## Files changed

- `.claude/rules/pull-requests.md`
- `.worklog/2026-12-12T015348Z-main-refresh-rule.md`

## Where it stands

Done once the push to `main` succeeds. No tests run: docs-only change.
