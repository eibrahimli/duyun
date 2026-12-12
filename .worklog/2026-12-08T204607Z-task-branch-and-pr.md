**Their words:**

create a sperate branch and move changes there then push create a pr 

add it as a rule

**What I did:**

- I renamed the Task 1 branch `feat/project-memory` to `task/01-hook-checks`, so the Task 1 commit sits on its own branch off `main`.
- I added the rule to the plan's Global Constraints and to `CLAUDE.md`: each task gets its own branch `task/<nn>-<a-few-words>`, cut from `main` (or from the previous task's branch while that is unmerged), pushed at the end with a pull request; never merged by me. I committed it on the same branch.
- I pushed the branch and opened pull request #1 into `main`: https://github.com/eibrahimli/duyun/pull/1
- I committed this log entry and pushed it to the same branch.

**Files changed:**

- `CLAUDE.md`
- `docs/implementation-plan.md`
- `.worklog/2026-12-08T204607Z-task-branch-and-pr.md`

**Where it stands:** Done. The pull request waits for the person to review and merge.
