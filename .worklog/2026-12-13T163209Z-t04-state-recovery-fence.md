# T04: state wipe, recovery overwrite, unclosed fence

## Their words

I found three more issues: 
Saving a rule clears the existing state, recovery can overwrite manual edits, and rules added after an unclosed Markdown fence disappear on reload. Could you fix these and add regression tests? Let’s keep the default scope global

## What I did

- **State wipe.** I found the cause: clearing the pending record used `lambda state: state.pop(...)`, which returns the record, and `update_state` treats a returned value as the new state. So every save replaced `state.json` with the record. Clearing now goes through a function that returns `None`. I searched the other `update_state` calls and found no other one with this problem.
- **Recovery overwriting edits.** Recovery checked every target once and then replaced them one by one, so an edit made between two replacements was lost. It now re-hashes each target just before replacing it, and stops with a notice if the target changed.
- **Unclosed fence.** A code fence that never closes is no longer treated as a fence. `add` and `replace` also refuse to save a rule that would not load back exactly once.
- For each one I wrote the regression test first and saw it fail. The tests are the `StateTests` class, `test_recovery_never_overwrites_an_edit_made_while_it_runs`, and three fence tests.
- The default scope stays global, as they asked. I removed that open question from the PR.
- `dev/test`: 247 tests pass on 3.9.6 and 3.14.5, with no warnings. `./check`: only the expected README FAIL. Committed as `3a974ec`, pushed, and updated the PR #6 description.

## Files changed

- `solution/lib/nsit/store.py`
- `tests/test_store.py`
- `.worklog/` (this entry)

## Where it stands

Waiting for them: PR #6 is ready to review and merge. The recovery notice is still deferred to T07.
