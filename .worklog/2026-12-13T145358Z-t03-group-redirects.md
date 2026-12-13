# T03: redirects after a group

## Their words

One last thing. Grouped commands like (echo hello) >out and { echo hello; } >>out still lose their redirect targets

## What I did

- Confirmed the bug: the parser read the redirects after `)` or `}` but dropped them.
- Wrote a failing test, then made every command inside the group carry the group's redirects after its own. Commands in a substitution inside the group don't get them, because their output goes into the substitution.
- The test also showed that `{ …; } 2>err` gave None, because a file descriptor number after a group was refused before it could be read as part of the redirect. I moved that check after the descriptor test.
- `dev/test`: 181 tests pass on 3.9.6 and 3.14.5. `./check`: only the expected README FAIL. Pushed and updated the PR #5 description.

## Files changed

- `solution/lib/nsit/globs.py`
- `tests/test_globs.py`
- `.worklog/` (this entry)

## Where it stands

Waiting for them: PR #5 is ready for review and merge.
