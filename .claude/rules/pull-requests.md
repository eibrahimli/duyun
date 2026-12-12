# Pull requests and reviews

Task branches, never merging and the work log are in `CLAUDE.md`. This adds the rest. Source: plan *Global Constraints* and *Review Focus*; README submission rules.

**Pull requests**

- Cut a task branch from `main`, or from the previous task's branch while that one is unmerged. Open the PR into the same base.
- Commit at the end of each task with the message its last step gives (`feat:`, `docs:`, `test:`). Stage only the task's files, plus `.worklog/`.
- Never amend, rebase, squash or force-push: git history stays as it is. Review fixes are new commits.
- Open the PR only when both test commands in `testing.md` pass. Body: a Summary (what the task changes, the design § it implements) and a Test plan, as in PR 1.

**Reviews**

Check a diff in this order:

1. The task's **Interfaces** and steps in `docs/implementation-plan.md`, and the design § it cites.
2. Design §1 *Must never happen*: a stored secret, raw prompts, transcripts or command output, a block from an ended or irrelevant rule, the same reminder twice, a one-off remark made permanent.
3. The five **Review Focus** items in the plan.
4. Every test the task lists exists, and both test commands pass.

A change to an approved decision (design §8, the plan) is raised with the person first, never made inside a code PR, unless the task itself says to change it.
