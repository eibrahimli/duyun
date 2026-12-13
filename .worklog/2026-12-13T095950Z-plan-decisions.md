# Plan decisions applied

## Their words

/context

Please update the implementation plan with the following decisions and corrections. Leave everything else unchanged.I agree with D1, D2, D8 and O5. For D2, make sure ID collisions are handled.For O1, verify the approval behaviour in T00 before adding a custom mechanism. For O2, exclude private instruction files, including all case variations of CLAUDE.local.md, from reading, editing and enforcement.For O3, prefer key-value input with repeated keys for lists. For O4, account for previously staged changes and successful commands within the same `&&` chain. For O6, keep name suggestions without Git history and avoid reporting installed tools like `pnpm tsc` or `yarn jest`  as missing scripts.Make sure command or keyword matches cannot override folder restrictions. Detect violations of clear written rules automatically, without waiting for user corrections. Recheck expiry before blocking.Only learn from confirmed fixes and keep lessons advisory. Similar wording shouldn't cause rules with different meanings, commands, flags, word order or path patterns to be rejected as duplicates.Check for secrets before automatic expiry or replacement moves content into history. Protect memory, state and lock files against symlinks. Include regression tests for invalid UTF-8, SHA-256 Git repositories and parallel session isolation.Add a workflow requirement to run the original `./check` after adding work log entries and before pushing.Update the relevant acceptance criteria without expanding the scope. Only update the plan and required work log entry for now. Don't start implementation, create development rules, commit or push anything yet.

## What I did

- I applied your decisions to `docs/implementation-plan.md` with 80 exact text replacements and a rewritten decisions section. The script wrote nothing unless every replacement matched exactly once, so the rest of the plan is unchanged.
- **Decisions:**
  - D1, D2, D8 and O5 are marked as decided, and T03 now handles ID collisions.
  - O1: approval stays the hook `ask` dialog, and T00 checks it in every permission mode first.
  - O2: private instruction files, `CLAUDE.local.md` in any case, are excluded from reading, editing and enforcement.
  - O3: `key: value` input, with a repeated key for each list item.
  - O4: `git add`, changes staged before the session, and `&&` chains now count.
  - O6: installed tools like `pnpm tsc` and `yarn jest` are not reported as missing scripts.
- **Corrections:**
  - folder restrictions that command and keyword matches can't override;
  - automatic enforcement of clear written rules;
  - a live expiry recheck before any block;
  - lessons only from confirmed fixes, kept advisory;
  - duplicates refused only when they match exactly;
  - a secret check before anything moves to history;
  - symlink protection for memory, state and lock files;
  - regression tests (RF6) for invalid UTF-8, SHA-256 repositories and parallel sessions;
  - the `./check` step in the working agreements.
- T11 now depends on T12, because the live recheck uses its code. T03 now depends on T04, for the history secret check.
- I listed three new questions for you as R1–R3.
- The plan is now 403 lines, and the `./check` secret patterns find nothing in it.
- As you asked, I changed only the plan and this entry: no memory notes, code, development rules, commits or pushes. No helper agents.

## Files changed

- docs/implementation-plan.md
- .worklog/2026-12-13T095950Z-plan-decisions.md
- a temporary script and backup copy of the plan in my scratch folder, outside the repo

## Where it stands

Waiting for you: the plan is updated, and R1–R3 need your answers before T00 starts.
