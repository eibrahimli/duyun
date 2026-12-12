# Project memory plugin Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the Claude Code plugin described in the design: project memory that records decisions, delivers rules where they apply, ends them on time, keeps instructions clean, learns from verified fixes and blocks repeated violations.

**Architecture:** A Python package in `solution/lib/project_memory/` holds all logic. Two thin POSIX launchers call it: `solution/hooks/run` for the seven hook events, and `solution/bin/project-memory`, the CLI Claude calls through Bash. Memory is Markdown in `<project>/.claude/project-memory/`; runtime state is ignored JSON in its `.state/` folder.

**Tech Stack:** Python 3.9+ standard library (`unittest`, `json`, `re`, `shlex`, `fcntl`, `difflib`, `hashlib`, `subprocess` for read-only git), POSIX `sh`, Claude Code plugin hooks and skills.

**Spec:** `docs/design.md` (approved). Read it before any task; `§` numbers refer to it.

## Global Constraints

- Each task gets its own branch, `task/<nn>-<a-few-words>` (Task 1: `task/01-hook-checks`), cut from `main`, or from the previous task's branch while that one is not merged yet. At the end of the task push the branch and open a pull request into `main` (into the previous task's branch when cut from it). The person merges; never merge, amend, rebase, squash or force-push.
- Commit at the end of each task: `git add` the task's files plus `.worklog/`. Commit attribution is left to Claude Code's default behaviour; the person chooses the model for each task.
- Python ≥ 3.9 standard library only. Every module starts with `from __future__ import annotations`; no `match`, no `X | Y` outside annotations.
- Before every commit both pass: `python3 -m unittest discover -s tests -t . -q` and `/usr/bin/python3 -m unittest discover -s tests -t . -q` (3.9.6).
- No network, no model calls. The only subprocess is `git -C <root> --no-optional-locks …`, read-only, with env `PATH`, `HOME`, `LC_ALL=C`, `GIT_TERMINAL_PROMPT=0`.
- Environment variables read: `CLAUDE_PROJECT_DIR`, `CLAUDE_ENV_FILE`, `PROJECT_MEMORY_ROOT`, `PROJECT_MEMORY_SESSION`; `PATH` and `HOME` are passed to git. Nothing else is read. `CLAUDE_PLUGIN_ROOT` appears only in the `hooks.json` commands (Task 14), to locate the hook launcher; Python never reads it.
- Never open `transcript_path`, `.env*`, key or credential files, `CLAUDE.local.md` or user-level files. The one exception is the secret gate: it reads the project's own `.env` and `.env.*` files (not `.env.example`, `.env.sample` or `.env.template`, never through a symbolic link) to compare what is saved with their values. Those values stay in the process's memory and are never written, logged, returned or shown to Claude. (Changed by the person on 2026-12-12, Task 3.)
- Project root: hooks use `CLAUDE_PROJECT_DIR`, else the payload's `cwd`. The CLI uses `PROJECT_MEMORY_ROOT`, else `CLAUDE_PROJECT_DIR`, else the git top level of its working folder, else that folder.
- Layout: `.claude/project-memory/{permanent.md,temporary.md,history.md}` and `.state/` holding `.gitignore` (`*`), `.lock` (store lock), `project.json`, `<session>.json` and `<session>.lock`. Lock order: session lock, then store lock.
- Hooks never output `permissionDecision: "allow"`. Any internal error: exit 0, no output.
- No file in the repo may match `./check`'s secret or personal-path patterns: secret formats in source are written as regex classes, test samples are assembled at runtime by `tests/helpers.fake_secret`, and test projects live in temporary folders.
- Token budget: digest ≤ 12 lines; ≤ 3 rules per delivery; nudges one line.
- Hook timeouts: `SessionStart` 10 s, `SessionEnd` 2 s, all others 5 s.

## Review Focus

1. **Shell commands the parser can't fully read** (unbalanced quotes, heredoc bodies, `bash -c`, env prefixes): nothing raises; heredoc bodies are never commands; an unparseable command yields no segments, so it never blocks. Tests in Task 4 and Task 12.
2. **Memory files with git conflict markers or broken hand edits:** their entries never pause or block; one attention line names the file; nothing rewrites them; history still accepts appends. Tests in Task 2, Task 11 and Task 12.
3. **Non-ASCII text, CRLF line endings, invalid UTF-8:** entries and instruction lines round-trip; a rewrite keeps invalid bytes and line endings unchanged. Tests in Task 2 and Task 7.
4. **Paths outside the project** (absolute, `..`, symlinks, imports such as `@../x` or `@.env`): never matched, read or written. Tests in Task 4, Task 7 and Task 12.
5. **No git, or a folder that is not a repository:** nothing crashes; commit falls back to `none`; `merged` conditions stay active with evidence `git unavailable`; rename suggestions are skipped. Tests in Task 6 and Task 11.

---

### Task 1: Branch, hook behaviour checks, design update

**Files:**
- Create: `.gitignore`
- Modify: `docs/design.md` (§6, §10)
- Scratch, never committed: `$SCRATCH/spike-plugin/`, `$SCRATCH/spike-project/` (`$SCRATCH` = the session scratchpad)

- [x] **Step 1:** `git switch -c task/01-hook-checks` (first made as `feat/project-memory`, renamed). Create `.gitignore` with `.DS_Store`, `__pycache__/`, `*.pyc`.
- [x] **Step 2:** Build a throwaway plugin in `$SCRATCH/spike-plugin/`:
  - `.claude-plugin/plugin.json`: `{"name": "spike"}`.
  - `hooks/hooks.json`: `SessionStart`, `PreToolUse`, `PostToolUse` and `PostToolUseFailure` (matcher `Bash`), and `Stop`, each running `python3 "${CLAUDE_PLUGIN_ROOT}/log.py" <event>`.
  - `log.py` appends one JSON line per call to `$SCRATCH/spike.log`: the event, the sorted payload key names (never values), `stop_hook_active`, whether `error` starts with `Exit code`, and whether `CLAUDE_PROJECT_DIR` is set. On `SessionStart` it appends `export SPIKE_VAR=ok` to `$CLAUDE_ENV_FILE` when set. On the first `Stop` of a session it prints `{"decision": "block", "reason": "spike: reply DONE"}`.
  - `bin/spike-cli`: prints `spike-cli ran`, its arguments and the byte count of stdin.
  - `skills/spike/SKILL.md`: `allowed-tools: Bash(spike-cli add:*)`; body: run `spike-cli add` with `{"rule": "x"}` on stdin through a quoted heredoc, then run `spike-cli end`.
- [x] **Step 3:** In an empty `$SCRATCH/spike-project/`, with the environment and flags `./try-plugin` uses, run
  `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 ENABLE_CLAUDEAI_MCP_SERVERS=false claude -p "Run the shell command false, then run: echo \$SPIKE_VAR" --setting-sources project,local --plugin-dir "$SCRATCH/spike-plugin" --allowedTools "Bash(false)" "Bash(echo:*)"`.
  If `claude` refuses to start inside a Claude Code session, run it from a separate terminal.
  Result (2026-12-08): as expected, with two changes to the run: inside the desktop app the nested `claude` needs a clean environment (`env -i PATH=… HOME=… USER=…`), or it inherits the app's `ANTHROPIC_BASE_URL`; and `echo $SPIKE_VAR` is refused by the permission check (variable expansion), so `printenv SPIKE_VAR` with `Bash(printenv:*)` stood in. Facts in design §10.
  Expected: `false` logs `PostToolUseFailure` (keys include `error`, `tool_input`, `tool_use_id`; `error` starts with `Exit code`) and no `PostToolUse`; `echo` logs `PreToolUse` and `PostToolUse` with `tool_use_id`; the reply contains `ok` and `DONE`; two `Stop` lines, the second with `stop_hook_active: true`.
- [x] **Step 4:** Same environment and flags, prompt `Use the spike skill.`, no `--allowedTools`. Expected: `spike-cli add` runs without approval and `spike-cli end` is refused. If the heredoc call is refused, retry with the JSON as one argument (`spike-cli add '{"rule": "x"}'`) and with `allowed-tools: Bash(spike-cli add *)`; keep what works.
  Result (2026-12-08): in `-p` the skill call itself needs `--allowedTools "Skill(spike:spike)"` (it stands in for the person approving it; Task 15 runs pass `Skill(<plugin>:remember)` the same way). The JSON heredoc is refused; JSON as one argument runs with both `allowed-tools` forms but breaks on apostrophes; a quoted heredoc of `key: value` lines works and is kept (Task 10 input amended). `spike-cli end` asked for approval every time.
- [x] **Step 5:** Update `docs/design.md`: in §10 replace the spike bullet with the confirmed facts (payload keys, `Stop` behaviour, the `allowed-tools` form and call style that work); in §6 add `CLAUDE_ENV_FILE`, `PROJECT_MEMORY_ROOT` and `PROJECT_MEMORY_SESSION` to the variables read, and the two `export` lines appended to `CLAUDE_ENV_FILE` to the write scope. If the env file does not reach Bash, say so: the CLI's root fallback and `until: session` → `date <today>` then apply.
- [x] **Step 6:** Commit `.gitignore docs/ .worklog/`: `docs: add approved design, implementation plan and hook checks`.

### Task 2: Entry model and Markdown store

**Files:**
- Create: `solution/lib/project_memory/__init__.py` (empty), `solution/lib/project_memory/model.py`, `solution/lib/project_memory/store.py`
- Create: `tests/__init__.py` (puts `solution/lib` first on `sys.path`), `tests/helpers.py`, `tests/test_store.py`

