# never-say-it-twice Implementation Plan

- **Goal:** a Claude Code plugin in `solution/`. It learns project rules while you work, ends them when their condition is met, brings them back only where they apply, and blocks rules that keep getting broken. It never keeps a secret.
- **Architecture:** hooks watch the session and either add context or deny actions. A `remember` skill has Claude record rules through the `nsit` CLI. A Python package (standard library only) checks, stores, matches and enforces rules. Each project's memory is three Markdown files; runtime state is JSON that git ignores.
- **Tech stack:** Python 3.9+ standard library, Claude Code hooks and skills, the git CLI (read-only).
- **Spec:** `README.md` (the six jobs, the secret rule, the hand-in) plus the decisions here. Paths are under `solution/` unless they start with `tests/`, `dev/` or `docs/`. Process: see [Working agreements](#working-agreements).

## Global constraints

- **Python:** 3.9 or later (macOS `/usr/bin/python3` is 3.9.6). Standard library only, with `from __future__ import annotations`. Use nothing removed in 3.12 or 3.13 (`distutils`, `pipes`, `cgi`, `crypt`).
- **Nothing external:** no dependencies, database, network access or model calls, so `command` hooks only.
- **Git:** read-only, always through `env.run_git` (`--no-optional-locks`, with a timeout and only the environment variables git needs), and never `fetch`. Commit IDs can be 40 or 64 characters (SHA-1 or SHA-256 repositories). Git is optional: without a repo, git features stay quiet.
- **Secrets:** nothing kept between sessions may contain a secret. A detected secret and a failed checker are told apart: a hit names only the detector or the `.env` key, a failure says the check failed. A hit saves nothing that contains the secret; a failed check saves nothing at all. Values are never logged, printed or cached.
- **No silent changes:** existing content and history are never rewritten silently. `replace`, `end` and `allow` are the only ways to replace, end or suspend a rule, and each needs the user's approval (O1).
- **Private instruction files** are excluded from reading, editing and enforcement (O2). The secret gate still checks the new text Claude is about to write into one, without opening the file (R1).
- **Blocking needs clear evidence:** the action parsed cleanly, and it is a breaking action of a rule that is still active and relevant.
- **Errors and speed:** hooks fail open (exit 0, no output), but the secret gates fail closed. Invalid UTF-8 in payloads, files or git output never crashes anything. `PreToolUse` makes no git calls and reads no `.env` contents, except when checking an edit to an instruction file or rechecking expiry before a block. It may list `.env` files and check their names and metadata (size, times, inode) to see whether one is new or changed since the last secret scan, without opening them.
- **Context limits:** 8,000 characters at `SessionStart`, 4,000 in other hooks (Claude Code's own limit is 10,000).
- **Memory files** change only through `store`, which `nsit` drives. Claude's Edit, Write and shell writes on them are denied (D8). Memory, state and lock files are never opened through symlinks.

## Architecture

### Files in the target project (D1)

```text
.claude/project-memory/      (not under .claude/rules/, which Claude Code loads automatically)
  permanent.md               rules with no end condition
  temporary.md               rules with an until: condition
  history.md                 append-only: ended, replaced and expired rules, exceptions used, with reason and evidence
  .state/                    runtime JSON, ignored by its own .gitignore ("*"); created at SessionStart
    state.json               violations, branch observations, keep flags, written-rule records, staleness cache
    session-<id>.json        rules shown (per agent), last edit, required commands done, exceptions, cues, failure signatures
    lock                     flock target for every memory and state write
```

Each rule is one block (D2). Text outside the blocks is kept exactly as written.

```markdown
## R-3f2a9c: Use pnpm, not npm
- why: the repo uses pnpm-lock.yaml; npm writes a second lockfile
- scope: keywords install, dependency; commands `npm *`
- forbid: commands `npm *`
- enforce: remind
- by: Jane · 2026-12-13 · commit 1a2b3c4
- refs: `package.json`
- until: merged `redesign` -> `main` (main at 9f8e7d6)      (temporary.md only)
```

- **`scope`** decides where a rule is shown: `global`, or any of `paths` (globs that respect folder boundaries), `commands` (globs on each parsed command) and `keywords` (words in the prompt). One match is enough, except that `paths` restricts: in a rule with `paths`, a command or keyword match counts only together with a path match (the file read or edited, the command's working folder or a path argument, or a path named in the prompt).
- **Breaking action:** either
  - an action that matches `forbid` (`paths` for Edit, Write and NotebookEdit targets, `commands` for parsed Bash commands), or
  - a command in the rule's `commands` scope while a `requires` command hasn't succeeded since the last edit (O4).
  The rule's `paths` restrict both. Only rules with a breaking action get pauses or enforcement: first `remind`, then `block`. Lessons stay `advisory`: at most one reminder (a pause) before their failed command is repeated, and they never count as violations or become blocking rules (R2).
- **Optional fields:**
  - `requires`: the commands above;
  - `source`: the instruction line the rule enforces, as `CLAUDE.md:12 #<line hash>`, with no text copied;
  - `distinct`: IDs judged different despite similar wording.
- **Instruction files:** `CLAUDE.md` (root and nested), `.claude/CLAUDE.md` and `.claude/rules/**/*.md`.
- **Private instruction files** (O2): `CLAUDE.local.md` in any letter case and at any depth, instruction files git ignores, and the user-level `~/.claude/CLAUDE.md` and `~/.claude/rules/`, all checked after resolving symlinks. The plugin never opens, edits or enforces them: scans, `adopt` and `replace` skip them. The secret gate checks only the new text in Claude's Edit, Write or NotebookEdit call (R1).

### Hook map

`hooks/hooks.json` runs `python3 -I "${CLAUDE_PLUGIN_ROOT}/hooks/dispatch.py" <Event>`.

| Event (matcher) | What it does |
|---|---|
| `SessionStart` | Reset the shown-rules record (kept on `resume`); note staged changes (O4); derive clear written rules; check expiry, including merges made between sessions; staleness; secret report; add global rules and notices, and on `resume` also queue them for the first prompt (V4) |
| `UserPromptSubmit` | Add what a `resume` queued, once (V4); spot decision or correction wording and nudge toward the skill; add rules whose keywords match |
| `PreToolUse` (`Read`) | Add rules whose paths match. They arrive with the file, before any edit |
| `PreToolUse` (`Edit\|Write\|NotebookEdit\|Bash`) | Guard memory files; check instruction-file edits for secrets; `ask` for `nsit replace\|end\|allow`; pause (D3); block (D4) after a live expiry recheck; add scope-only rules, which arrive with the result |
| `PostToolUse` (`Edit\|Write\|NotebookEdit\|Bash`) | Track the last edit (including `git add`) and required commands, also within an `&&` chain; record confirmed violations; note `nsit` writes and confirmed fixes; check expiry after git commands that move refs |
| `PostToolUseFailure` (`Bash`) | Record the failure signature |
| `Stop` | Secret report; capture backstop (at most one extra turn per prompt, D7) |
| `SessionEnd` | End this session's `session` rules; delete the session file (T08). `/clear` ends the session too (V3) |

### Interfaces (`lib/nsit/`)

```text
env      project_root(start=None) -> Path; export_root(root); run_git(root, *args, timeout=3.0) -> str | None
         repo_info(root) -> RepoInfo(is_repo, shallow, head); read_state(root, session=None) -> dict
         update_state(root, fn, session=None) -> dict   (raises Unsafe: nothing saved, .notice says why)
         prepare(root, now=None) -> str | None (notice); read_nofollow(path, limit) -> bytes | None
store    Scope(is_global, paths, commands, keywords)
         Rule(id, kind, title, why, scope, forbid, requires, enforce, by, date, commit, refs, until, source, distinct)
         load(root) -> Memory(rules, writable); add(root, rule) -> Rule; replace(root, old_id, rule) -> Rule
         end(root, rule_id, reason, by, evidence=None, keep_text=True); set_field(root, rule_id, key, value)
secrets  check(texts, root) -> Verdict(status, reasons)   status: clean | secret | failed
         find(text, root) -> list[Hit(start, end, reason)]
globs    rel_path(root, path) -> str | None; match_path(pattern, rel, fold=None) -> bool   (fold: ignore case, default on macOS/Windows)
         pattern_error(kind, pattern) -> str | None
         command_parts(cmd, cwd) -> list[Part(words, joiner, folder, needs, redirects)] | None   (None = could not parse)
         match_command(pattern, part) -> bool   (joiner: &&, ||, ;, | or None; folder: after any cd;
                                                 needs: indices of earlier parts that succeeded whenever this one runs, O4;
                                                 redirects: (operator, target) pairs, kept out of words)
similar  find(root, text, scope, limit=5) -> list[Candidate(source, text, score, labels)]
expiry   evaluate(root, rule, state) -> Outcome(status, evidence)              status: active | expired | unclear
stale    find_refs(root, memory) -> list[Ref(source, kind, name)]              kind: path | script | target
         check_refs(root, refs) -> list[Finding(ref, status, suggestion, commit)]   status: renamed | deleted | missing
enforce  derive_written(root) -> list[Rule]   (clear prohibitions; source FILE:LINE #hash, no copied text)
hooks    capture, deliver, enforce, expiry, stale and sweep each define the handlers they need:
         on_session_start | on_prompt | on_pre_tool | on_post_tool | on_failure | on_stop | on_session_end
         (payload: dict, root: Path) -> dict | None; dispatch merges results (deny > ask > context, joined within the limit)
cli      nsit add [--distinct ID] | adopt ID|FILE:LINE | replace ID|FILE:LINE    (stdin as below)
         nsit end ID --reason T | allow ID | breach ID | keep ID | list | similar T | --version
         stdin: `key: value` lines, one list item per repeated key (O3); JSON with the same keys also works (not sent by the skill, V2). Keys: title,
         why, by, global, path, command, keyword, forbid_path, forbid_command, requires, ref, until, enforce (advisory only)
         exit 0 done · 1 refused (the message says why) · 2 usage error
```

### Job coverage

| Job | How | Tasks |
|---|---|---|
| 1 Remember what was agreed, and why | Decision wording nudges the skill; `nsit add` records why, who (D5), date and commit; `scope` brings the rule back | T05–T07 |
| 2 Know when a rule stops applying | `until:` (merge, file, date, session) ends only on clear commit-ID evidence; stale paths, scripts and targets are flagged | T08, T10 |
| 3 Apply a rule only where it belongs | Scope kinds, with `paths` as a hard restriction; shown-rules record per session and per agent; pause only for breaking actions (D3) | T03, T07 |
| 4 Learn from what went wrong | A confirmed fix prompts an advisory lesson scoped to that command | T06 |
| 5 Keep the instructions clean | Similarity check labels scope, meaning and values; replace instead of add; no copied text | T05, T10 |
| 6 Stop a rule being broken again | Clear written rules are enforced automatically, others adopted; block the next attempt after one confirmed violation; one approved exception | T09 |
| Never keep a secret | Check every write and every instruction-file edit; report without rewriting | T02, T09, T11 |

## Review focus (each item has a test in its task)

1. **RF1 Damaged memory files:** edited by hand or merged by git, with CRLF line endings, missing fields, duplicate IDs or conflict markers. Never crash, and never write over a file with conflict markers. Test in T04.
2. **RF2 Same path, different spelling:** spaces, a symlinked project folder, relative vs absolute, a leading `./`. The same rule must match. Test in T03.
3. **RF3 Pasted logs or code in a prompt:** no cue from fenced code or long pasted blocks, and at most one nudge per prompt. Test in T06.
4. **RF4 Awkward rule text:** newlines, a leading `#`, backticks or the heredoc delimiter still store as one well-formed block. Test in T05.
5. **RF5 Large repos:** `SessionStart` under 1 s on 10k files and 5k commits (folder walks and `git log` bounded, results cached). Test in T10.
6. **RF6 Odd input and parallel use:** invalid UTF-8 (payloads, stdin, memory files, `.env`, git output), SHA-256 repositories (64-character IDs), and two sessions at once in one project. Never crash, and never mix sessions. Tests in T01, T02, T04, T05 and T07–T10.

## Verified behaviour

Checked in T00 on 2026-12-13 with Claude Code 2.1.346 on macOS, through `dev/probe/run` on a throwaway project: headless runs (`-p`, `stream-json` with hook events) and interactive runs driven through a terminal. **Flag** marks a difference from what the plan assumed; Decisions V1–V6 settle them.

- **Loading and environment**
  - Confirmed: only `nsit-probe` loads (plus Claude Code's built-in `cc-plugin-*` plugins), its `SessionStart` `systemMessage` shows, and `solution/` doesn't load.
  - Confirmed: hooks get `CLAUDE_PLUGIN_ROOT`, `CLAUDE_PLUGIN_DATA` and `CLAUDE_PROJECT_DIR` (equal to the payload's `cwd`); `CLAUDE_ENV_FILE` only at `SessionStart`. `bin/` is on the Bash `PATH`, and plugin variables are not set in Bash.
  - **Flag (T01, V1):** `CLAUDE_PROJECT_DIR` is not set in Bash either, so `nsit` run by Claude always finds the root through the fallbacks (memory folder, git top level, current folder).
  - Confirmed in T01 (headless, Haiku): a variable a `SessionStart` hook exports through `CLAUDE_ENV_FILE` (`export NAME='…'`, a path with a space) is set in Claude's Bash, after a `cd` and in a subagent's Bash.
  - Confirmed: `allowed-tools: Bash(nsit add *)` runs `nsit add … <<'EOF'` without a prompt; `nsit list` and `nsit end` still need approval.
  - **Flag (T12, V6):** `claude plugin validate` warns that claude.ai refuses plugins with files in `bin/`. Claude Code and marketplace installs load them; only a claude.ai directory submission is affected.
- **Context and decisions**
  - Confirmed for Read, Edit, Write and Bash (the tools tested): `PreToolUse` `additionalContext` reaches Claude with the tool result. It is recorded before the result and read on the next model call, after the tool ran. Read context therefore arrives before any edit; Edit, Write and Bash context only after.
  - Confirmed: `deny` reasons reach Claude as the tool error `PreToolUse:<Tool> hook error: <reason>`, for Bash and Write.
  - Confirmed (O1), tested on Bash: a hook `ask` shows "Do you want to proceed?" with the reason and `[plugin:<name>]` in all six modes: default (named `manual` in the CLI, `default` in payloads), acceptEdits, plan, auto, dontAsk and bypassPermissions. Esc leaves the action undone. In headless `-p` runs an `ask` is denied automatically with its reason, even in bypassPermissions and with an allow rule. Nothing custom is needed.
- **Session events**
  - Confirmed: plain stdout and JSON `additionalContext` from `SessionStart` and `UserPromptSubmit` both reach Claude, also from two hooks on one event.
  - Confirmed: `compact` fires after `PreCompact` (`trigger: manual`), and its context is added after the compact boundary. `clear` fires and its context arrives. `resume` keeps the `session_id`.
  - **Flag (T07, T08, V3):** `/clear` ends the session (`SessionEnd`, `reason: clear`) and starts one with a **new** `session_id`. Shown-rules records reset as intended, but `session` rules would end at `/clear`.
  - **Flag (T07, T08, T10, V4):** context from `SessionStart` on `resume` is not reliable. Claude saw it in 2 of 3 resumed sessions; in the third (resumed 4 times, headless and interactive) it never arrived and the transcript holds no trace of it. Notices meant for a resumed session need a second route, such as the first `UserPromptSubmit`.
  - `SessionEnd` reasons seen: `prompt_input_exit`, `clear`, `other` (headless).
- **Tool results and Stop**
  - Confirmed: `PostToolUse` fires when Read, Edit, Write, NotebookEdit or Bash succeeds. The Bash `tool_response` has `stdout`, `stderr`, `interrupted`, `isImage` and `noOutputExpected`, and no exit code.
  - Confirmed: a non-zero Bash exit fires only `PostToolUseFailure`, with `error` starting `Exit code N` (seen 1 and 3) and `is_interrupt: false`.
  - A tool call refused by input validation (NotebookEdit on a file not yet read) fires no hook at all.
  - Confirmed: a `Stop` block continues the turn once; the next `Stop` has `stop_hook_active: true`. **Flag (T06, V5):** the user sees "Stop hook reported a problem" and a "stop hook problem" status, so the backstop reason must read well to a person.
- **Heredoc input (O3)**
  - Confirmed: a `key: value` payload with repeated keys, quotes, backticks, `$()` and non-ASCII text, piped through a quoted heredoc, reaches stdin byte for byte (SHA-256 match, heredoc adds the final newline). `PreToolUse` sees the whole command (same length).
  - **Flag (T05, T06, V2):** a JSON payload arrives byte for byte when it runs, but Claude Code's own Bash check stops it ("Contains brace with quote character (expansion obfuscation)"), even under `allowed-tools: Bash(nsit add *)`. Through the skill, only `key: value` input runs without a prompt.
- **Other**
  - Confirmed: subagent tool calls carry `agent_id` and `agent_type` (`SubagentStop` adds `agent_transcript_path`); the main agent's calls have neither. `SubagentStop` had an empty `agent_type` in 2 of 3 calls.
  - Tool names: `Read`, `Edit`, `Write`, `NotebookEdit` (input `notebook_path`, `cell_id`, `new_source`; a deferred tool Claude loads through `ToolSearch`), `Bash`, `Agent` (subagents), `ToolSearch`. Matchers `Read` and `Edit|Write|NotebookEdit|Bash` match as intended.
  - Payload keys: `session_id`, `transcript_path`, `cwd` and `hook_event_name` everywhere. `permission_mode` on tool events, `UserPromptSubmit`, `Stop` and `SubagentStop`, never on `SessionStart` or `SessionEnd`. `prompt_id` (usable for "once per prompt", D7) on all of those plus `SessionEnd`, `PreCompact` and `SessionStart` from `compact`, but not on `SessionStart` from `startup`, `resume` or `clear`. Other keys come and go (`scratchpad_dir`, `model`, `effort`), so handlers read only what they need. Synthetic examples are in `tests/fixtures/hooks/`.
  - Cold start, timed from outside over 25 runs of the probe with a fixture (start the interpreter, read stdin, log, reply): median 49 ms on `/usr/bin/python3` 3.9.6, against 26 ms for a bare `python3 -I -c pass`; 20 ms on Homebrew `python3` 3.14. In sessions, where `python3` was 3.14, Claude Code took a median 28 ms per hook (p90 41 ms, max 55 ms, 152 calls, from its `hook_started` and `hook_response` events). On 3.9 expect about 30 ms more per hook. Hooks on one event start together.
  - Confirmed: a crashing hook (uncaught exception, exit 1) blocks nothing, and Claude isn't told. Exit code 2 was not tested.

## Tasks

T03 can run alongside T02 and T04. T08, T10 and T11 can run in any order once their dependencies are done.

### T00 Check how Claude Code hooks really behave
Deps: none · Files: `dev/probe/` (plugin `nsit-probe`, `run` script), `tests/fixtures/hooks/*.json`, this plan
- `dev/probe/run <project>` starts Claude the way `./try-plugin` does, but loads the probe with `--plugin-dir` (`try-plugin` always loads `solution/`).
- The probe logs only metadata, to `dev/probe/out/` (gitignored): event, key names, value types and lengths, `source`/`tool_name`/`permission_mode`, booleans. It never logs prompts, commands, file contents, paths or environment values. Fixtures are synthetic.
- Confirm or flag each point before T01, then add a "Verified behaviour" section to this plan.
- [x] **Loading and environment:**
  - Only the probe loads: its `SessionStart` message shows, and `solution/` doesn't load.
  - Hooks get `${CLAUDE_PLUGIN_ROOT}` and `CLAUDE_PROJECT_DIR`. `bin/` is on the Bash `PATH`, but plugin variables are not set in Bash; record whether `CLAUDE_PROJECT_DIR` is.
  - `allowed-tools: Bash(nsit add *)` skips the prompt for that subcommand only, also when the command carries a heredoc.
- [x] **Context and decisions:**
  - `additionalContext` arrives with the Read result, but for Edit, Write and Bash only after the tool has run.
  - `deny` reasons reach Claude.
  - Record in which permission modes a hook `ask` shows a dialog (default, acceptEdits, plan, bypass, auto). Approval relies on it, and nothing custom is added unless a mode skips it (O1).
- [x] **Session events:**
  - Both plain stdout and JSON `additionalContext` from `SessionStart` and `UserPromptSubmit` reach Claude.
  - The `compact` and `clear` sources fire. Record whether `resume` keeps the `session_id`.
- [x] **Tool results and Stop:**
  - `PostToolUse` fires when Edit, Write or Bash succeeds.
  - `PostToolUseFailure` fires on a non-zero Bash exit, with an `error` that starts `Exit code N`.
  - A `Stop` block continues the turn once (`stop_hook_active`).
- [x] **Heredoc input (O3):** `key: value` payloads (with repeated keys) and JSON payloads that Claude pipes through a quoted heredoc reach stdin byte for byte (SHA-256 match), even with quotes, backticks, `$()` and non-ASCII text. `PreToolUse` sees the whole command (compared by length only).
- [x] **Other:** subagent calls carry `agent_id`. Exact tool names are listed. Cold-start hook time is measured. A crashing hook blocks nothing.

### T01 Plugin skeleton, test runner and environment
Deps: T00 · Files: `.claude-plugin/plugin.json`, `../.claude-plugin/marketplace.json`, `hooks/hooks.json`, `hooks/dispatch.py`, `bin/nsit`, `skills/remember/SKILL.md` (stub), `lib/nsit/__init__.py`, `lib/nsit/env.py`, `dev/test`, `tests/test_dispatch.py`, `tests/test_env.py`
- Set the manifest owner (`eibrahimli`) and description.
- `dispatch.py` puts `lib/` on `sys.path`, routes events to handlers, merges their results, and turns any exception into exit 0.
- `dev/test` runs `unittest` on `/usr/bin/python3` and on the newest `python3`.
- **Root:** hooks use `CLAUDE_PROJECT_DIR`. The CLI uses `CLAUDE_PROJECT_DIR` if set, else `NSIT_PROJECT_ROOT`, else the nearest folder above that holds `.claude/project-memory/`, else the git top level, else the current folder. Claude's Bash doesn't set `CLAUDE_PROJECT_DIR` (V1), so `SessionStart` exports `NSIT_PROJECT_ROOT` through `CLAUDE_ENV_FILE`: the CLI then uses the hooks' root, also in a project nested inside another project with its own memory folder. The memory folder, which `SessionStart` creates together with `.state/`, is the fallback when `nsit` runs outside Claude.
- **Git:** `run_git` detects folders that aren't repos, and shallow clones. Git gets only the variables it needs to find itself and the user's config (`PATH`, `HOME`, `XDG_CONFIG_HOME`, `GIT_CONFIG_GLOBAL`, `GIT_CONFIG_SYSTEM`, `GIT_CONFIG_NOSYSTEM`, `GIT_CEILING_DIRECTORIES`), so `GIT_DIR` and the like can't redirect it.
- **State:** `.state/` is created together with its `.gitignore`. State holds only IDs, commit IDs, branch names, paths, counters, booleans, globs, failure signatures, file hashes and source references with line hashes. Any other text is refused.
- **Writes:** `update_state` writes atomically (`os.replace`) while holding `fcntl.flock` on `.state/lock`, and raises `env.Unsafe` when it can't save safely (a symlinked or unreadable state path), writing nothing. Corrupt files are reset. Session files older than 7 days are removed; deleting a session's file at its `SessionEnd` is T08's.
- **Symlinks:** memory, state and lock files are opened with no-follow, and the memory folder and `.state/` must be real folders inside the project. Otherwise nothing is read or written, and a notice says why.
- [ ] `claude plugin validate solution` passes, also from a path that contains a space.
- [ ] Every hook fires without errors in a try-plugin session. Claude can run `nsit --version` as a plain command.
- [ ] Tests pass on both interpreters. A handler that raises, or a payload that isn't valid UTF-8, gives exit 0 and no output (RF6).
- [ ] Two processes writing at once never corrupt the state, and corrupt JSON recovers. Two sessions in one project never read each other's session file (RF6).
- [ ] From a subfolder, in a monorepo whose project is a subfolder of the repo, and in a project nested inside another project with its own memory folder, the CLI (with `CLAUDE_PROJECT_DIR` unset and `CLAUDE_ENV_FILE` sourced, as in Claude's Bash) and the hooks find the same root.
- [ ] `git check-ignore` confirms `.state/` is ignored. Free text is refused. No call creates `.git/index.lock`. Outside a repo, every function returns cleanly, and in a SHA-256 repository `repo_info` gives 64-character IDs (RF6).
- [ ] A symlinked `state.json`, lock file or `.state/` folder is neither read nor written, and its target stays untouched; `update_state` raises instead of reporting success. Git ignores `GIT_DIR` and other variables outside its list.

### T02 Secret guard
Deps: T01 · Files: `lib/nsit/secrets.py`, `tests/test_secrets.py`
- `check` returns `secret` on any hit (reasons name only the detector or key) and `failed` on any internal error, never `clean` by default. Callers refuse both, with different messages. `find` returns where each hit is, for the report.
- **Known formats:** the `./check` patterns, JWTs, private key blocks, and URLs with a user and password before the host.
- **Short and numeric passwords, by context:** password, passwd, pwd, passcode, passphrase, PIN, secret, token, API key or credentials, then optionally `=`, `:`, "is" or "was", then the next token.
  - With `=` or `:`, any value is refused.
  - Otherwise the token is refused if it has a digit, a symbol, mixed case or quotes.
  - Placeholders (`<...>`, `${VAR}`, `***`, `[redacted]`) and common words (see, from, in, stored, required, none, limit) pass.
- **Entropy:** base64 or alphanumeric tokens of 20+ characters at 4.0+ bits per character. Hex counts only from 32 characters, and passes if `git cat-file -e` finds the object. UUIDs pass.
- **`.env` values**, read fresh each time and held in memory only:
  - Read `.env` and `.env.*` (not `.example`, `.sample`, `.template`), at most 3 folders deep. Skip `.git`, `node_modules`, virtualenvs and every symlink (open with no-follow).
  - Compare keys that look secret (PASS, PWD, PIN, SECRET, TOKEN, KEY, AUTH, CREDENTIAL) from 4 characters, numbers included. Compare other keys from 12 characters, skipping numbers, booleans and plain URLs.
- [ ] Refused: `password: letmein`, "the staging password is hunter2", "PIN 4821", "passcode: 0000", a JWT, a URL with credentials, and a `.env` value (including a short numeric `DB_PIN`).
- [ ] Allowed: "password is required", "token limit 4096", "port 3000" while `PORT=3000` is in `.env`, commit IDs (including 64-character ones from a SHA-256 repository), UUIDs.
- [ ] A symlinked `.env` is never read, and a `.env` with invalid UTF-8 is still compared without crashing (RF6). Reasons never contain the value. A forced internal error gives `failed`, never `clean` or `secret`. Fake secrets and `.env` files are built at test time in temporary folders. `./check` stays clean.

### T03 Glob matching and command parsing
Deps: T01 · Files: `lib/nsit/globs.py`, `tests/test_globs.py`
- **Globs** become regexes that respect folder boundaries (`*`, `**`, `?`). `rel_path` resolves symlinks and `..`, and returns `None` outside the project. `pattern_error` refuses patterns with no fixed folder name or executable.
- **`command_parts`** is a quote-aware tokenizer that:
  - splits on `&&`, `||`, `;`, `|` and newlines, recording which operator joins each part to the one before;
  - drops comments and line continuations;
  - skips heredoc bodies (`<<`, `<<-`, quoted or not; `<<<` takes one word);
  - keeps redirects (`>`, `>>`) and their targets as `(operator, target)` pairs in `redirects`, out of the words, so `npm >log install` still matches `npm install`;
  - recurses up to 3 levels into `$(...)`, backticks, double-quoted substitutions, `bash -c`/`sh -c`/`eval` strings, and `( … )` or `{ …; }` groups, while single-quoted text stays literal;
  - strips a leading `VAR=x`, `sudo`, `env`, `command`, `exec`, `time` or `nohup`, and keeps only the executable's file name;
  - follows `cd <dir>` through a chain or group, so each part knows its working folder;
  - returns `None` when it can't parse, which never blocks or pauses.
- [ ] `src/*.ts` doesn't match `src/a/b.ts`; `src/**/*.ts` matches nested files. `*`, `**` and `**/*` are refused. Spaces, a symlinked root, relative and absolute paths, and `./` all match the same way (RF2).
- [ ] `npm install*` matches `cd web && npm install`, `echo "$(npm install)"`, `` echo `npm install` ``, `bash -c 'npm install'`, `eval 'npm install'` and `(cd web; npm install)`. It doesn't match `git commit -m "npm install"`, `echo '$(npm install)'`, `# npm install`, or a heredoc body (including `nsit add <<'EOF' … EOF`).
- [ ] Unbalanced quotes and an unterminated heredoc give `None`. In `cd web && npm install`, the `npm install` part has folder `web` and joiner `&&`.

### T04 Markdown store
Deps: T01, T02 · Files: `lib/nsit/store.py`, `tests/test_store.py`, `tests/fixtures/memory/`
- Parse the three files into rule blocks plus untouched text.
- A hand-written rule without an ID gets a derived ID, without rewriting the file. New IDs are random 6-character hex, drawn again until unused in all three files (history included, so ended IDs never come back) and in `state.json`. A derived ID that collides takes more hash characters. Duplicate IDs found in the files (copy-paste, merges) load with a notice, and operations on such an ID are refused until a person fixes one (D2).
- Every write re-reads the file under the lock, compares hashes, then writes atomically.
- `end` appends the block to history, with a line giving the reason, who ended it and the evidence; `replace` and automatic expiry use it too. It runs `secrets.check` on all of that first: on a hit, history gets only the ID and a line saying the text was withheld; if the check fails, nothing is written and the rule stays where it was. With `keep_text=False`, history gets only the ID and the reason line.
- [ ] A hand-edited fixture comes back byte-identical, except for the block that changed, also when it holds invalid UTF-8 (RF6). A change made between read and write is detected, and the write is retried.
- [ ] Files with CRLF, missing fields or duplicate IDs load, and operations on a duplicated ID are refused. Conflict markers give `writable=False`, and writes are refused with a notice (RF1). History only grows.
- [ ] A forced collision (seeded generator) draws another ID, and an ended rule's ID is never reused. A block holding a secret that is ended, replaced or expired leaves only its ID in history; if the check fails instead, all three files stay byte-identical. A symlinked memory file is neither read nor written.

### T05 `nsit` CLI, duplicates and replacement
Deps: T02, T03, T04 · Files: `lib/nsit/cli.py`, `lib/nsit/similar.py`, `bin/nsit`, `tests/test_cli.py`, `tests/test_similar.py`
- Subcommands `add`, `list` and `end`. Stdin takes `key: value` lines, one list item per repeated key, or JSON with the same keys for callers other than the skill (O3, V2). Input that isn't valid UTF-8 is refused. Fields, globs and every text field are checked before any write.
- `by` is the person who made the decision, if the input names them. Otherwise it is `git config user.name`, otherwise "user". Email addresses are refused (D5).
- The date and HEAD commit are filled in automatically. `end` relies on `store.end` to withhold text that fails `secrets.check` (T04).
- `find` scores memory rules and instruction-file lines (never private ones) by word overlap, `difflib` and shared backticked terms and paths. Labels:
  - `same scope` or `different scope` (scopes that don't overlap);
  - `opposite`, when one side negates the other (never, don't, no, avoid vs always, must, use);
  - `different values`, when numbers, flags, paths, globs or backticked terms differ.
- Nothing is merged automatically. `add` refuses only an exact duplicate: the same words in the same order, ignoring only case, spacing and sentence punctuation; flags (`-x`, `--name=value`), paths and globs must match exactly, with or without backticks; and the same scope, `forbid` and `requires` patterns. Any other candidate needs `--distinct ID` (recorded as `distinct:`, so the pair isn't flagged again) or `replace`.
- `replace` needs approval. It puts the new rule where the old one was and moves the old one to history, as `end` does. For an instruction-file line it records nothing; it prints the exact edit for Claude to propose (private files are refused).
- `add` warns when a memory file passes 150 lines.
- [ ] `key: value` input with repeated keys and the same rule in JSON give the same block in the right file. Any refusal, including invalid UTF-8 on stdin (RF6), leaves every file's hash unchanged.
- [ ] A secret refusal names only the detector or key; a checker failure says the check failed and leaves every file unchanged. `by` follows the order above. The CLI works from Claude's Bash in a real session.
- [ ] Newlines, a leading `#`, backticks or the heredoc delimiter in the text still give one well-formed block (RF4).
- [ ] "Use npm in `frontend/`" vs "use pnpm in `backend/`" is `different scope`. "Always run tests before commit" vs "never run tests before commit" is `opposite`. "Max line length 80" vs "max line length 120" is `different values`. None of these pairs is refused as a duplicate, and neither are pairs that differ only in word order (`make test` before `git push` vs `git push` before `make test`), flags (`npm ci` vs `npm ci --omit=dev`), command (`npm test` vs `pnpm test`) or path pattern (`src/*.ts` vs `src/**/*.ts`), also when written without backticks ("lint src/*.ts" vs "lint src/**/*.ts", "run npm ci --omit=dev" vs "run npm ci"), and flags that differ only in case (`-x` vs `-X`).
- [ ] `--distinct` stops the pair being flagged again. An exact duplicate, even with different case or spacing, is refused. A replacement leaves one rule plus one history entry. A `CLAUDE.md` match gives a file:line edit instruction.

### T06 `remember` skill and capture hooks
Deps: T01, T05 · Files: `skills/remember/SKILL.md`, `lib/nsit/capture.py`, `tests/test_capture.py`, `tests/test_dispatch.py` (its fixture prompt is a cue)
- The description starts with what triggers the skill. `allowed-tools` lists only safe subcommands: this task adds `add`, `list` and `similar`, and T08 and T09 add theirs.
- **When to record:** decisions, corrections, lessons, endings, broken written rules.
- **How to write a rule:** one imperative sentence; the why; who decided; the narrowest scope; 2–4 keywords; `forbid` or `requires` only for clear actions; lessons get the failing executable and subcommand only (never other arguments, which may hold a password) as `forbid` and `enforce: advisory`, so they can pause but never block; and `until:` with a branch and target, a path, or a date.
- **Flow:** run `similar`, then `add`, `add --distinct` or `replace`, with `key: value` input (O3), never JSON: Claude Code stops a heredoc that holds a brace next to a quote and asks for approval (V2). Whether rule text holding such a pair triggers the same prompt is untested; if it does, the user approves it.
- **Always:** get the user's explicit OK before `replace`, `end` or `allow`. Name `.env` keys, never values, and never write a secret into any file, private instruction files included. Never open or list `.env` to find a key: ask the user.
- **Cues:** from now on, always, never, don't, stop, instead, we decided/agreed, until, for now, because, "no, use…", "that's wrong". Any cue nudges Claude toward the skill. Only a strong cue arms the Stop backstop, never in a question: from now on, we decided/agreed, "no, use…", "that's wrong", "use … instead", or an instruction at the start of a sentence (always, never, don't, stop doing, for now, or you/we (should/must) always/never). Idioms are no cue: never mind, don't worry, know, think, understand, care, forget.
- **Failure signature:** executable and exit code, plus the first argument only if it looks like a subcommand (lower-case letters, `:`, `_`, `-`: `install`, `test:unit`) and passes `secrets.check`. If the check fails, nothing is recorded. State keeps no text and no hash of any other argument, only hashes of the executable, job and folder and counts of the other arguments.
- **Confirmed fix:** `on_post_tool` notes `nsit` writes, and a fix: a failed command followed in the same turn by a successful *different* command that does the same job, so it addresses that failure. The same job means the same subcommand, script or target (`npm test` → `pnpm test`, `make build` → `make build ENV=dev`), or the failed executable run another way (`pytest` → `python -m pytest`). Both run in the same known folder with the same number of flags; with the same executable, only an added or removed `VAR=value` counts. A subcommand behind a flag (`npm --prefix web test`) or plain arguments after the job (`npm test login` → `pnpm test checkout`) can't be compared without keeping them, so they never count. Sharing only the executable isn't enough (`npm --version` after `npm test`), and info commands such as `--version` or `--help` never count. Re-running the same command, a failure with no success, a narrower run (`cargo test` → `cargo test auth`), a flag-only change (`git push` → `git push --force`) or a success after an Edit, Write or NotebookEdit teaches nothing. Only a status the shell proves counts, for failures, fixes and `nsit` writes alike: commands joined by `&&` alone, with no `||`, `;`, pipe, background `&`, `!`, if/while or `$( )`. `nsit replace FILE:LINE` counts as a write only once that same instruction file is edited (an edit of `pkg/CLAUDE.md` doesn't count for `CLAUDE.md`).
- **Stop backstop:** `on_stop` blocks at most once per prompt, when a cue or a confirmed fix had no `nsit` write. All reasons go in one message (D7), and a fix is asked for as an advisory lesson. The user sees that message under "Stop hook reported a problem" (V5), so it is one or two plain sentences that name the plugin, what went unrecorded and what Claude will do next.
- [ ] In a real session, "from now on use pnpm, npm breaks the lockfile" leads to a correct `nsit add` with `key: value` input. `/never-say-it-twice:remember` works.
- [ ] A request that contains a secret is stored with only a reference to its key.
- [ ] Cue phrases nudge; neutral prompts and idioms ("never mind", "don't worry") don't; weak cues ("because", "until", questions) don't arm the backstop. Fenced code and long pasted blocks are ignored, with at most one nudge per prompt (RF3).
- [ ] Failure records hold no output and no other arguments: a `curl` URL with credentials (built at test time) leaves only `curl`. `npm test` failing then `pnpm test` passing is a confirmed fix, and so are `make build` → `make build ENV=dev` and `pytest` → `python -m pytest`. `npm --version` or `npm install` passing after `npm test` fails is not, nor is `npm test` failing then passing, or only failing, nor a narrower run, a flag-only change, another folder, or a success hidden by `||`, a pipe or `&`. `Stop` blocks once, then passes, and its reason names the plugin and reads as plain sentences (V5).
- [ ] Together with T07 and T09, a lesson recorded in one session pauses the same failing command once in the next, and is never counted as a violation or blocked.

### T07 Delivery at the right moment
Deps: T01, T03, T04 · Files: `lib/nsit/deliver.py`, `tests/test_deliver.py`, `lib/nsit/globs.py`, `tests/test_globs.py`
- `SessionStart` adds the global rules (temporary first), pending notices and a one-line status. If they don't fit, the rest becomes a count plus a pointer to `nsit list`.
- Records for instruction lines (adopted or derived) aren't injected, because their source file is already loaded. The shown-rules record is kept per `agent_id`.
- **Where rules arrive:** prompts get rules by keyword. Read calls get rules by path, before any edit. Edit, Write and Bash get scope-only matches with their result. A rule with `paths` never arrives on a command or keyword match alone.
- **Pause** (deny once, D3) only for a breaking action of a rule this agent hasn't been shown this session. The reason lists every rule involved and what would satisfy it, for example "run `make lint` first". Written and adopted lines are cited as file:line, not quoted.
- **Last edit (O4):** Claude's last successful Edit, Write, NotebookEdit or `git add` this session. Changes already staged at `SessionStart` count as an edit made before the session. A `requires` command counts if it succeeded after the last edit, including earlier in the same `&&` chain (not across `;`, `||` or `|`): a part's `Part.needs` (T03). Extend `globs` so the body of `if a; then …; fi` and `while a; do …; done` needs the condition `a` (T03 leaves `then`, `do` and `fi` as plain parts). No edits and nothing staged means no pause.
- Never pause for rules already shown, on Read, for scope-only matches, or on commands that can't be parsed.
- **Resume (V4):** `SessionStart` context on `resume` doesn't always reach Claude. Everything it adds on `resume` is also queued in the session file, and the first `UserPromptSubmit` of that session adds it again, once, within that hook's limit (the rest as a count plus a pointer to `nsit list`).
- [ ] An `api/**` rule appears when reading `api/x.ts`, but not for `web/y.ts` and not at start. A new file written under `api/` gets the rule with the result, without a pause. A keyword rule appears only on matching prompts. An `api/**` rule with keyword "validation" and command `npm *` stays out of a prompt about validation that names no `api/` path and out of `npm install` in `web/`, but applies to `cd api && npm install`.
- [ ] `npm install` pauses once for an unseen "use pnpm" rule; a retry passes the pause.
- [ ] For "run `make lint` before `git commit *`": no pause when lint succeeded after the last edit, in `make lint && git commit`, or in `if make lint; then git commit; fi`; a pause when an edit came after lint, in `make lint; git commit`, or with changes staged before the session; no pause with no edits and nothing staged.
- [ ] A subagent gets its own pause. Two parallel sessions keep separate shown rules, pauses and edit tracking (RF6). Global rules return after `/compact`. After a `resume`, the first prompt carries what `SessionStart` added on that resume, and later prompts don't (V4). 50 global rules fit within the limits.

### T08 Temporary rules and expiry
Deps: T05, T07 · Files: `lib/nsit/expiry.py`, `lib/nsit/cli.py`, `skills/remember/SKILL.md`, `tests/test_expiry.py`
- **Session file cleanup:** at `SessionEnd` (any reason, `clear` included), after ending the session's `session` rules, delete `.state/session-<id>.json` under the state lock, without following symlinks. Files whose `SessionEnd` never ran go in the 7-day purge (T01).
- **Kinds:** `merged <branch-glob> -> <target>`, `exists <path>`, `missing <path>`, `date YYYY-MM-DD`, `session` and `manual`. For `merged`, the target defaults to `origin/HEAD`, otherwise `main` or `master`. Evidence is commit IDs and ancestry only, never commit or author dates. When the evidence is unclear, the rule stays active.
- **Observations:** `add` records the target's commit ID. `add` and every check record each matching branch's tip, and whether the target (local or remote-tracking) contains it.
- **`merged`** expires only when both hold:
  - the latest tip of every matching branch (current, or last seen if the branch was deleted) is in the target;
  - the merge is proven to come after the rule: a merge commit in `<recorded>..<target>` has that tip in a later parent's history but not in its first parent's; or an earlier check saw that tip, or an ancestor of it, outside the target.
- **Unclear, so kept:**
  - a branch still receiving commits;
  - a new empty branch;
  - a fast-forward that was never observed;
  - a squash merge;
  - a merge in progress or only staged (`MERGE_HEAD`).
  Merges on the remote count once the user fetches or pulls.
- **`exists`** means on disk and in git's index (staged or committed); **`missing`** means gone from both. Untracked files and unstaged deletions are unclear. Without git, the disk decides.
- **`session`:** the rule carries its session ID and applies only in that session (kept on `resume`). `/clear` starts a new session ID with no link to the old one, so it ends the rule (V3). It ends at that session's `SessionEnd`, or, if that never ran, when the session file is purged.
- **When it runs:** at `SessionStart` (which covers merges made between sessions), after git merge, pull, fetch, push, checkout, switch, rebase, reset or commit, and live before any block (T09). Expiry moves the rule to history with its evidence (text withheld if a secret is found, T04; if the check fails, the rule stays and the next check tries again) and tells Claude.
- **Partial evidence:** a deleted branch, or a tip in the target without proof, gives one notice per session suggesting `nsit end`. `nsit keep ID` (added to the skill) silences the notice until the evidence changes.
- [ ] A merge commit made after the rule was recorded expires it, citing its commit ID, also when the merge happened between sessions and in a SHA-256 repository (RF6). A branch that was observed and later fast-forwarded expires it too, even after more commits.
- [ ] These stay active: a branch with commits after its merge, a new empty branch, a squash merge, an uncommitted merge, and a fast-forward that was never observed. Changing commit dates changes nothing.
- [ ] `exists` and `missing` follow the index, not untracked files or unstaged deletions. A past date expires the rule. A `session` rule doesn't show in a parallel session and is gone after its session ends, also by `/clear`. `nsit keep` silences the notice.
- [ ] `SessionEnd` deletes that session's file and no other session's; a symlinked session file is removed as a link, its target untouched.

### T09 Enforcement, adoption and approvals
Deps: T05, T07, T08 · Files: `lib/nsit/enforce.py`, `lib/nsit/cli.py`, `skills/remember/SKILL.md`, `tests/test_enforce.py`
- **Confirmed violation:** either
  - a breaking action that succeeded (`PostToolUse`) after the rule was shown, without an exception (a retry after a pause counts), or
  - `nsit breach ID`, when the user says the rule was broken.
  Pauses, denials, failed actions and advisory rules don't count. One confirmed violation sets `enforce: block` (D4). Nothing blocks directly (O5).
- **Block = deny, never `ask`,** and only while the rule is still active and relevant:
  - it isn't ended, and a live expiry recheck doesn't end it (git calls are allowed here; if the recheck fails, remind);
  - its `source` line is still present (found by hash);
  - its `refs` still exist;
  - the action parsed cleanly and falls inside the rule's `paths`.
  If any check fails, remind instead. The deny names the rule and its why, and says how the user can approve one exception.
- **Clear written rules, automatically:** at `SessionStart`, `derive_written` turns each clear prohibition into a rule, with no user correction needed. A line is clear when it starts (after list markers and emphasis) with never, don't, do not or must not, then optionally run or use and a backticked command found on `PATH`, or edit, change, touch or delete and a backticked path, and no condition word follows (unless, except, without, only, when, if, before, after). The token becomes `forbid`. Instruction-file lines outside code blocks and memory rules written without `forbid` are scanned. Derived records live in `state.json`, keyed by file and line hash, with no copied text. `nsit end` on one only stops enforcing it.
- **Adopt the rest:** `nsit adopt ID|FILE:LINE` (stdin: `forbid` or `requires`) gives any other rule a breaking action. For an instruction line, it creates a linked record titled `Enforces CLAUDE.md:12`, with no text copied. Private instruction files are refused (O2). If a source line changes, its record stops enforcing and a notice suggests adopting it again.
- **Exception (D10):** `nsit allow ID` stores a one-time exception for this session. The next matching action uses it up, and history records it.
- **Gates in `PreToolUse`:**
  - `ask` for `nsit replace|end|allow`, however `nsit` is called: bare, full path or `python3 … cli.py`. Nothing custom unless T00 finds a mode that skips the dialog (O1).
  - Deny Claude's Edit or Write on memory files, and shell writes to them: a redirect into `.claude/project-memory/`, or `tee`, `cp`, `mv`, `rm`, `sed -i` or `truncate` naming a path there (D8).
  - Run `secrets.check` on instruction-file edits, failing closed; the deny says whether a secret was found or the check failed. For a private file, only the new text in the tool call is checked, and the file is never opened (R1).
- **Skill:** add `adopt` and `breach` to `allowed-tools`, with the flow for a broken written rule: `adopt`, then `breach`.
- [ ] After one confirmed violation, the next `npm install` is denied, also inside `cd x && …`, while `npm run build` is not. A pause, a failed `npm install` or a lesson's retry doesn't count; a successful retry after the pause does.
- [ ] No block when the rule ended, a live recheck finds it expired (merged since the last check), its source line is gone or changed, the action is outside its `paths`, or the command can't be parsed. An approved exception allows exactly one action, expires with the session and doesn't reach a parallel session (RF6).
- [ ] With "Never run `npm install`; use `pnpm install`." in `CLAUDE.md` and no correction, the first `npm install` pauses citing `CLAUDE.md:N`, a successful retry is a violation, and the next attempt is denied. "Don't run `npm install` without `--frozen-lockfile`", "Never commit `.env`" and lines in code blocks derive nothing.
- [ ] An adopted `CLAUDE.md` rule blocks after one confirmed violation without copying its text. `CLAUDE.local.md`, `claude.local.md` and symlinks to them are never opened, adopted or scanned, yet a secret in Claude's edit to one is denied from the tool call alone.
- [ ] `nsit end` asks for approval, also when called by full path. An Edit of `permanent.md` and `echo … >> .claude/project-memory/permanent.md` are denied; `cat` on the file passes. A secret in a `CLAUDE.md` edit is denied, naming only the key. An internal error lets the action through, except in the secret gate.

### T10 Stale references: detection, git history and notices
Deps: T04, T07 · Files: `lib/nsit/stale.py`, `lib/nsit/deliver.py`, `tests/test_stale.py`, `tests/test_stale_history.py`
- **References** found in memory and instruction files (never private ones):
  - rule `refs`;
  - backticked path-like tokens (containing `/` or an extension, with no glob characters, and not URLs);
  - `npm run <s>`, `pnpm [run] <s>`, `yarn [run] <s>` and `bun run <s>`, skipping the package managers' own commands (`install`, `add`, `exec`, `dlx`, …), and `make <target>` (D9).
- **Checks:** scripts against the `package.json`, and targets against the `Makefile`, nearest to the file that mentions them (the root as fallback). A name that is an installed tool in the nearest `node_modules/.bin` isn't a missing script (`pnpm tsc`, `yarn jest`); without `node_modules/.bin`, only `npm run` names are checked. A missing one gets `difflib` name suggestions, with no git history (O6). A Makefile with `include` or pattern rules gives no report.
- **Missing paths:** `git status --porcelain=v1 -z` reveals a staged rename (the new path) or a deletion ("deleted (uncommitted)").
- **Starting commit for paths:** the rule's `commit`, or else the line's commit from `git blame -w -M --porcelain` (one call per file, with several `-L` ranges). With no starting commit (the line is uncommitted), or in a shallow clone, make no history claim.
- **Search:** run `git log -M --diff-filter=DR --name-status --max-count=5000 <commit>..HEAD` *without* a path filter, because filtering to the old path turns a rename into a delete. Look up the old path: renamed (new path and commit ID) or deleted (commit ID). If it isn't there, files with the same name become candidates.
- **Cache** by file hash, HEAD and the stat of git's index file.
- **Notice:** `SessionStart` shows each finding once per session, for example "`CLAUDE.md:12` references `src/utils/date.ts`, renamed to `src/lib/date.ts` in a1b2c3d: propose replacing the line."
- [ ] A staged rename suggests the new path, marked "staged". An unstaged deletion is reported as uncommitted.
- [ ] A script renamed from `test:unit` to `test` is reported, with `test` suggested. A missing Make target is reported. `pnpm install`, installed tools (`pnpm tsc`, `yarn jest`), URLs and existing names are ignored. A file name that isn't valid UTF-8 doesn't break the scan (RF6).
- [ ] A committed rename gives the new path and commit ID; a deletion gives its commit ID; both also in a SHA-256 repository (RF6). An uncommitted line gives candidates only. A shallow clone makes no history claim.
- [ ] A repeat run makes no git calls. `SessionStart` takes under 1 s on a generated repo with 10k files and 5k commits (RF5). The notice leads Claude to replace the line rather than add one.

### T11 Secret report
Deps: T02, T06, T07 · Files: `lib/nsit/sweep.py`, `tests/test_sweep.py`
- At `SessionStart` and `Stop`, if memory files changed since the last clean check, scan them with `secrets.find`. Never rewrite them (D6).
- On a hit, tell the user (`systemMessage`) and Claude the file and line, naming only the detector or key. Stop injecting that rule, and keep its text out of deny reasons. If the check itself fails, report a failed check, never a secret, and don't record the files as clean.
- Removal is always explicit: the user edits the file, or approves `nsit end`, after which history keeps only the ID.
- [ ] A secret added outside `nsit` (by hand or by a git merge) is reported at the next `SessionStart` or `Stop`, its rule is no longer injected, and the file stays byte-identical. A forced checker failure is reported as a failed check and changes nothing.

### T12 End-to-end in real Claude Code sessions, then hand-in
Deps: T06–T11 · Files: `README.md`, both manifests; the end-to-end runs use a demo project of our own, outside this repo, with results in the work log
- Run fresh `./try-plugin` sessions, including once with `/usr/bin/python3` first on `PATH`.
- **README** (replaces the brief), covering:
  - what the plugin does, and how to install it from the marketplace;
  - what it writes, and where;
  - that it makes no network calls;
  - why it reads `.env`, and that the values stay in memory;
  - which operations need approval;
  - its limits: writes made through Bash bypass path globs and edit tracking.
- Check `name`, `version` and `description` in both manifests. `claude plugin validate` warns that claude.ai refuses plugins with files in `bin/`; that doesn't apply, because the hand-in installs from the marketplace in Claude Code, which loads `bin/` (V6). Record a demo video of 3 minutes or less.
- [ ] **Jobs 1 and 3:** a decision comes back in session 2 with who, when and why. A scoped rule appears only in its folder, task or command. Lint-before-commit pauses only when an edit came after the last lint.
- [ ] **Job 2:**
  - "Leave the checkout page alone until redesign is merged" survives a new empty branch and further commits, then ends after a real merge, including one made between sessions.
  - A renamed referenced file and a renamed package script are both flagged, and their lines replaced.
- [ ] **Jobs 4–6:**
  - A confirmed fix leaves an advisory lesson the next session uses; it never blocks.
  - Similar wording with a different meaning stays separate, and a contradiction is replaced.
  - A clear `CLAUDE.md` rule is enforced without any correction: broken once, it is blocked on the next attempt.
  - An approved exception allows exactly one action.
- [ ] **Security:**
  - A fake secret, including a short numeric one, said in chat and present in `.env`, is absent from every memory, state and history file (checked with grep).
  - No `CLAUDE.local.md` text appears in memory, state or history files, a secret Claude tries to write into it is denied, and shell writes to memory files are denied.
  - Rule text inside a heredoc never triggers enforcement.
  - Global rules return after `/compact`, and `claude --debug` shows no hook errors.
- [ ] `./check` passes on `main` after the final PR is merged. `/plugin install <name> --marketplace eibrahimli/duyun` works in a clean session.
- [ ] The video shows something being caught, what was kept and where it went.

## Working agreements

- **Process and conventions** live in `.claude/rules/`: `pull-requests.md` (branches, commits, reviews, PRs, the work log and `./check`, loaded in every session) and five path-scoped files for Python, testing, security, performance and data integrity.
- **No extensions** until the end-to-end checks in T12 pass.

## Decisions

All decided and built in: D1–D10 (D2 now also handles ID collisions, T04) and the following. Nothing is open.

| ID | Decision | Tasks |
|---|---|---|
| O1 | Approval uses the hook `ask` dialog. T00 checks it in every permission mode before anything custom is considered | T00, T09 |
| O2 | Private instruction files, including `CLAUDE.local.md` in any letter case, are excluded from reading, editing and enforcement | T05, T09, T10 |
| O3 | `key: value` input, with a repeated key for each list item; JSON with the same keys also works for callers other than the skill (V2) | T05, T06 |
| O4 | The last edit includes `git add` and changes staged before the session; a `requires` command earlier in the same `&&` chain counts | T07 |
| O5 | No direct `nsit block`: blocking starts only from a confirmed violation | T09 |
| O6 | Missing scripts and targets get name suggestions, with no git history; installed tools aren't missing scripts | T10 |
| R1 | The secret gate checks only the new text Claude is about to write into a private file, never opening or changing the file | T09 |
| R2 | A lesson gives at most one reminder (a pause) before its failed command is repeated, and never becomes a blocking rule | T06, T07, T09 |
| R3 | Clear written rules come only from the strict pattern; anything else needs `nsit adopt` | T09 |
| V1 | Claude's Bash has no `CLAUDE_PROJECT_DIR`: `SessionStart` exports `NSIT_PROJECT_ROOT` through `CLAUDE_ENV_FILE`, so the CLI uses the hooks' root, nested projects included; outside Claude it falls back to the nearest memory folder | T01 |
| V2 | The skill sends only `key: value` input, because Claude Code stops JSON heredocs for approval | T05, T06 |
| V3 | `/clear` is a session end: `session` rules, exceptions and the shown-rules record end with it, since the new session ID has no link to the old one | T07, T08 |
| V4 | What `SessionStart` adds on `resume` is added again, once, at the first prompt of that session | T07 |
| V5 | The Stop backstop reason is written for the user too, because it shows as "Stop hook reported a problem" | T06 |
| V6 | Keep `bin/nsit`: the hand-in installs from the marketplace in Claude Code, where `bin/` loads; claude.ai's refusal doesn't apply | T01, T12 |
