## Their words

What if I'm working in two Claude sessions on the same project and I ask one to skip tests just for today? Could that affect the other session?

Also, how does the plugin behave when a project has lots of global and temporary rules? Can you try both and see if anything goes wrong?

## What I did

**Two sessions.** I ran real headless Claude Code sessions (Sonnet, `--plugin-dir solution`) in a throwaway project whose `npm test` script only echoes. Session A was kept alive while session B ran `npm test`.

- **Run 1** ("skip the tests just for today"): Claude decided it was a one-off and recorded nothing, so session B ran the tests normally.
- **Run 2** ("from now on… just for today"): the Skill call was refused because headless mode allowed only Bash. Claude then wrote the rule into Claude Code's own auto-memory under `~/.claude/projects/<scratch project>/memory/` (2 files). I deleted that scratch-project memory folder because my test created it.
- **Run 3**, with Skill allowed:
  - Claude ran `nsit similar` and then `nsit add` with `until: date 2026-12-14`, a project-wide rule.
  - In session B, the prompt hook delivered the rule and Claude did not run `npm test`.
  - So yes, the other session is affected. It would also reach teammates, because `temporary.md` is committed. Only `until: session` stays in one session.
  - I left the choice between date and session for them to decide.

**Many rules.** I generated projects with 50 global and 40 temporary rules and timed the hooks on `/usr/bin/python3`.

- Normal temporary rules worked, but every check took about 450 ms, including after each git command.
- With 40 rules whose evidence was partial ("may be over"), the expiry notices filled the 8,000-character `SessionStart` limit. Claude got no status line and none of the global rules. The 22 notices cut off were still marked as shown, so they would never appear.
- Each check also took about 1.1 s.

**Fix (on the T08 branch, PR #10).**

- I wrote 2 failing tests first: notices must not crowd out the global rules, and the git call count must stay bounded (it was 92 calls for 30 rules).
- Notices now get a character budget: 1,500 at `SessionStart` and 800 after git commands. The rest becomes a count line, and only the notices actually shown are marked.
- Git work is shared across all rules in one check: one `for-each-ref --merged` per target commit, plus cached walks and lookups.
- Measured with 40 rules after the fix: 186 ms. The status line and the global rules are back, with 4 notices and a count line.
- `dev/test` passes: 545 tests on Python 3.9.6 and 3.14.5.
- I committed the fix and pushed it.

## Files changed

- solution/lib/nsit/expiry.py
- tests/test_expiry.py
- .worklog/2026-12-14T012348Z-t08-two-sessions-many-rules.md

## Where it stands

The fix is done and pushed to PR #10.

Waiting for them on one decision: "just for today" became a project-wide `date` rule. Should the skill keep that, or prefer `session`, or ask the user which one they mean?
