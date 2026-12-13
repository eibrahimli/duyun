# Problems in the chosen design decisions

**Their words:**

> [ran /context]
>
> I agree with most of your suggestions, especially using hooks alongside a skill.
> I'd prefer to keep permanent rules, temporary rules and history in separate Markdown files. Each rule should have its own scope, and hooks should only show relevant rules when needed. This also gives us more control over temporary rules and when they expire.
> I'd keep git blame for cases where a referenced file is missing. It could help us understand when the instruction was written and whether the file was renamed afterwards. We can group these checks and cache the results to keep things fast.
> For security, let's compare potential secrets with values from the project's .env files in memory before saving anything. Never store, log or expose those values. I'd avoid scanning system environment variables for secrets. If the security check fails, nothing should be saved.
> I'm also concerned about relying on Git ancestry alone. A newly created branch could cause a rule to expire immediately. We should only expire rules when there's clear evidence that the merge happened after the rule was recorded. If we're unsure, keep the rule active or ask for confirmation.
> Also, let's use simple glob patterns for matching commands and paths to keep enforcement predictable.
> Let me know if you see any problems with these decisions. Keep it brief. Don't create the implementation plan or start coding yet.

**What I did:**

- I took their decisions as settled and checked each one for problems, using the docs findings from my last reply. I didn't start any helper agents this time.
- Separate files: hook context reaches Claude only after an Edit/Write has run, so path rules should come in when a file is read, and blocking needs `deny`. Rules that conflict with lines in the project's CLAUDE.md need a check across both. "Task" scope needs keywords. Compaction drops injected rules.
- `git blame`: it can't see renames on its own. I suggested using the blame date as the window for a `git log` rename search, noted the gaps (shallow clones, uncommitted moves, uncommitted plugin lines) and suggested a cache key.
- Secrets: the `.env` match has to be an extra reason to refuse, not the only one. Short `.env` values would reject harmless rules. The refusal should name the key, never the value. Saving fails closed. The check must cover every file the plugin keeps.
- Expiry: they were right about new branches. I proposed expiring only when a branch tip we saw unmerged later lands in the target branch, and keeping the rule and asking once when unsure.
- Globs: Python 3.9 has no correct `**` matcher, and commands need splitting on `&&`, `;` and `|` before matching.
- I updated my memory notes with their decisions.
- As they asked, I wrote no code and no plan.

**Files changed:** `.worklog/2026-12-13T024526Z-review-design-decisions.md` (this entry).

**Where it stands:** Waiting for them to start the implementation plan.
