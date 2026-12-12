# Store concerns: symlinks, edits during a save, appends

**Their words:**

> I agree with keeping history append-only. For IDs, stick to the prefixes and length defined in our plan while supporting the existing design example.
>
> Before we merge, please review three concerns. Could a symlinked .state folder cause us to overwrite the project's .gitignore? Could we lose a manual edit made while preparing a save? Can Store.append introduce duplicate IDs into active memory files?
>
> Check each concern against the implementation, add regression tests for confirmed issues and fix them. Run both test suites again, update the Task 2 checklist and PR, and wait for my review.

**What I did:**

- I reproduced all three concerns in a scratch script (session scratchpad, not the repo). All three were real: with `.state` linked to the project root, the store replaced the root `.gitignore` with `*`; a hand edit made during the temp-file `fsync` was overwritten; `append("permanent", …)` with an existing id left `permanent.md` with a duplicate-id problem.
- I added regression tests for each, plus one for the id shape, and saw them fail.
- Fixes in `store.py`: no symbolic link below the project root is followed (memory folder, `.state`, `.state/.gitignore`, `.lock`, memory files); the file is read again just before `os.replace`, and a change raises `ConcurrentEdit`, which keeps the hand edit; `append` accepts only `history`; ids must be a `d`/`t`/`l`/`g`/`e` prefix plus 4 characters, with any digit allowed so `t-9m4d` still parses.
- Both test commands pass (44 tests on 3.14.5 and 3.9.6). `./check` fails only on the README (Task 16). The scratch script now shows all three fixed.
- I ticked the Task 2 steps in `docs/implementation-plan.md` with a short note of the agreed behaviour, committed the fix and the plan update as two new commits, pushed, and updated the PR 4 description. I did not run a second subagent review on these commits, and the PR says so.

**Files changed:**

- `solution/lib/project_memory/store.py`
- `tests/test_store.py`
- `docs/implementation-plan.md`
- `.worklog/2026-12-12T014926Z-store-concerns-fixes.md`

**Where it stands:** waiting for them to review PR 4; nothing merged.
