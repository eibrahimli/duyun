# Permanent rules

Notes the team keeps by hand stay exactly as written.

## R-3f2a9c: Use pnpm, not npm
- why: the repo uses pnpm-lock.yaml; npm writes a second lockfile
- scope: keywords install, dependency; commands `npm *`
- forbid: commands `npm *`
- enforce: remind
- by: Jane · 2026-12-13 · commit 1a2b3c4
- refs: `package.json`

##   Keep the API handlers thin  
* why:   business logic lives in `services/`
* scope: paths `api/**`
  - a hand note, indented

```markdown
## R-ffffff: An example inside a fence is not a rule
- why: it sits in a code block
```

## Ideas for later
- maybe a lint rule, not a memory rule

## R-0b1c2d: Run `make lint` before committing
- why: CI rejects unlinted code,
  and reviewers wait for it
- scope: commands `git commit *`
- requires: `make lint`
- note: added in the retro, unknown keys stay

A closing paragraph.
