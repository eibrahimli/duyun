# T12: a new server/.env when state can't be saved

## Their words

What happens if a new server/.env is created and the plugin cannot save its state at the next session start? Can Claude still see the secret? Please test this and fix it if needed. I agree with the other two limitations.

## What I did

- **Unit test: a bug.** A rule was saved, `server/.env` was then created with its value, and the project state write failed at the next SessionStart. The restart reported "could not save", but a Read in `server/` still delivered the rule with the value. The cause: the visibility check compared metadata only for `.env` files the last saved scan knew about, so the old clean record still matched.
- **Real run:** I made `.state/` read-only on a throwaway project. Nothing leaked there, because delivery couldn't record what it showed either, so it stayed quiet. The leak needs the project state write to fail while the session file write works, for example a disk-full blip or a refused state value. That is the case the unit test covers.
- **Fix:** the visibility check now walks the project for `.env` names and metadata, never values. It takes about 0.4 ms on this repo and 9 ms over my whole Desktop. This also closes the earlier limitation: a Read right after a new `.env`, before any prompt, no longer shows the rule.
- **Review:** a fresh reviewer subagent read the diff. I checked its findings and fixed two of them, with failing tests first:
  - A project that couldn't be listed gave an empty fingerprint. That matched a project with no `.env` at the last scan, so the rule was shown. Now the rules are held and the check is reported as failed.
  - The fingerprint now includes ctime, so a `.env` rewritten with the same size and the same mtime is noticed.
- **Reported, not changed:**
  - A `.env` in an execute-only folder can't be listed. That gap was there before this change.
  - Each PreToolUse now walks twice, once for delivery and once for enforcement, at about 0.4 ms each.
  - The plan says PreToolUse "reads no `.env`". The walk reads names only, so the plan line may need rewording. Only they can approve a plan change.
- **Real rerun:**
  - Before the `.env` existed, the value showed.
  - Right after the `.env` was created, it didn't.
  - After a restart with unwritable state, "could not save" was reported and both Reads were clean.
  - With state writable again, the next prompt reported `DB_PASSWORD` and the rule stayed hidden.
- **Checks:** 723 tests pass on Python 3.9.6 and 3.14.5. `./check` was run before the push.

## Files changed

- `solution/lib/nsit/sweep.py`
- `tests/test_sweep.py`
- `.worklog/2026-12-14T161354Z-t12-unsaved-env-scan.md`

## Where it stands

Done and pushed to PR #14. The plan wording for PreToolUse is waiting for their decision.
