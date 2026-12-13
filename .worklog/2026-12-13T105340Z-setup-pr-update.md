# Setup PR: file hashes in T01, secret check before temporary files

## Their words

Update T01 to include file hashes and make sure temporary files are checked for secrets before anything is written. Keep the changes limited to these points. Run ./check and update PR #1. No further review rounds are needed for these small changes. Don’t merge or start T00 yet

## What I did

- In `docs/implementation-plan.md` I added "file hashes" to T01's list of what state may hold. Nothing else in the plan changed.
- In `.claude/rules/data-integrity.md` I added one rule: before any `.state/nsit-tmp-*` file is written, `secrets.check` must pass on every piece of text the operation adds (new rule, moved block, reason, evidence). A hit or a failed check writes nothing, not even a temporary file. I also changed the hash note to point to T01 instead of T10.
- I made two separate commits (`8547af0`, `54df191`) and ran `./check`: only the empty-plugin and README FAILs, no secrets.
- I pushed both commits to `chore/project-setup` and updated the PR #1 description. Open point 1 is marked resolved, and a follow-up section lists the two commits.
- I ran no review round, as they asked. I didn't merge or start T00. This entry goes to the same branch in its own commit.

## Files changed

- docs/implementation-plan.md (T01 State line)
- .claude/rules/data-integrity.md
- .worklog/2026-12-13T105340Z-setup-pr-update.md

## Where it stands

Waiting for them to review and merge PR #1. Three open points remain in the description: readers taking a shared lock, the process-crash safety target, and the extra T00 validate step.
