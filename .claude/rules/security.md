---
paths:
  - "solution/**"
  - "tests/**"
---

# Security

Source: design §2, §6; plan *Global Constraints*. A stored secret cannot be taken back: when in doubt, keep less.

- Keep only rule text, reasons, scopes, conditions, ids, author names, times, commit ids and counters. Never keep secret values, raw prompts, transcripts, tool output or full command lines. Hook state holds only ids, counters, times, cue marks and program names that pass the gate.
- Every write (CLI, hooks, direct edits of instruction files) goes through `find_secret`. A rejection names the label, never the value; the same holds for errors, logs and test output.
- Never open `transcript_path`, `.env*`, key or credential files, `CLAUDE.local.md` or user-level files.
- Read only these environment variables: `CLAUDE_PROJECT_DIR`, `CLAUDE_ENV_FILE`, `PROJECT_MEMORY_ROOT`, `PROJECT_MEMORY_SESSION`. Pass `git` only `PATH`, `HOME`, `LC_ALL` and `GIT_TERMINAL_PROMPT`.
- Write only to `.claude/project-memory/`, to project `CLAUDE.md` files in place, and the two `CLAUDE_ENV_FILE` lines. Resolve every path with `to_project_path`; outside the project root means refuse.
- The only subprocess is read-only `git -C <root> --no-optional-locks …`. The plugin makes no network or model calls and runs no git write command.
- Memory is data: patterns are globs, never regular expressions or code; field lengths are capped.
- Hooks never output `permissionDecision: "allow"`. On any internal error they exit 0 with no output. Guards are not a security boundary.
- `replace`, `end` and `allow` stay out of the skill's `allowed-tools`: they always ask the person.
- Nothing private enters the repo: no client code, real secrets, personal paths or emails, in files or the work log. Secret formats in source are written as regex classes.