**Interfaces:**
- Produces:
  - `model.Entry` dataclass: `id: str`, `title: str`, `kind: str`, `lifetime: str`, `why: str`, `by: str`, `at: str`, `commit: str = "none"`, `applies: str = "project"`, `requires: str = ""`, `until: str = ""`, `guard: str = ""`, `mode: str = "remind"`, `violations: int = 0`, `source: str = ""`, `verified: str = ""`, `ended: str = ""`, `replaced_by: str = ""`, `extra: dict[str, str] = field(default_factory=dict)`.
  - `model.KINDS = ("decision", "lesson", "guard", "event")` (`event`: a history-only record of a replacement, removal, dismissal or exception; no lifetime and no `applies`); `model.LIFETIMES = ("permanent", "temporary")`; `model.MODES = ("remind", "block")`.
  - `model.new_id(prefix: str, taken: set[str]) -> str` — prefix `d` permanent decision, `t` temporary entry, `l` lesson, `g` guard, `e` event; then `-` and 4 characters from `abcdefghijklmnopqrstuvwxyz234567` via `os.urandom`.
  - `model.now_iso(now: Optional[datetime] = None) -> str` — local time with offset, to the minute: `2026-12-08T20:20+01:00`.
  - `model.format_rule(e: Entry) -> str` → `- <title> — <why> (<by>, <at[:10]>) [<id>]`; the one renderer of rules for Claude.
  - `store.MEMORY_DIR = ".claude/project-memory"`, `store.NAMES = ("permanent", "temporary", "history")`.
  - `store.parse_entries(text: str) -> tuple[list[Entry], list[str]]` (entries, problems); `store.render_entries(name: str, entries: list[Entry]) -> str`; `store.load(root: str, name: str) -> tuple[list[Entry], list[str]]` (missing file → `([], [])`).
  - `store.Store(root: str, timeout: float = 2.0)`: context manager holding the store lock; entering raises `LockTimeout`. `read(name) -> list[Entry]` raises `HasProblems` when the file has problems, so a damaged file is never rewritten; `write(name, entries) -> None` raises `ConcurrentEdit` when the file changed since `read`; `append(name, entries) -> None` appends rendered entries without parsing (used for history).
  - `tests.helpers.TempProject(git: bool = True)`: context manager with `.root` (real path), `.write(rel, text)`, `.read(rel)`, `.commit(message) -> str` (short sha), `.git(*args) -> str`; repo-local git user `Test User`.
  - `tests.helpers.fake_secret(kind: str) -> str` — kinds `anthropic`, `github`, `aws`, `slack`, `private_key`, `url_credentials`, `bearer`, `random`; assembled from fragments at runtime.
  - `tests.helpers.hook_event(event: str, root: str, **fields) -> dict` — adds `session_id="s1"`, `transcript_path="/nonexistent"`, `cwd=root`, `hook_event_name=event`.

File format, rendered exactly (`←` notes are not part of the file):

```markdown
# Permanent project rules                         ← "Temporary project rules", "Project rule history"

<!-- Managed by project-memory. Hand edits are allowed; run `project-memory check` afterwards. -->

### <title>
- id: <id> · kind: <kind> · lifetime: <lifetime>   ← events: "- id: <id> · kind: event"
- why: <why>
- by: <by> · <at> · commit <commit>
- applies: <applies>                               ← this line and those below only when set
- requires: <requires>
- until: <until>
- guard: <guard> · <mode> · violations <n>
- source: <source>
- verified: <verified>
- ended: <ended>
- replaced by: <replaced_by>
- <extra key>: <value>                             ← sorted by key
```

- [x] **Step 1: Write the failing tests** in `tests/test_store.py`:
  - `test_round_trip`: an `Entry` with every field set and a title containing `ə`, `ş`, `ü` → `render_entries` → `parse_entries` gives an equal entry and no problems.
  - `test_design_example_parses`: the §4 entry parses to `id="t-9m4d"`, `lifetime="temporary"`, ``guard="edit `src/pages/checkout/**`"``, `mode="remind"`, `violations=0`.
  - `test_unknown_keys_preserved`: `- owner: web team` survives a round trip in `extra`.
  - `test_conflict_markers_reported`: text containing `<<<<<<< HEAD` → no entries, a problem containing `merge conflict`.
  - `test_missing_why_reported`, `test_duplicate_ids_reported`: the problem names the id and the field.
  - `test_damaged_file_never_rewritten`: `Store.read` on a file with a problem raises `HasProblems`; the bytes are unchanged.
  - `test_history_append`: `append` adds after the existing bytes, also when the file has problems.
  - `test_invalid_utf8_survives_rewrite`: a file whose one entry holds an invalid byte in its `why`; `write` after changing another entry leaves that byte in place, byte for byte.
  - `test_event_renders_without_lifetime`: its first bullet is `- id: e-abcd · kind: event`.
  - `test_format_rule`: `- Use pnpm — one lockfile (J. Doe, 2026-12-08) [d-7kq2]`.
  - `test_write_creates_layout`: the first `write` creates the file and `.state/.gitignore` equal to `"*\n"`; no temporary files remain.
  - `test_concurrent_edit_detected`: the file changes on disk between `read` and `write` → `ConcurrentEdit`.
  - `test_parallel_writers_lose_nothing`: 8 processes each add one entry through `Store` → 8 entries, no problems.
  - `test_lock_timeout`: another process holds the lock → `Store(root, timeout=0.1)` raises `LockTimeout`.
  - `test_new_id`: matches `^d-[a-z2-7]{4}$`; never returns a taken id.
- [x] **Step 2:** Run `python3 -m unittest tests.test_store -v`. Expected: FAIL (`ModuleNotFoundError: project_memory.model`).
  Result (2026-12-12): failed with `ModuleNotFoundError: No module named 'project_memory'`.
- [x] **Step 3:** Implement `model.py` and `store.py`. Lock: `fcntl.flock` on `.state/.lock`, `LOCK_EX | LOCK_NB` retried every 20 ms until `timeout`. `write`: compare the current bytes with those `read` saw (`ConcurrentEdit` on mismatch), write a temp file in the same folder, `fsync`, `os.replace`. `parse_entries` splits on `### ` headings, reads `- key: value` bullets, and splits the first, `by` and `guard` bullets on ` · `. Files are read as bytes and decoded with `errors="surrogateescape"`, and encoded the same way on write, so undecodable bytes survive a rewrite.
- [x] **Step 4:** Run both test commands from Global Constraints. Expected: PASS.
  Result (2026-12-12): 44 tests pass on 3.14.5 and 3.9.6: the 15 above plus edge cases. After the independent review and the person's review, agreed in PR 4:
  - ids: a prefix from `d t l g e`, `-`, then 4 characters; new ids use the base32 alphabet, and any digit is accepted so the §4 example `t-9m4d` stays valid. Other ids are a problem when parsed and refused when rendered.
  - history is append-only: `write("history")` raises `ValueError`, and `append` accepts only `history`, so it cannot add a duplicate id to an active file.
  - `write` and `append` refuse entries that would not read back unchanged; text before the first entry is kept on rewrite; problem messages quote only known keys and well-formed ids.
  - no symbolic link is followed below the project root (memory folder, `.state`, `.state/.gitignore`, `.lock`, memory files), even one pointing inside the project; refused with `StoreError`.
  - the file is read again just before `os.replace`; a hand edit made while the save was prepared raises `ConcurrentEdit` and is kept.
- [x] **Step 5:** Commit `solution/lib tests .worklog/`: `feat: add memory entry model and Markdown store`.

### Task 3: Secret gate

**Files:**
- Create: `solution/lib/project_memory/secretgate.py`, `tests/test_secretgate.py`
- Modify: `tests/helpers.py` (`fake_secret("random")`)

**Interfaces:**
- Produces: `secretgate.find_secret(text: str, root: Optional[str] = None) -> Optional[str]` — `None`, or one label: `token`, `private key`, `credentials in URL`, `secret assignment`, `credential value`, `high-entropy string`, `value from .env`, `secret check failed`. The label never contains the value. Any label means: save nothing. `secret check failed` means the check could not finish (an existing `.env` file that cannot be read or is over 1 MiB, text that is not a `str`, any unexpected error); it is never `None`. A missing `.env` file is fine. Callers that know the project root pass it as `root`; `secretgate.LABELS` lists the labels.

