---
paths:
  - "solution/**"
  - "tests/**"
  - "dev/**"
---
# Security

The plan's Global constraints on secrets, private instruction files and approvals are binding. Habits that keep them true while building:

## Sensitive data

- No real secrets, client code or personal data anywhere in the repo, commit messages or PR text. Work log privacy is set by `CLAUDE.md`.
- Fake secrets are obviously fake and assembled at test time (for example `"sk-ant-" + "x" * 24`), written to temporary folders, so no committed file matches `./check`'s patterns.
- Tests prove the plugin never puts a secret value into stdout, stderr, exceptions, deny reasons, `systemMessage`, or anything it writes to state, history or memory files: only the detector or `.env` key name. (A secret a person adds by hand stays put and is reported, T11.)
- Debug output prints metadata only, never prompts, commands, file contents or environment values, and is removed before review.
- Every code path that can fail inside a secret gate has a test that forces the error and shows the gate fails closed.

## Access restrictions

- Reuse the shared helpers: `env` for no-follow opens and git, one private-file check for instruction files, `secrets.check` before anything is saved. Never write a second version inside another module.
- Hook payloads, prompts, file contents and rule text are data: no `eval`/`exec`, no string-built shell commands, and rule text reaches a regex only through `re.escape` or the glob compiler.
