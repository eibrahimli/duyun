---
paths:
  - "solution/**"
  - "tests/**"
---

# Security

Source: design §2, §6; plan *Global Constraints*. A stored secret cannot be taken back: when in doubt, keep less.

## Plugin at runtime

- Keep only rule text, reasons, scopes, conditions, ids, author names, times, commit ids and counters. Never keep secret values, raw prompts, transcripts, tool output or full command lines. Hook state holds only ids, counters, times, cue marks and program names that pass the gate.
- Every write (CLI, hooks, direct edits of instruction files) goes through `find_secret`, with the project root so `.env` values are compared too. Any label means save nothing, `secret check failed` included: when the check cannot finish, nothing is saved. A rejection names the label, never the value; the same holds for errors and logs.
- Never open `transcript_path`, `.env*`, key or credential files, `CLAUDE.local.md` or user-level files. The one exception is the secret gate: it reads the project's own `.env` and `.env.*` files (not `.env.example`, `.env.sample` or `.env.template`, never through a symbolic link) to compare what is saved with their values. Those values stay in the process's memory and are never written, logged, returned or shown to Claude.
- Python reads only these environment variables: `CLAUDE_PROJECT_DIR`, `CLAUDE_ENV_FILE`, `PROJECT_MEMORY_ROOT`, `PROJECT_MEMORY_SESSION`. Pass `git` only `PATH`, `HOME`, `LC_ALL` and `GIT_TERMINAL_PROMPT`. `CLAUDE_PLUGIN_ROOT` appears only in `hooks.json`, to locate the hook launcher.
- Write only to `.claude/project-memory/`, to project `CLAUDE.md` files in place, and the two `CLAUDE_ENV_FILE` lines. Resolve every path with `to_project_path`; outside the project root means refuse.
- The only subprocess is read-only `git -C <root> --no-optional-locks …`. The plugin makes no network or model calls and runs no git write command.
- Memory is data: patterns are globs, never regular expressions or code; field lengths are capped.
- Hooks never output `permissionDecision: "allow"`. On any internal error they exit 0 with no output. Guards are not a security boundary.
- `replace`, `end` and `allow` stay out of the skill's `allowed-tools`: they always ask the person.

## Repository and tests

- Nothing private enters the repo: no client code, real secrets, personal paths or emails, in files or the work log. `./check` looks for them.
- Secret formats in source are written as regex classes; test samples are built at runtime (see `testing.md`). Errors and test output never print a secret value.