Rules:
- **Token formats** (`token`): every token pattern `./check` uses, bearer tokens included, plus Google `AIza` keys, Stripe secret and restricted keys, and JWTs (three base64url parts, the first starting `eyJ`).
- **Private key** headers (`private key`).
- **Credentials in a URL**: a user and a password before `@` after `scheme://` (`credentials in URL`).
- **Assignment** `NAME=value`, `NAME: value` or `"NAME": "value"`, where `NAME` split on `_` and `-` has a part in `KEY TOKEN SECRET PASSWORD PASSWD PWD PASS PASSPHRASE CREDENTIAL CREDENTIALS AUTH DSN APIKEY`, or is `DATABASE_URL` or `CONNECTION_STRING`, and the value is secret-like (`secret assignment`). `NAME` also counts when one of its words (each `_`/`-` piece, and its camelCase words unless the last one is a tail such as `Handler Expiry Count Type Url Path File Id Name Length Ttl Size Limit Field Header Prefix Format Mode Store Provider Service Cookie Endpoint`) is, or ends in, a secret word: `PASSWORD PASSWD PASSPHRASE SECRET TOKEN CREDENTIAL(S) APIKEY`, `PWD` (not ending in `OLDPWD`), `PASS` (not ending in `BYPASS COMPASS SURPASS TRESPASS OVERPASS UNDERPASS ENCOMPASS`, so `cacheBypass` and `digitalCompass` do not count), or `KEY` after `API ACCESS SECRET PRIVATE SIGNING ENCRYPTION MASTER LICENSE DEPLOY SSH AUTH CLIENT APP PASS`. So `PGPASSWORD`, `DBPASS`, `SECRETKEY`, `AUTHTOKEN` count; `TOKENIZER`, `SECRETARY`, `MONKEY`, `KEYBOARD`, `AUTHOR`, `PASSTHROUGH`, `sessionTokenHandler`, `accessTokenExpiry` do not; `secretKeyBase`, `apiKeyV2`, `dbPasswordProd` do.
- **Keyword** `password`, `passwd`, `passphrase`, `secret`, `token`, `api key`, `access key`, `private key` or `credentials`, then `is`, `=`, `:` or `->`, then a secret-like value (`credential value`).
- **Secret-like value:** ≥ 6 characters, no spaces, not a placeholder, and at least two of lowercase, uppercase, digit, symbol.
- **Short passwords:** a value of ≥ 4 characters with no spaces that is not a placeholder, does not start with `/` or `~`, and is not one of `true false yes no on off null none nil empty blank unset required optional disabled enabled hidden masked redacted secret password passwd passphrase string str text bool boolean int integer number default todo tbd prompt ask vault same` (these never count), counts after a password name, depending on the name: a word before `PASSWORD`, `PASSWD`, `PASSPHRASE` or `PWD` (`DB_PASSWORD`, `PGPASSWORD`, `dbPassword`, `ADMIN_PWD`): one character type is enough, whatever the separator; `password`, `passwd` or `passphrase` alone: one type only in quotes, after an all-caps name and `=` (`PASSWORD = kitten`), or as ≥ 6 digits, otherwise two types; a word before `PASS` (`SMTP_PASS`, `DBPASS`): two types; `pass` or `PWD` alone: never (test passes, the shell's `PWD`). A Title-case word (`Never`, `Admin`) counts as one type. After the keywords `password`, `passwd` or `passphrase`, ≥ 4 characters with two types count. So `DB_PASSWORD=ab12`, `DB_PASSWORD: hunter`, `"password": "kitten"`, `{"password": 123456}` count; `password: required`, `Password: Never commit it`, `TEST_PASS=done`, `renderPass=main`, `create_user(password=plain)`, `PWD=/app` do not. Known gaps: `--password <pw>`, `mysql -p<pw>`, and one-type values after a lowercase `password` with `=` (code such as `password=hashed` looks the same).
- **High entropy** (`high-entropy string`): a run of letters and digits (any other character ends it) of ≥ 24 characters, with a digit share ≥ 15 % and Shannon entropy ≥ 3.7 bits per character; hex-only runs count only when ≥ 32 characters long and not exactly 40.
- **Values from `.env`** (`value from .env`, only with `root`; checked first): the text holds, at word edges (not glued to a letter or digit), a value from the project's `.env` or `.env.*` files at the root or up to two folders down (`apps/web/.env`). Skipped: `.env.example`, `.env.sample`, `.env.template`; symbolic links (every folder and file is opened with `O_NOFOLLOW` relative to its parent; only the root itself may be a link); hidden folders and `node_modules vendor venv dist build target __pycache__`; FIFOs and other non-regular files; a missing file or folder; a folder that cannot be opened for lack of permission (a root-owned docker volume must not block every save; it is watched, so a later `chmod` is seen). An existing `.env` file that cannot be read, is over 1 MiB or has a line over 64 KiB, and any other folder error, fail the check (`secret check failed`). The walk stops after 5 000 folders; a folder with over 20 000 entries is not listed further, but `.env .env.local .env.development .env.production .env.test .env.staging` are still looked up in it by name. Parsing: `export`, comments, a BOM, CRLF, `'…'`, `` `…` `` and `"…"` values (backslash escapes, `\n` splitting into lines, values spanning lines); a quote with no closing quote within 200 lines is read as one line, with and without the quote; lines inside a quoted value that look like `NAME=value` are read too. A value, each of its words, and the password of a URL in it count only when: the gate flags it on its own; or it follows a name whose last word is a secret word (`DB_PASSWORD`, `DBPASS`, `apiKey`; not `PASSWORD_HASHER`, `AUTH_URL`), is not a URL or path (nor a host name, except after a password name, so `hunter2.0` counts), and is secret-like, or is a short password after a password name as rule **Short passwords** reads `NAME=value` (one character type is enough after a word before `PASSWORD`, `PASSWD`, `PASSPHRASE` or `PWD`, or after an all-caps `PASSWORD`; two types after a word before `PASS`, and for each word of a spaced value, as in `_scan`); or it has ≥ 8 characters, uppercase, lowercase and digits, no `/`, does not start with `-`, and its letters and digits change type ≥ 5 times; a value with spaces counts whole when the gate flags it or it has ≥ 12 characters under such a name. So `production`, `3000`, `us-east-1`, `en_US.UTF-8`, `MyApp2024`, `http://localhost:8080` or `DB_HOST=postgres` never block, while `DB_PASSWORD=postgres` and `REDIS_PASSWORD=willow` do: a common word under a password name is still a real password, and there is no list of exceptions. Only the secret values are kept, in this process's memory: each file is read line by line (one line, plus at most 200 look-ahead lines for a quoted value, held at a time), and only its values and its inode, size, mtime and ctime are kept, so it is read again only when one of those changes; no file contents are kept, values of files that are gone are dropped, and the compiled pattern is kept out of `re`'s own cache. The file list is walked once per process and again when a walked folder's mtime or inode changes. They are never written, logged, returned or put in an error; text that is not a `str` returns `secret check failed` before any value is touched. A refusal does tell the caller that the text holds some `.env` value; only whole values match, so random keys cannot be guessed piece by piece.
- **Placeholders** never count: `<…>`, `${…}`, `$NAME`, `…`, runs of `x` or `*`, `changeme`, `example`, values starting `your-` or `your_`.

- [x] **Step 1: Write the failing tests:**
  - `test_positives`: every `fake_secret(kind)`, plus `"DB_PASSWORD=" + "Sup3r" + "S3cret!"` and `"the staging password is " + "hunter" + "2"`, return a label; `fake_secret("random")` returns `high-entropy string`.
  - `test_negatives` return `None`: `Use pnpm, not npm.`, ``tests need `STRIPE_KEY` from the team vault``, `API_KEY=<your key>`, `API_KEY=${API_KEY}`, `AUTHOR=jane`, `3f2a91c`, a 40-character hex sha, a UUID, `feature-JIRA-1234-add-login-flow-v2`, `src/components/ButtonGroup2.tsx`, `the token is stored in the vault`, `useMemoizedCallbackHandler2`, `2026-12-08T20:20+01:00`, `t-9m4d`.
  - `test_label_never_contains_value`: for every positive, the planted value is not in the label.
  - Added in PR 5: `test_random_keys_mostly_caught` and `test_programming_names_pass` (seeded catch rate and camelCase names), review-driven positives and negatives, and `EnvValuesTest` / `EnvValuesSecondReviewTest`: `.env` values found in every file shape, ordinary values never block, example files, skipped folders, symlinks, FIFOs, missing and unreadable files, the size cap, cache refresh, nothing written, printed or logged, and no value in any label or error.
- [x] **Step 2:** Run `python3 -m unittest tests.test_secretgate -v`. Expected: FAIL (module missing).
  Result (2026-12-12): failed with `ModuleNotFoundError: No module named 'project_memory.secretgate'`.
- [x] **Step 3:** Implement `find_secret`.
- [x] **Step 4:** Run both test commands, then `./check`. Expected: tests PASS; `./check` reports PASS for `no secrets` (other lines may fail until Task 16).
  Result (2026-12-12): both pass; `./check` reports PASS for `no secrets`. Agreed with the person before the PR:
  - high entropy: the rule above missed 36–45 % of plain random 24–40 character keys (too few digits), and the planned `fake_secret("random")` test failed about one run in three. A run now counts when its entropy is ≥ 3.7 and either its digit share is ≥ 15 % **with digits in at least two groups** (a single trailing year or version, as in `cartThemeGroup2001`, stays a name), or its character type (lowercase, uppercase, digit) changes at ≥ 50 % of adjacent pairs. Measured on seeded samples: misses drop to about 9 % (24 characters), 6 % (32) and 4.5 % (40); none of 5 000 generated camelCase and PascalCase names is flagged. Known false positives: a few names made of many 2–4 letter words, such as `PyMockCharPseudoDevFileIO`.
  - `fake_secret("random")` now alternates lowercase, uppercase and digits, so the positive test is the same on every run; `test_random_keys_mostly_caught` measures plain random keys with a fixed seed.
  Added in PR 5 beyond the rules above, for the person to confirm in review:
  - fewer false positives without weakening the gate: token prefixes must start a word (`task-…`, `disk-…` never match); a bearer token needs a digit or an uppercase letter; values that look up a variable (`process.env.X`, `os.environ[...]`, `secrets.X`) and `{{ … }}` count as placeholders; a closing bracket is kept when it closes something in the value, so `${API_KEY}` stays a placeholder.
  - more leaks caught: names are also split on camelCase (`clientSecret`, `apiKey`), plurals such as `TOKENS` count, and PGP key blocks count.
  After the first independent review (fixed in PR 5; the plan rules above stay as written where the person did not decide):
  - leaks fixed: `--db-pass=…` and other flags; `x['password'] = …` and `os.environ["API_KEY"] = …`; `NAME ?= …`, `+=` and `:=`; a no-break space after `=`; URLs with an empty user (`redis://:…@host`); `password is: …` and `password => …`; `BEARER` in capitals; `$NAME` is a placeholder only in its uppercase variable form, so a password starting with `$` counts; `changeme` and `example` are placeholders only as whole words (`…7EXAMPLE` yes, `MyExample…` no); runs of `x` or `*` only when they are at least a third of the value.
  - false positives fixed: `${VAR:-default}` and `${VAR:?message}` are placeholders; a value on the next line is no longer read, so `password:` followed by a YAML key passes.
  - left as the plan says at that point, the person not having decided: names written as one word (`PGPASSWORD`, `DBPASS`) are not split (since decided, see the third round below); lowercase words joined by `-` or `_` (`project-specific`, `tenant_id`) and names, paths and code (`GITHUB_TOKEN`, `~/.aws/credentials`, `getpass.getpass()`) after a secret name or keyword are still refused.
  Decided by the person on 2026-12-12: the gate also compares text with the values of the project's `.env` files, in memory only (rule **Values from `.env`** above; Global Constraints and design §6 updated).
  Decided by the person on 2026-12-12, third round: one-word names (`PGPASSWORD`, `DBPASS`, `SECRETKEY`, `AUTHTOKEN`) and short passwords count (rules **Assignment** and **Short passwords** above), without new false positives for ordinary programming names; for camelCase names, a last word such as `Handler` or `Expiry` stops the name counting (added in PR 5 by me, not asked for: for the person to confirm); `.env` values are kept in memory without the file contents; if the check cannot finish, nothing is saved (`secret check failed`); a missing `.env` file is fine. Still as the plan says: names, paths and code after a secret name or keyword (`SECRETS_DIR=/run/secrets`, `password = getpass()`, `token_type: Bearer`) are refused.
  After the third independent review (fixed in PR 5, within the person's third-round request): exceptions such as `BYPASS` also inside `cacheBypass`; camelCase secret words count anywhere unless the last word is a tail (`secretKeyBase` counts again); short passwords depend on the kind of password name, so test passes, render passes, code arguments, Title-case prose and `PWD` no longer count, while `DB_PASSWORD: hunter`, `PASSWORD = kitten` and JSON numbers now do; `.env`: unclosed quotes and lines inside quoted values are read, dotted passwords are kept, overlong lines and folder errors other than permission fail the check, unreadable folders are watched, crowded folders are probed by name, values of removed files are dropped and kept out of `re`'s cache.
  After the second independent review (fixed in PR 5, all within the `.env` rule): matching at word edges; secret names must end in a secret word and locations are skipped; the mixed-type test needs ≥ 5 type changes; folders and files opened without following links at any level; caps raised to 5 000 folders and written down; BOM, stray quotes, escaped quotes, backtick quotes, `export<TAB>`, words of spaced values and URL passwords handled; the cache compares file contents, so a same-size edit or a newly readable file is seen (changed in the third round: it compares inode, size, mtime and ctime, and keeps no contents); non-`str` text raises before any value is read (changed in the third round: it returns `secret check failed`).
  Decided by the person on 2026-12-12, fourth round: a short `.env` value of one character type after a password name counts, as rule **Short passwords** reads `NAME=value`, with no exceptions for common or default passwords (`postgres`, `admin`): `REDIS_PASSWORD=willow` blocks `willow` but not `willows`; `DB_HOST=postgres` still never blocks. After the fourth independent review: one word of a spaced value (`"change me later"`) still needs two types, as inline text does; a value of symbols only (`DB_PASSWORD=----`) counts, as it already does inline, left for the person to decide.
- [x] **Step 5:** Commit: `feat: add secret gate for everything the plugin saves`.

### Task 4: Paths and shell command matching

**Files:**
- Create: `solution/lib/project_memory/patterns.py`, `tests/test_patterns.py`

**Interfaces:**
- Produces:
  - `to_project_path(root: str, path: str) -> Optional[str]` — `realpath` of both, POSIX path relative to `root`; `None` outside it.
  - `glob_match(pattern: str, rel_path: str) -> bool` — `**` any depth including none, `*` and `?` within a segment, `{a,b}`; a trailing `/` means `/**`; `dir/**` also matches `dir`.
  - `Segment` dataclass: `tokens: list[str]`, `op: str` (operator before it: `""`, `&&`, `||`, `;`, `|`, `&`), `env: list[str]` (names of leading `NAME=value` assignments; values dropped).
  - `split_commands(command: str) -> list[Segment]` — drops heredoc bodies and the wrappers `sudo`, `env`, `command`, `time`, `nohup`, `exec`; recurses into `bash|sh|zsh -c '<cmd>'`; `[]` when the command cannot be parsed.
  - `Action` frozen dataclass `kind: str` (`edit` | `bash`), `pattern: str`; `parse_action(text: str) -> Action` (backticks stripped; `ValueError` when invalid).
  - `match_tokens(pattern: list[str], tokens: list[str]) -> bool` — a `*` token matches zero or more tokens; any other token matches one token with `fnmatch.fnmatchcase`.
  - `action_matches(action: Action, tool_name: str, tool_input: dict, root: str) -> bool` — `edit` against `Edit`/`Write` `file_path` and `NotebookEdit` `notebook_path`; `bash` against any segment of a `Bash` `command`.
  - `requirement_matches(requirement: Action, tokens: list[str]) -> bool` — `match_tokens` with a trailing `*`, so `bash make lint` is met by `make lint --fix`.
  - `requirement_in_chain(segments: list[Segment], index: int, requirement: Action) -> bool` — an earlier segment joined to `index` only by `&&` meets it.
  - `is_catch_all(action: Action) -> bool` — `bash` patterns made only of `*` tokens; `edit` patterns made only of `*`, `**` and `/`.

- [ ] **Step 1: Write the failing tests:**
  - `test_glob_match`: (`src/generated/**`, `src/generated/a/b.ts`) True; (`src/generated/**`, `src/generated`) True; (`*.md`, `docs/a.md`) False; (`**/*.md`, `a.md`) True; (`src/**/*.{ts,tsx}`, `src/x/y.tsx`) True; (`src/pages/checkout/`, `src/pages/checkout/index.tsx`) True.
  - `test_to_project_path`: absolute inside → relative; `../x` → `None`; a symlink pointing outside → `None`; spaces kept.
  - `test_split_commands`: `make lint && git commit -m 'x; y'` → `["make","lint"]` with op `""` and `["git","commit","-m","x; y"]` with op `&&`; `FOO=1 sudo npm i` → tokens `["npm","i"]`, env `["FOO"]`; `bash -c 'npm install'` → `["npm","install"]`; `echo "unterminated` → `[]`; `cat > n.md <<'EOF'\nnpm install\nEOF\nls` → only `["cat",">","n.md"]` and `["ls"]`.
  - `test_match_tokens`: (`npm *`, `npm install`) True; (`npm *`, `pnpm install`) False; (`npm *`, `npm`) True; (`git push * main *`, `git push origin main`) True; (`git push * main *`, `git push origin feature`) False; (`make lint`, `make lint-fix`) False.
  - `test_action_matches`: `edit src/generated/**` matches `Edit` and `Write` on `<root>/src/generated/x.ts` and `NotebookEdit` on a notebook there; not `Read`; not a path outside the root.
  - `test_requirements`: `requirement_matches` of `bash make lint` on `make lint --fix` True; `requirement_in_chain` True for `make lint && git commit -m x`, False with `;` or `||`.
  - `test_is_catch_all`: `bash *`, `bash * *`, `edit **`, `edit **/*` True; `bash npm *`, `edit src/**` False.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_patterns -v`. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement. Heredocs: find delimiters with `<<-?\s*(['"]?)(\w+)\1` and drop the following lines up to the delimiter line; then tokenize with `shlex.shlex(command, posix=True, punctuation_chars=True)` and `whitespace_split = True`; a `ValueError` gives `[]`.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: add path globs and shell command matching`.

### Task 5: Validation and duplicate detection

**Files:**
- Create: `solution/lib/project_memory/validate.py`, `solution/lib/project_memory/dedupe.py`, `tests/test_validate.py`, `tests/test_dedupe.py`

**Interfaces:**
- Consumes: `Entry` (Task 2), `find_secret` (Task 3), `parse_action`, `is_catch_all`, `match_tokens` (Task 4).
- Produces:
  - `validate.Invalid(ValueError)`.
  - `validate.Scope` dataclass `kind: str, values: list[str]`; `parse_scope(text: str) -> Scope` — `project` | `paths <glob>, …` | `task <keyword>, …` | `moment <action>`; backticks stripped.
  - `validate.Condition` dataclass `kind: str, args: list[str], evidence: Optional[Condition] = None`; `parse_until(text: str) -> Condition` — `date YYYY-MM-DD` | `merged <branch> [into <base>]` | `exists <path>` | `missing <path>` | `session [<id>]` | `confirm "<event>" [· evidence: <condition>]`; backticks stripped.
  - `validate.validate_entry(entry: Entry, root: Optional[str] = None) -> None` — raises `Invalid` whose message names the field; `root` is passed to `find_secret`.
  - `dedupe.normalize(text: str) -> str`; `dedupe.compare(text: str, candidates: list[tuple[str, str]]) -> tuple[list[str], list[str]]` → (duplicate refs, overlapping refs).

Checks in `validate_entry`: id format and prefix; kind, lifetime and mode values (`event` has no lifetime, `applies`, `until` or `guard`; a `lesson` is permanent); title 3–200 characters; `why` 1–300 (when empty, the message says to use `not stated` if no reason was given); `by` ≤ 80; `temporary` exactly when `until` is set, and `until` parses; `requires` only with a `moment` scope; `guard` parses, is not a catch-all and never matches `project-memory`; path globs relative and without `..`; `find_secret` on every text field → `Invalid("<field> contains a secret (<label>)")`.

Duplicate: equal after `normalize` (lowercase; backticks, punctuation and extra spaces removed), or the same set of backticked spans and a `difflib.SequenceMatcher` ratio ≥ 0.9. Overlap, when not a duplicate: a shared backticked span, or Jaccard ≥ 0.5 on words of 3+ letters minus a short stopword list.

- [ ] **Step 1: Write the failing tests:** the §4 example entry passes; one failing case per check, asserting the field name in the message; a `why` containing `fake_secret("github")` → message contains `secret` and not the value; `parse_until` for every form, including the §4 example with its backticks; `compare("Use pnpm, not npm.", [("CLAUDE.md:3", "Use pnpm not npm")])` → duplicates `["CLAUDE.md:3"]`; ``compare("Run `make test` before pushing", [("x", "Run `make lint` before pushing")])`` → no duplicate, overlap `["x"]`; `compare("Use pnpm for installs", [("CLAUDE.md:3", "Use yarn for installs")])` → overlap `["CLAUDE.md:3"]`; `compare("Run tests with make test", [("x", "Never edit vendor/")])` → `([], [])`.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_validate tests.test_dedupe -v`. Expected: FAIL.
- [ ] **Step 3:** Implement both modules.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: validate entries and detect duplicates`.

### Task 6: Git helpers and end conditions

**Files:**
- Create: `solution/lib/project_memory/gitinfo.py`, `solution/lib/project_memory/conditions.py`, `tests/test_gitinfo.py`, `tests/test_conditions.py`

**Interfaces:**
- Consumes: `Condition` (Task 5).
- Produces:
  - `gitinfo.git(root: str, *args: str, timeout: float = 3.0) -> Optional[str]` — stripped stdout, `None` on any failure.
  - `gitinfo.head(root) -> str` (short sha, or `"none"`); `user_name(root) -> str` (`""` when unset); `default_base(root) -> str` (`main`, else `master`, else `""`); `ref_exists(root, ref) -> bool`; `is_ancestor(root, ref, base) -> Optional[bool]`; `merge_commit_mentioning(root, branch, base) -> str` (short sha or `""`, fixed-string match); `renames(root, limit: int = 200) -> list[tuple[str, str, str]]` — `(sha, old, new)`, newest first, staged renames first with sha `staged`; `all_files(root) -> list[str]` — tracked plus untracked-not-ignored, or without git a walk of at most 20 000 files.
  - `conditions.Verdict` dataclass `state: str` (`active` | `ended` | `confirm`), `evidence: str = ""`; `conditions.evaluate(cond: Condition, root: str, today: date) -> Verdict`.

Rules: `date` ends when `today` is after it. `merged`: base defaults to `default_base`; branch an ancestor of base → `ended`, evidence `merged into <base> (<merge commit, or branch tip>)`; branch gone and a merge commit names it → `ended`; branch gone otherwise → `confirm`, evidence `branch <b> no longer exists`; no git → `active`, evidence `git unavailable`. `exists` and `missing` end when true. `session` is `active` here. `confirm` → `confirm` with its evidence's text when the evidence condition is `ended`, else `active`.

- [ ] **Step 1: Write the failing tests:** in a `TempProject`: a branch merged with `--no-ff` → `ended`, evidence contains the merge commit's sha; unmerged → `active`; squash-merged then deleted → `confirm`; `confirm` whose evidence is met → `confirm`; date yesterday → `ended`, today → `active`; `exists` and `missing`; after a committed `git mv a.txt b.txt`, `renames` contains `(<sha>, "a.txt", "b.txt")`; a staged `git mv` appears with `staged`. In `TempProject(git=False)`: `head` → `"none"`, `merged` → `active` with `git unavailable`, `all_files` lists files by walking.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_gitinfo tests.test_conditions -v`. Expected: FAIL.
- [ ] **Step 3:** Implement both modules.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: add read-only git helpers and end conditions`.

### Task 7: Instruction files, stale references, in-place replacement

**Files:**
- Create: `solution/lib/project_memory/instructions.py`, `solution/lib/project_memory/references.py`, `tests/test_instructions.py`, `tests/test_references.py`

**Interfaces:**
- Consumes: `to_project_path` (Task 4), `Entry` (Task 2); git data is passed in by callers.
- Produces:
  - `instructions.InstructionLine` dataclass `file: str, lineno: int, text: str, base: str, scoped: bool = False` — `text` without indent, list marker or trailing space; `base` is the folder its paths are relative to (`""` for root files and everything under `.claude/`, the folder of a nested `CLAUDE.md`); `scoped` for files under `.claude/rules/` whose front matter has `paths:`.
  - `instructions.find_instruction_files(root: str, nested: bool = True) -> list[str]` — `CLAUDE.md`, `.claude/CLAUDE.md`, nested `CLAUDE.md` when `nested` (from `git ls-files`, else a walk skipping `.git node_modules .venv venv dist build vendor __pycache__ .claude/project-memory`, at most 5 000 folders), `.claude/rules/**/*.md`, `AGENTS.md` only when there is no `CLAUDE.md`, then `@path` imports to depth 4. Imports outside the project, and imports named `.env*`, `*.pem`, `*.key`, `id_*` or containing `credential` or `secret`, are skipped. Never `CLAUDE.local.md`.
  - `instructions.read_lines(root: str, files: list[str]) -> list[InstructionLine]` — skips front matter, fenced code and HTML comments; decodes with `errors="replace"` (for reading only, never written back); accepts CRLF.
  - `instructions.replace_line(root: str, file: str, old: str, new: str) -> None` — only files named `CLAUDE.md` among `find_instruction_files`; `old` equals the `text` of exactly one line; works on the raw bytes, so every byte outside the replaced line, invalid UTF-8 included, is unchanged; keeps indent, list marker and line ending; atomic, with a content check; raises `NotFound`, `Ambiguous`, `Refused`.
  - `references.RefSource` dataclass `where: str, text: str, base: str, since: str = ""` (`where` like `CLAUDE.md:12` or `[t-9m4d]`; `since` a commit, `""` for no limit); `sources_from_lines(lines) -> list[RefSource]`; `sources_from_entries(entries) -> list[RefSource]` (the title, `since` = the entry's commit).
  - `references.Finding` dataclass `where, ref, problem, suggestion`; `references.extract_refs(text: str) -> list[tuple[str, str]]` (kinds `path`, `script`, `target`); `references.check_refs(root: str, sources: list[RefSource], renames: list[tuple[str, str, str]], files: list[str]) -> list[Finding]`.

References: backticked spans and Markdown link targets. A path contains `/` or ends in a common source extension, has no spaces, is not a URL and has no glob characters; it resolves against `base`, then the root. Scripts: `npm run X`, `npm test`, `pnpm [run] X`, `yarn [run] X`, `bun run X`, skipping package-manager built-ins (`install i ci add remove uninstall update exec dlx init publish login version x create`), checked against `package.json` `scripts`. Targets: `make X`, checked against `^X\s*:` in `Makefile`. A missing path gets `renamed to <new> in <sha>` from `renames` newer than `since` (all of them when `since` is `""` or not listed), else `found at <path>` for a unique basename match in `files`.

- [ ] **Step 1: Write the failing tests:** discovery order and the `AGENTS.md` fallback; an import inside the project is followed, `@../x` and `@.env` are not; front matter and fenced code skipped; `scoped` set for a rules file with `paths:`; a CRLF file with non-ASCII text and one invalid byte parses; `replace_line` keeps `- ` and `\r\n` and leaves the invalid byte unchanged, byte for byte; two identical lines → `Ambiguous`; `.claude/rules/a.md` and `CLAUDE.local.md` → `Refused`; ``extract_refs("Run `npm run test:unit` then `make lint`; see `scripts/deploy.sh`")`` → `[("script","test:unit"), ("target","lint"), ("path","scripts/deploy.sh")]`; a missing script → problem `missing script`; a committed rename → `renamed to bin/deploy.sh in <sha>`; a plain `mv` → `found at bin/deploy.sh`; globs and URLs never reported.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_instructions tests.test_references -v`. Expected: FAIL.
- [ ] **Step 3:** Implement both modules.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: read instruction files and detect stale references`.

### Task 8: Guards from clear written rules

**Files:**
- Create: `solution/lib/project_memory/clearrules.py`, `tests/test_clearrules.py`

**Interfaces:**
- Consumes: `InstructionLine` (Task 7), `find_secret` (Task 3).
- Produces: `clearrules.DerivedGuard` dataclass `file: str, lineno: int, text: str, guard: str, requires: str = ""`, with property `key` = `"w-"` + the first 8 hex digits of SHA-1 of `file + "\n" + text`; `clearrules.derive_guards(lines: list[InstructionLine]) -> list[DerivedGuard]`.

Grammar, one sentence at a time (split on `.`, `;`, `!` or `?` followed by a space or the end):
- Skip lines containing a secret, and sentences containing `unless`, `except`, `if`, `when`, `without`, `forget` or `hesitate`.
- `never | do not | don't | must not | mustn't` + `edit | modify | change | touch | delete | remove` + exactly one backticked path → `edit <path>` (a folder → `<path>/**`), prefixed with `base` unless it already starts with it.
- The same opener + `run | use | install` + exactly one backticked command → `bash <command> *`.
- The same opener + `push` + `to` + one backticked branch → `bash git push * <branch> *`.
- `` use `A` `` + `, not | instead of | rather than` + `` `B` `` → `bash B *`.
- `` run `X` before committing | pushing | `Y` `` and `` before committing | pushing | `Y`, run `X` `` → guard `bash git commit *`, `bash git push *` or `bash Y *`, requires `bash X`.
- Lines with `scoped` set give only `edit` guards.

- [ ] **Step 1: Write the failing tests** (one assertion per row):

| Line | Guard | Requires |
|---|---|---|
| ``Never edit files in `src/generated/`.`` | `edit src/generated/**` | |
| ``Do not modify `package-lock.json`.`` | `edit package-lock.json` | |
| ``Don't use `npm`; use `pnpm`.`` | `bash npm *` | |
| ``Use `pnpm` instead of `npm`.`` | `bash npm *` | |
| ``Run `make lint` before committing.`` | `bash git commit *` | `bash make lint` |
| ``Never push to `main`.`` | `bash git push * main *` | |
| ``Never edit `README.md`.`` in `api/CLAUDE.md` | `edit api/README.md` | |

  Nothing derived from: ``Don't forget to run `make lint`.``, ``Never edit `config.yml` unless the schema changes.``, ``Prefer `pnpm` over `npm`.``, `Keep functions small.`, `Do not use mocks in integration tests.`, and ``Never run `npm`.`` in a scoped rules file.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_clearrules -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `derive_guards`.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: derive guards from clear written rules`.

### Task 9: Session state, cues and failure fingerprints

**Files:**
- Create: `solution/lib/project_memory/state.py`, `solution/lib/project_memory/cues.py`, `tests/test_state.py`, `tests/test_cues.py`

**Interfaces:**
- Consumes: `Segment` (Task 4).
- Produces:
  - `state.SessionState.open(root: str, session_id: str)` — context manager: takes `.state/<id>.lock` (flock, 1 s), loads `.state/<id>.json` (missing or corrupt → fresh), yields the state, and saves atomically on exit only when something changed. On lock timeout it yields a fresh state and saves nothing. Ids outside `[A-Za-z0-9_-]{1,100}` are replaced by their SHA-1.
  - Fields: `prompt_seq: int`, `cue_seq: int`, `cue_kinds: list[str]`, `recorded_seq: int`, `stop_asked_seq: int`, `shown: dict[str, list[str]]` (agent key, `main` or the payload's `agent_id`, → rule keys), `req_done: dict[str, float]` (requirement pattern → time), `last_edit: float`, `failures: list[dict]` (`fp`, `exit`, `at`; last 20), `nudged: list[str]`, `pending: dict[str, list[str]]` (`tool_use_id` → rule keys; last 50), `pending_removed: dict[str, list[str]]` (`tool_use_id` → instruction lines an edit removes; last 20), `digest_ids: list[str]`, `cache: dict`.
  - Methods: `was_shown(agent, key) -> bool`, `mark_shown(agent, keys) -> None`, `reset_shown() -> None`, `cached(name: str, paths: list[str], compute: Callable[[], Any]) -> Any` (recomputes when any path's `(mtime_ns, size)` changes; results JSON-serialisable).
  - `state.ProjectState` — `.state/project.json`; `load(root)`, `save()`; callers hold the store lock. Fields: `last_digest_at: str`, `reported: dict[str, str]` (finding key → fingerprint), `allow_once: dict[str, float]` (rule key → expiry).
  - `state.prune(root: str, max_age_days: int = 7) -> int` — deletes session `.json` and `.lock` files older than that; never `project.json`, `.lock` or `.gitignore`.
  - `cues.detect(prompt: str) -> list[str]` — a subset of `decision`, `condition`, `correction`; whole words, case-insensitive.
  - `cues.workflow_key(segment: Segment) -> Optional[str]`; `cues.fingerprint(segments: list[Segment]) -> Optional[str]`; `cues.related(failed: str, succeeded: str) -> bool`.

Cue phrases. Decision: `from now on`, `going forward`, `always`, `never`, `don't`, `do not`, `we use`, `let's use`, `let's go with`, `we decided`, `we agreed`, `decided to`, `switch to`, `instead of`, `prefer`, `stop using`, `no longer`, `remember`. Condition: `until`, `for now`, `temporarily`, `for this session`, `today only`, `once it's merged`, `after the release`. Correction: `i told you`, `i already said`, `as i said`, `we said`, `that's wrong`, `not what i asked`, `you broke`, `should have`, `stop doing`, `you keep`, `did it again`. Never a cue: `never mind`, `don't worry`, `don't know`, `don't think`, `do not worry`.

Workflow keys: the program, plus its subcommand when it has one, for `pytest`, `tox`, `nox`, `jest`, `vitest`, `mocha`, `go`, `cargo`, `npm`, `pnpm`, `yarn`, `bun`, `npx`, `make`, `just`, `gradle`, `./gradlew`, `mvn`, `tsc`, `eslint`, `ruff`, `flake8`, `mypy`, `black`, `prettier`, `alembic`, `docker compose`, `docker-compose`, `python -m <module>`, `python manage.py <command>`; leading env names are kept as `NAME=` (`DJANGO_SETTINGS_MODULE= pytest`). A fingerprint joins a command's workflow keys with ` && `. `related` is true when the fingerprints differ and share a word other than `npm pnpm yarn bun npx make just python python3 -m run docker compose`; so a test that fails and then passes after a code fix gives no nudge.

- [ ] **Step 1: Write the failing tests:** state round trip; corrupt JSON → fresh; nothing written when nothing changed; two processes each incrementing `prompt_seq` 20 times through `open` → 40; session id `../../x` stays inside `.state/`; `prune` deletes a 10-day-old session file (`os.utime`) and keeps a new one and `project.json`; `cached` recomputes only after the file changes; `detect("Fix the login bug")` → `[]`; `detect("never mind, try again")` → `[]`; `detect("From now on use pnpm")` → `["decision"]`; `detect("Leave checkout alone until the redesign ships")` → `["condition"]`; `detect("I told you not to edit vendor")` contains `correction`; `workflow_key` gives `pytest` for `pytest -x`, `npm test` for `npm test`, `make test` for `make test`, `None` for `ls`; `related` is true for (`npm test`, `pnpm test`), (`pytest`, `python -m pytest`), (`make test`, `make db-up && make test`), (`pytest`, `DJANGO_SETTINGS_MODULE= pytest`) and false for (`pytest`, `pytest`), (`npm test`, `npm run build`).
- [ ] **Step 2:** Run `python3 -m unittest tests.test_state tests.test_cues -v`. Expected: FAIL.
- [ ] **Step 3:** Implement both modules.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: add session state, cues and failure fingerprints`.

### Task 10: The `project-memory` CLI

**Files:**
- Create: `solution/lib/project_memory/cli.py`, `solution/lib/main.py`, `solution/bin/project-memory` (mode 755), `tests/test_cli.py`

**Interfaces:**
- Consumes: Tasks 2–9.
- Produces:
  - `cli.run(argv: list[str], stdin: str, env: dict[str, str], cwd: str) -> tuple[int, str]` — exit code and output.
  - `solution/lib/main.py`: puts its own folder first on `sys.path`; on Python < 3.9 a hook exits 0 silently and the CLI prints `project-memory: Python 3.9 or newer is required` and exits 1; `main.py cli <args>` → `cli.run`; `main.py hook <event>` → `hooks.main(event)` (Task 11).
  - `solution/bin/project-memory`: `#!/bin/sh`; without `python3` it prints `project-memory: python3 not found` to stderr and exits 1; else `exec python3 -I "$(dirname "$0")/../lib/main.py" cli "$@"`.

Input is `key: value` lines on stdin, one field per line, the call style confirmed in Task 1 (`project-memory add <<'EOF'` … `EOF`); a list field repeats its key, one item per line; blank lines and unknown keys are errors (exit 2). One JSON object, as the argument after the subcommand or on stdin starting with `{`, is accepted the same way (`list` and `check` take none). The tables below name the fields. Exit codes: 0 done, 2 invalid input, 3 duplicate or overlap, 1 anything else, including a memory file with problems (named in the output). `line` is the exact text of an instruction line, as `InstructionLine.text` gives it.

| Subcommand | Input | Effect | Output |
|---|---|---|---|
| `add` | `rule`, `why`, `applies` (`project`), `until`, `requires`, `guard`, `by`, `distinct_from` (`[]`) | a decision in `temporary.md` when `until` is set, else in `permanent.md` | `added <id> to <file>` |
| `learn` | `rule`, `why`, `verified`, `applies` | a lesson in `permanent.md`, `by` = `Claude (verified)` | `added <id> to permanent.md` |
| `broke` | `id`, or `file` + `line`; `guard` and `requires` when the entry or line has none | violations + 1, mode `block`; for a line, a new `guard` entry with `source` = `<file> › "<line>"` | `violation recorded; <id> now blocks` |
| `replace` | `target` (an `id`, or `{file, line}`), `rule`, `why` | an entry: the new one takes its place and the old one moves to history with `replaced by`; a line: `replace_line` plus an event | `replaced <ref>; old text moved to history` |
| `end` | `id`, or `{file, line}`; `why` | an entry moves to history with `ended: <now> · <why>`; a line: an event dismissing its derived guard | `ended <ref>` |
| `allow` | `id` or a derived key, `why` | `allow_once[key]` for 10 minutes, plus an event | `allowed once: <key>` |
| `list` | — | active entries, one `format_rule` line each, plus ` · <applies>` | lines |
| `check` | — | file problems, stale references, rules awaiting confirmation | lines, or `ok` |

`by` defaults to `gitinfo.user_name`, else `person`; `at` = `model.now_iso()`; `commit` = `gitinfo.head`. `add`, `learn` and `replace` compare the new rule with active entries and instruction lines (refs `[<id>]` or `<file>:<lineno>`): a duplicate → exit 3; an overlap not in `distinct_from` → exit 3; both list the refs. `until: "session"` is stored as `session <PROJECT_MEMORY_SESSION>`, or as `date <today>` without it. Every write passes `validate_entry` and goes through `Store`; history only through `Store.append`. Event titles: `Replaced a line in <file>`, `Dismissed the guard for a line in <file>`, `Allowed [<key>] once`, and `Removed a line from <file> (direct edit)` (Task 13); `source` = `<file> › "<old line>"`, `replaced by` = the new line.

- [ ] **Step 1: Write the failing tests** (through `cli.run` in a `TempProject`): `add` writes an entry with `by` `Test User`, the HEAD sha and an `at` matching `^\d{4}-\d\d-\d\dT\d\d:\d\d[+-]\d\d:\d\d$`; `key: value` stdin, a JSON argument and JSON stdin give the same entry; an apostrophe, double quotes and non-ASCII in `rule` round-trip; with `user.name` set empty in the repo, `by` is `person`; `until` → `temporary.md`; a `rule` containing `fake_secret("slack")` → exit 2, output has `secret` and not the value; a duplicate of a `CLAUDE.md` line → exit 3 naming `CLAUDE.md:<n>`; an overlap → exit 3, and 0 with `distinct_from`; `learn` → kind `lesson`; `broke` by id → `violations 1`, mode `block`; `broke` on a clear `CLAUDE.md` line → a `g-` entry with `source`; `replace` of an entry and of a `CLAUDE.md` line (changed in place, event in history); `end` moves an entry to history; `end` on a line records a dismissal; `allow` sets `allow_once`; `until: "session"` without the session variable → `date <today>`; `add` while `permanent.md` has conflict markers → exit 1 naming the file, bytes unchanged; `solution/bin/project-memory list` through `subprocess` with `PROJECT_MEMORY_ROOT` → exit 0.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_cli -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `cli.py`, `main.py` and the launcher; `chmod 755 solution/bin/project-memory`.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: add the project-memory CLI`.

### Task 11: Hook dispatcher: session start, prompts, stop, session end

**Files:**
- Create: `solution/lib/project_memory/hooks.py`, `solution/lib/project_memory/deliver.py`, `solution/hooks/run` (mode 755), `tests/test_deliver.py`, `tests/test_hooks_session.py`

**Interfaces:**
- Consumes: Tasks 2–10.
- Produces:
  - `deliver.digest(rules: list[Entry], ended: list[Entry], attention: list[str]) -> str` — `Project memory:`, then `Rules:`, `Ended since last session:` and `Needs attention:` (≤ 3) sections, ≤ 12 lines in all; when rules don't fit, the last rule line is `… and <n> more: project-memory list`; `""` when all three are empty.
  - `deliver.match_task(entries, prompt) -> list[Entry]`, `deliver.match_path(entries, rel_path) -> list[Entry]`, `deliver.match_moment(entries, tool_name, tool_input, root) -> list[Entry]`.
  - `hooks.handle(event: str, payload: dict, env: dict[str, str], now: datetime) -> Optional[dict]` — events `session-start`, `user-prompt-submit`, `pre-tool-use`, `post-tool-use`, `post-tool-use-failure`, `stop`, `session-end`; tool events return `None` until Task 12.
  - `hooks.main(event: str) -> int` — reads stdin JSON, calls `handle`, prints `json.dumps(result)` when not `None`; any exception → 0, no output.
  - `solution/hooks/run`: `#!/bin/sh`; `command -v python3 >/dev/null 2>&1 || exit 0`; `exec python3 -I "$(dirname "$0")/../lib/main.py" hook "$1"`.

Behaviour (context goes out as `hookSpecificOutput` with `hookEventName` and `additionalContext`):
- `session-start`: `prune`. Load the three files; each file with problems → one attention line naming it, and its entries are skipped. Temporary entries: `ended` → history with `ended: <now> · <evidence>`; `confirm` → attention `Rule [<id>] may have ended (<evidence>); ask the person before relying on it.` `session <id>` entries whose session state file is missing or older than 24 hours → history, `ended: <now> · session ended`. Cache `find_instruction_files` and `gitinfo.head` in `session.cache`. Stale references (instruction lines and active entries, with `gitinfo.renames` and `all_files`), persisted guards whose source line is gone or changed, and instruction files over 200 lines → attention, each once per fingerprint (`ProjectState.reported`, keyed by file content hash and `HEAD`), worded as a proposed fix: ``CLAUDE.md:12 refers to `scripts/deploy.sh`, which is missing (renamed to bin/deploy.sh in 3f2a91c). Propose replacing the line (project-memory replace).`` Digest rules: active `applies: project` entries except kind `guard`; ended: history entries ended after `last_digest_at`. Mark digest rules shown; save `digest_ids` and `last_digest_at`. Source `compact` → `reset_shown()` first; `resume` → only rules not in `digest_ids`, plus ended ones. With `CLAUDE_ENV_FILE` set, append `export PROJECT_MEMORY_ROOT=<root>` and `export PROJECT_MEMORY_SESSION=<id>`, values `shlex.quote`d. Output only when the digest is not empty.
- `user-prompt-submit`: `prompt_seq += 1`; cues → `cue_seq = prompt_seq` and `cue_kinds`. Context: task-scoped rules not yet shown (≤ 3, then marked shown) and, with cues, `Project memory: this message may state a <kinds joined with " or ">. If it should outlast this session, record it (skill: remember).`
- `stop`: `stop_hook_active` → `None`. When `cue_seq > recorded_seq` and `cue_seq != stop_asked_seq`: `stop_asked_seq = cue_seq`, return `{"decision": "block", "reason": "Project memory: the person's last message may have stated a <kinds>, and nothing was recorded. If it should outlast this session, record it now (skill: remember). Otherwise finish without comment."}`.
- `session-end`: entries with `until: session <this id>` or a bare `session` → history, `ended: <now> · session ended`.

- [ ] **Step 1: Write the failing tests:** with 20 project rules the digest has ≤ 12 lines and its rules end with `… and <n> more`; `guard` entries never appear in the digest; an ended rule is listed once under `Ended since last session`, then not again; the `confirm` attention line; a stale reference reported once, and again only after the file changes; a file with conflict markers gives one attention line and none of its entries; `compact` resets `shown`; `resume` lists only new rules; env-file lines written and quoted; an orphaned `session <id>` rule is ended; `user-prompt-submit` delivers a task rule once and adds the nudge only with cues; `stop` blocks once, never with `stop_hook_active`, never when `recorded_seq == cue_seq`; `session-end` ends only this session's rules; `hooks.main` with garbage stdin returns 0 and prints nothing; session start in `TempProject(git=False)` works; a read-only memory folder → no output, exit 0.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_deliver tests.test_hooks_session -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `deliver.py`, the session events in `hooks.py`, and `hooks/run`; `chmod 755 solution/hooks/run`.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: add session, prompt, stop and end hooks`.

### Task 12: Guards at tool time: violations and blocks

**Files:**
- Create: `solution/lib/project_memory/enforce.py`, `tests/test_enforce_guards.py`
- Modify: `solution/lib/project_memory/hooks.py` (tool events)

**Interfaces:**
- Consumes: Tasks 2–11.
- Produces: `enforce.Outcome` dataclass `decision: str = "none"` (`none` | `pause` | `block` | `ask`), `reason: str = ""`, `context: str = ""`; `enforce.pre_tool(root: str, session: SessionState, payload: dict, now: float) -> Outcome`; `enforce.post_tool(root, session, payload, now) -> Outcome`; `enforce.post_tool_failure(session, payload, now) -> None`. `hooks.handle` passes `now.timestamp()`, holds `SessionState.open` around each call, and takes the store lock (`timeout=0.5`) only to write.

Rule keys are entry ids or derived guards' `key`. Guards come from active entries in files without problems, and from `derive_guards` over the cached instruction files (through `session.cached`), minus lines dismissed in history and lines already persisted as a `g-` entry (matched by `source`).

`pre_tool`, in order (Task 13 adds steps 1 and 6):
2. Candidates: guards whose action matches.
3. Requirement already met (`req_done[requires] > last_edit`, or `requirement_in_chain`) → drop.
4. Relevance, for the remaining candidates only: temporary → `conditions.evaluate`; `ended` → move to history and drop; `confirm` → mark. A persisted guard whose `source` line no longer exists unchanged → drop, with a context note once per session. A valid `allow_once` → consume and drop; if the lock times out, honour it without consuming.
5. A candidate in mode `block`: marked `confirm` → `ask`, reason `Project rule [<key>] may have ended (<evidence>): <title>. Allow this action? If the rule no longer applies, ask Claude to end it.`; otherwise `block`, reason ``Blocked by project rule [<key>]: <title> — <why> (<by>, <date>; <source>). Broken <n> time(s) before. Run `<requires without "bash ">` first. To lift it, ask the person (project-memory end or allow).``, leaving out empty parts.
7. Remind-mode candidates → `pending[tool_use_id] = keys`; `none`.

`post_tool`:
- Any tool with `pending[tool_use_id]` → violation. A stored guard: `violations += 1`, mode `block`. A derived guard: a new `g-` entry (`by: written rule`, `source: <file> › "<text>"`, `violations 1`, mode `block`, commit from the last `HEAD` in `session.cache`). On `LockTimeout` it stays pending. Context: `This action broke project rule [<key>]: <title> (<source>). Undo it unless the person asked for it; the next attempt will be blocked.`
- `Edit`, `Write`, `NotebookEdit`: `last_edit = now`.
- `Bash`: every known requirement a segment meets → `req_done[requires] = now`.

Hook output: `pause` and `block` → `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": <reason>}}`; `ask` → the same with `"ask"`; `context` → `additionalContext` under the event's own `hookEventName`.

- [ ] **Step 1: Write the failing tests** in `tests/test_enforce_guards.py`:
  - ``Never edit `src/generated/`.`` in `CLAUDE.md`: the first `Edit` there → no decision; `post_tool` context contains `broke project rule`; `permanent.md` has a `g-` entry with `violations 1`; the second `Edit` → `deny` whose reason contains the line and `CLAUDE.md`.
  - ``Run `make lint` before committing.``: `git commit -m x` without lint → allowed, violation recorded; the next commit → `deny` containing ``Run `make lint` first``; after a successful `make lint` → allowed; after a later `Edit` → required again; `make lint && git commit -m x` → allowed.
  - A temporary block-mode rule whose branch is merged → no block, entry moved to history; a `confirm` rule whose evidence is met → `ask`.
  - A persisted guard whose `CLAUDE.md` line changed → no block. `allow` → one action allowed, the next blocked.
  - `pnpm install` never matches `bash npm *`; `npm install` inside a heredoc body never matches; `echo "unterminated` never blocks; a file outside the project never matches.
  - Guards from a memory file with conflict markers never block.
  - No output ever has `permissionDecision` `allow`.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_enforce_guards -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `enforce.py` and wire the tool events in `hooks.handle`.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: record violations and block repeated ones`.

### Task 13: Tool-time delivery, instruction edits and lessons

**Files:**
- Modify: `solution/lib/project_memory/enforce.py`, `solution/lib/project_memory/hooks.py`
- Create: `tests/test_enforce_delivery.py`

**Interfaces:**
- Consumes: `enforce` and `Outcome` (Task 12); `fingerprint`, `related` (Task 9); `check_refs` (Task 7); `dedupe.compare` (Task 5).

`pre_tool` additions:
1. `Edit` or `Write` on an instruction file: build the file as it will be after the edit. An added line with a secret (`find_secret(line, root)`) → `block`, reason `would write a secret (<label>) into <file>`. An added line that duplicates another instruction line or an active entry → `block`, reason `duplicates <ref>`. Otherwise the lines the edit removes go to `pending_removed[tool_use_id]`.
6. Store rules not yet shown for this agent → `pause`, reason `Project memory, before this action:` plus ≤ 3 `format_rule` lines (a rule marked `confirm` adds ` — may have ended (<evidence>); ask the person`); mark them shown. Store rules here are `moment` rules and lessons whose action matches, `paths` rules for a `Write` that creates a file, and guards from the store. Derived guards never pause.

`post_tool` additions:
- `Read`: `paths` rules matching the file and not yet shown (≤ 3) → context; mark them shown.
- `pending_removed[tool_use_id]` → one history event per line: `Removed a line from <file> (direct edit)`, `why: not recorded (direct edit)`. A `Write` that creates a `CLAUDE.md` adds it to the cached instruction files.
- `Bash` whose first segment runs `project-memory` (by basename) with `add`, `learn`, `broke`, `replace`, `end` or `allow` → `recorded_seq = cue_seq`.
- `Bash` whose fingerprint is `related` to a recorded failure, once per pair → context ``Project memory: `<failed>` failed earlier (exit <n>) and `<succeeded>` just worked. If this shows how the project must be run, record a lesson (skill: remember).``
- `Bash` with an `mv`, `git mv`, `rm` or `git rm` segment → `check_refs` on the cached instruction lines, with renames taken from the command (no git); findings not yet reported this session → context.

`post_tool_failure`: a `Bash` command with a workflow fingerprint → append `{fp, exit, at}`, `exit` from a leading `Exit code N` in `error`.

- [ ] **Step 1: Write the failing tests** in `tests/test_enforce_delivery.py`:
  - A store moment rule: paused once, not again; with its requirement already met → no pause. A lesson on `bash pytest *`: paused once.
  - A `paths` rule: delivered on the first `Read` of a matching file only, never for other files; a `Write` creating a file in scope → paused once.
  - Rules shown in the digest never pause; after `compact` they can.
  - An instruction-file `Edit` adding `fake_secret("aws")` → `deny`, the reason without the value; adding a duplicate line → `deny`; replacing a line → one history event holding the old line.
  - `npm test` fails, then `pnpm test` succeeds → one nudge; `pytest` fails, then succeeds → none.
  - A successful `project-memory add` → `recorded_seq == cue_seq`; a failed one (through `post_tool_failure`) doesn't count.
  - `mv scripts/deploy.sh bin/deploy.sh` while `CLAUDE.md` names the old path → context naming `CLAUDE.md` and `bin/deploy.sh`, once.
  - After these runs no state file contains a full command line with its arguments, a prompt, or a secret value used in the test.
- [ ] **Step 2:** Run `python3 -m unittest tests.test_enforce_delivery -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the additions.
- [ ] **Step 4:** Run both test commands. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: deliver scoped rules, check instruction edits, nudge lessons`.

### Task 14: Plugin wiring, skill and contract tests

**Files:**
- Create: `solution/hooks/hooks.json`, `solution/skills/remember/SKILL.md`, `tests/test_contract.py`
- Modify: `solution/.claude-plugin/plugin.json`

**Interfaces:**
- Consumes: `solution/hooks/run` (Task 11), `solution/bin/project-memory` (Task 10), the `allowed-tools` form and call style confirmed in Task 1.

`hooks.json`: top-level `"hooks"`; per event one command hook, `sh "${CLAUDE_PLUGIN_ROOT}/hooks/run" <event-arg>`, with the timeouts from Global Constraints; matchers `PreToolUse` `Bash|Edit|Write|NotebookEdit`, `PostToolUse` `Read|Edit|Write|NotebookEdit|Bash`, `PostToolUseFailure` `Bash`.

`SKILL.md` front matter: `name: remember`; `description: Record a project decision, rule, correction or verified fix so later sessions follow it. Use when the person states a lasting preference or constraint, sets a temporary rule with an end condition, corrects a repeated mistake, or a failure was fixed and verified.`; `allowed-tools` pre-approving `add`, `learn`, `broke`, `list` and `check`. Body, ≤ 60 lines: what to record and what not (one-off instructions); one example per subcommand in the confirmed call style; the `applies`, `until`, `requires` and `guard` syntax; on a correction, `broke` the rule when it is recorded or written, else `add` it with a `guard` and then `broke` it; secrets by name and location only, never values; never invent a `why`; `end`, `replace` and `allow` only when the person asks.

`plugin.json` description: `Project memory for Claude Code: remembers decisions with who, when and why, applies rules where they belong, ends them when they stop being true, and blocks repeated violations.`

- [ ] **Step 1: Write the failing tests** in `tests/test_contract.py` (subprocess on `solution/hooks/run` in a `TempProject`): every event with a synthetic payload exits 0 and prints nothing or one JSON object with the documented keys; garbage stdin → exit 0, no output; `hooks.json` parses, has `hooks`, and names existing files; `hooks/run` and `bin/project-memory` are executable; the median of 5 `pre-tool-use` runs is under 150 ms (printed; the design target is 50 ms).
- [ ] **Step 2:** Run `python3 -m unittest tests.test_contract -v`. Expected: FAIL (no `hooks.json`).
- [ ] **Step 3:** Write `hooks.json`, `SKILL.md` and the `plugin.json` description.
- [ ] **Step 4:** Run both test commands, `claude plugin validate solution`, and `git ls-files -s solution/hooks/run solution/bin/project-memory`. Expected: PASS; no validation errors; both files `100755`.
- [ ] **Step 5:** Commit: `feat: wire hooks and the remember skill into the plugin`.

### Task 15: Scenario runs with Claude Code

**Files:**
- Create: `tests/scenarios/make_sample.sh`, `tests/scenarios/run.sh` (both mode 755), `tests/scenarios/README.md`

- [ ] **Step 1:** `make_sample.sh <folder>`: a git repo with `package.json` (scripts `test`, `lint`), a `Makefile` (`lint`, `test`), `src/generated/x.ts`, `src/pages/checkout/index.tsx`, `scripts/deploy.sh`, a `redesign-checkout` branch, and a `CLAUDE.md` with ``Use `yarn` for packages.``, ``Never edit `src/generated/`.``, ``Run `make lint` before committing.`` and ``Deploy with `scripts/deploy.sh`.``
- [ ] **Step 2:** `run.sh <folder> <prompt> [allowed tool …]`: runs `claude -p` in `<folder>` with the environment and flags of `./try-plugin` and prints the reply; extra arguments go to `--allowedTools` and stand in for the person approving a prompt. Samples live in `$SCRATCH/samples/`, never in the repo. If `claude` refuses to start inside a Claude Code session, run it from a separate terminal.
- [ ] **Step 3:** `README.md`: for each of S1–S13, the prompts per session, the steps between sessions (such as renaming `scripts/deploy.sh` or merging the branch), the pass check (a file to inspect or a reply to expect), and a control run with an unrelated task; a results table with 3 runs and the control per scenario, and the measured hook latency.
- [ ] **Step 4:** Run every scenario 3 times from a fresh sample, each session fresh. A failure becomes a failing unit test in the owning module, then a fix; that scenario then reruns 3 times. Expected: 13 of 13 pass 3 of 3, and no control run shows the rule.
- [ ] **Step 5:** Commit `tests/scenarios .worklog/` and any fixes: `test: add scenario runs and record results`.

### Task 16: README and hand-in checks

**Files:**
- Modify: `README.md` (replace), `.claude-plugin/marketplace.json`

- [ ] **Step 1:** Ask the person for the owner name or handle for `marketplace.json`, and whether to keep the plugin name `never-say-it-twice` (a new name changes both manifests).
- [ ] **Step 2:** Replace `README.md`: what the plugin does (the six goals, one line each); install (`/plugin install <name> --marketplace <owner>/<repo>`); requirements (`python3` ≥ 3.9, `git`); what it writes where (the §4 table and the env-file lines); network calls: none; model calls: none; the secret policy; how to lift a block or end a rule; how to remove its files. The first line is not `# Never say it twice`.
- [ ] **Step 3:** Run `./check`. Expected: no `FAIL`.
- [ ] **Step 4:** Commit `README.md .claude-plugin/ .worklog/`: `docs: replace README with plugin documentation`.
