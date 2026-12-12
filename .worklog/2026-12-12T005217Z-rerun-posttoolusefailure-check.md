**Their words:**

Yes, re-run it

**What I did:**

- I copied the spike plugin from the earlier session's scratchpad into this session's scratchpad, pointed `log.py` and `bin/spike-cli` at the new folder, and started with an empty log.
- I ran Task 1 Step 3 myself with a nested `claude -p` (clean environment, `--setting-sources project,local`, `Bash(false)` and `Bash(printenv:*)` allowed). Local Claude Code is 2.1.340, not the 2.1.312 the PR names.
- The new `spike.log` shows: `SessionStart`, `PreToolUse`, `PostToolUseFailure` (keys `cwd, duration_ms, effort, error, hook_event_name, is_interrupt, permission_mode, prompt_id, session_id, tool_input, tool_name, tool_use_id, transcript_path`; `error` starts with `Exit code`), `PreToolUse`, `PostToolUse` (with `tool_response`, no `PostToolUseFailure` for it), then two `Stop` lines, the second with `stop_hook_active: true`.
- I did not check the `printenv` output or the reply text beyond the final `DONE`. I changed nothing in the repo and posted nothing on GitHub.

**Files changed:**

- `.worklog/2026-12-12T005217Z-rerun-posttoolusefailure-check.md`

**Where it stands:** Done. The `PostToolUseFailure` claim in `docs/design.md` §10 holds on 2.1.340.
