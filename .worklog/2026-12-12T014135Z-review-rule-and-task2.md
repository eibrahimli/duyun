# Review rule and Task 2

**Their words:**

> /caveman:caveman Checkout main branch and pull changes
>
> Add a rule requiring an independent subagent review before opening a PR for any implementation task. The reviewer should check correctness, edge cases, test coverage and alignment with our design without making changes. Evaluate its findings, fix confirmed issues and rerun the tests. Keep model selection flexible.
>
>
> then implement Task 2 from our plan.

**What I did:**

- I switched to `main` and pulled (fast-forward to the merge of PR 2).
- On `chore/subagent-review-rule` I added the review rule to `.claude/rules/pull-requests.md` (fresh read-only subagent, checks correctness, edge cases, test coverage and design alignment; findings confirmed or rejected; fixes as new commits; tests rerun; any model). Pushed and opened PR 3.
- On `task/02-entry-store` (from `main`) I wrote the Task 2 tests first, saw them fail with `ModuleNotFoundError`, then wrote `model.py` and `store.py`. Both test commands passed; committed `feat: add memory entry model and Markdown store`.
- A general-purpose subagent reviewed the branch read-only and reported 11 findings. It told me it wrote scratch scripts only in the session scratchpad.
- I checked each finding against the code and plan, added failing tests for 7 of them (echoed hand-written text in problems, writes that would not read back, lost header text, stray `\r`, history written with `write`, a misleading message, plain `OSError`), fixed them, and added id-shape validation. Deferred one (output encoding, Tasks 10/11) and rejected three with reasons in the PR. Both test commands pass (38 tests on 3.14.5 and 3.9.6); `./check` fails only on the README (Task 16).
- Committed the fixes as a new commit, pushed, and opened PR 4.

**Files changed:**

- `.claude/rules/pull-requests.md` (branch `chore/subagent-review-rule`)
- `solution/lib/project_memory/__init__.py`, `solution/lib/project_memory/model.py`, `solution/lib/project_memory/store.py`
- `tests/__init__.py`, `tests/helpers.py`, `tests/test_store.py`
- `.worklog/2026-12-12T014135Z-review-rule-and-task2.md`

**Where it stands:** waiting for them. PR 3 (rule) and PR 4 (Task 2) are open for their review and merge; nothing merged by me.
