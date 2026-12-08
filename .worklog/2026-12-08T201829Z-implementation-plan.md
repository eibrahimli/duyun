# Implementation plan

**Their words:**

> Approve design

**What I did:**

- I marked `docs/design.md` as approved and said in its decisions legend who approved what.
- I used the writing-plans skill to write `docs/implementation-plan.md`: 16 tasks, each with its files, the interfaces it creates or uses, its tests, and a commit. Task 1 is a short check of the hook behaviour the design left open. Tasks 2–14 build the plugin test-first. Task 15 runs scenarios S1–S13 three times each. Task 16 replaces the README and runs `./check`.
- I checked the plan against every section of the design and fixed what I found:
  - One line in the plan matched `./check`'s secret pattern for credentials in URLs, so I reworded it.
  - The near-duplicate rule would have rejected different rules that read alike, such as `make test` and `make lint`.
  - Without a fix, the high-entropy check would have flagged UUIDs and branch names.
  - Parallel tool calls in one session could have lost state updates, so I added a lock for each session.
  - Instruction-file imports now never follow `.env` files.
  - A failing test followed by a passing one no longer prompts a lesson; only a changed command does.
- In the plan I made two calls of my own. Work happens on branch `feat/project-memory`. Rules that tell Claude it must run something before an action are matched by the start of the command, so `make lint --fix` counts as `make lint`.
- I wrote no product code and made no commits.

**Files changed:**

- `docs/design.md`
- `docs/implementation-plan.md`
- `.worklog/2026-12-08T201829Z-implementation-plan.md`

**Where it stands:** Waiting for them. They need to review the plan and pick how it runs: a fresh helper agent per task with a review after each, or me doing every task in this session.
