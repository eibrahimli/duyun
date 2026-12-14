# T12: plan wording for .env metadata in PreToolUse

## Their words

Yes, update the plan to clarify that it checks .env file names and metadata without reading their contents. Keep the existing exceptions. I'm fine with the remaining limitations

## What I did

- I updated the "Errors and speed" line in the plan's Global constraints. PreToolUse now reads no `.env` *contents*, with the same two exceptions as before: checking an edit to an instruction file, and rechecking expiry before a block. It may list `.env` files and check their names and metadata (size, times, inode) without opening them, to see whether one is new or changed since the last secret scan.
- No other line in the plan needed a change. I checked every `.env` mention.
- I didn't change code. The remaining limitations stay as they are, as they agreed.
- I committed, ran `./check` and pushed to PR #14.

## Files changed

- `docs/implementation-plan.md`
- `.worklog/2026-12-14T161612Z-t12-plan-env-metadata.md`

## Where it stands

Done and pushed to PR #14, waiting for their review and merge.
