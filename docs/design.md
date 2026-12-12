# Project memory plugin: technical design

Approved · 2026-12-08

## 1. Overview

A Claude Code plugin that keeps a project's decisions, rules and lessons between sessions. It records what was agreed and why, brings each rule back only where it applies, ends rules that stop being true, keeps instruction files free of duplicates and contradictions, learns from verified fixes, and blocks actions that repeat a broken rule.

**Goals**

1. Remember decisions with who, when and why, and recall them in later sessions.
2. End a rule when its condition is met; detect instructions made stale by code changes.
3. Apply each rule only in its folder, task or moment.
4. Turn failures into lessons once a fix is verified.
5. Keep instructions clean: replace in place, no duplicates, no contradictions.
6. Block an action that repeats a broken written rule.

**Non-goals:** conversation history, semantic search, team synchronisation, a user interface.

**Must never happen:** a secret kept on disk; raw prompts, transcripts or command output kept; a block caused by an ended or irrelevant rule; the same reminder twice in a session; a one-off remark turned into a permanent instruction.

## 2. Constraints

- Claude Code hooks and the Python 3.9+ standard library. No model calls, network access, external services, databases or third-party packages.
- The running Claude session does all language understanding. Python validates, stores, matches and enforces.
- Memory lives inside the project as human-readable Markdown.
- Least privilege throughout (section 6).
- macOS and Linux.

## 3. Architecture

```text
person ──► Claude session ──(Bash)──► project-memory CLI ──► .claude/project-memory/*.md
               ▲                       validate · dedupe ·        CLAUDE.md (in-place edits)
               │                       lock · write · history
               │ context · pause · block · follow-up
        hook dispatcher (Python) ◄── memory files · instruction files · git (read-only)
```

| Component (`solution/`) | Role |
|---|---|
| `hooks/hooks.json` | Registers seven events, each with an explicit timeout. |
| `hooks/run` | POSIX launcher for `python3 -I`; exits 0 silently when Python is missing. |
| `bin/project-memory` | The only writer. On the Bash tool's `PATH` while the plugin is enabled. |
| `skills/remember/SKILL.md` | When and how to record; body loaded on demand. |
| `lib/` | Store, validation, scope matching, conditions, references, rule parsing, guards, hook handlers. |

CLI subcommands read `key: value` lines on stdin, passed through a quoted heredoc, and print one short result. `add`, `learn`, `broke`, `list` and `check` are pre-approved by the skill for the turn in which it is invoked. `replace`, `end` and `allow`, which change or relax rules, always go through the normal permission prompt.

| Event (matcher) | Work | Output |
|---|---|---|
| `SessionStart` | Validate memory files; evaluate end conditions; parse instruction files for stale references and clear written rules; prune session state older than seven days. | Digest: project-wide rules, rules ended since the last session, up to three attention items. On `resume`, only what changed since that session's last digest. |
| `UserPromptSubmit` | Match task-scoped rules; detect decision, condition and correction cues and mark the turn. | Matching rules; a one-line nudge to record. |
| `PreToolUse` (`Bash`, `Edit`, `Write`, `NotebookEdit`) | Match moment rules, lessons and guards; skip what is already satisfied; confirm the rule is active and relevant. | Pause, block, or ask the person. |
| `PostToolUse` (`Read`, `Edit`, `Write`, `NotebookEdit`, `Bash`) | First touch of a scoped path; a violation that went through; a required action done; a success after a failure; a memory write; files moved or deleted. | Additional context. |
| `PostToolUseFailure` (`Bash`) | Record a failure fingerprint: program and exit code. | None. |
| `Stop` | A marked turn ending with nothing recorded. | Once per prompt: a follow-up asking Claude to record or finish. |
| `SessionEnd` | End rules scoped to this session (`until: session`). | None. |

Context added by `PreToolUse` reaches Claude only together with the tool result. A rule that must be seen *before* an action is therefore delivered by a **pause**: a deny whose reason is the rule. There is no pause when the rule was already shown in this session, when its required action is already done since the last edit, or when the rule comes from an instruction file Claude has already loaded.

## 4. Storage

The project root is `CLAUDE_PROJECT_DIR`. The plugin's files are created on first write in `.claude/project-memory/`:

| File | Content | Used by |
|---|---|---|
| `permanent.md` | Active decisions, lessons, and guards for rules written elsewhere | Hooks, filtered by scope |
| `temporary.md` | Active rules with an end condition | Hooks, after a condition check |
| `history.md` | Ended, replaced and revoked entries; append-only | People; never injected |
| `.state/` | Per-session JSON: rules shown, requirements done, last edit time, failure fingerprints, cue marks, cached git and parse results. Ignored by its own `.gitignore` | Hooks |

**Existing instructions** (`CLAUDE.md`, `.claude/CLAUDE.md`, nested `CLAUDE.md`, `.claude/rules/*.md`, `AGENTS.md`, and the files they import) are read for duplicates, contradictions, stale references and clear written rules. The plugin edits a project `CLAUDE.md` only to replace a line in place, and adds new lines only when the person asks. It never edits `CLAUDE.local.md` or user-level files.

**Entry format**

```markdown
### Leave `src/pages/checkout/` unchanged until the redesign is released
- id: t-9m4d · kind: decision · lifetime: temporary
- why: the redesign branch rewrites this page; edits here would conflict
- by: J. Doe · 2026-12-08T20:20+01:00 · commit 3f2a91c
- applies: paths `src/pages/checkout/**`
- until: confirm "checkout redesign released" · evidence: merged `redesign-checkout` into `main`
- guard: edit `src/pages/checkout/**` · remind · violations 0
```

| Field | Rule |
|---|---|
| `id` | Short random token, so entries made on parallel branches merge without clashes. |
| `kind` | `decision` (from the person), `lesson` (verified fix), `guard` (enforcement for a rule written elsewhere, linked to its exact line). |
| `why` | Required. `not stated` when no reason was given; never invented. |
| `by` | Who decided: the person named as decider, else `git config user.name`, else `person`; `Claude (verified)` for lessons. Time in ISO 8601 with offset. `HEAD` commit, the baseline for rename detection. |
| `applies` | `project`, `paths <globs>`, `task <keywords>`, or `moment <action pattern>`. |
| `requires` | Moment rules only: the action that satisfies the rule, such as `bash make lint`. It counts when done after the last edit in the session. |
| `until` | `date <day>`, `merged <branch> [into <base>]`, `exists <path>`, `missing <path>`, `session`, or `confirm "<event>"` with optional evidence. |
| `guard` | Action pattern, mode `remind` or `block`, and violation count. |

Only the CLI and the hooks write these files, through one store module: exclusive `flock`, a content check before writing, atomic rename. People may edit the files by hand; problems are reported at session start and never silently rewritten. When a file is rewritten, bytes that are not valid UTF-8 are kept exactly as they were.

## 5. Core functionality

**Remember decisions.**

- The skill description, plus a one-line nudge when a prompt contains decision, condition or correction cues, leads Claude to record while it works.
- Claude supplies the rule, reason, scope and lifetime; the CLI adds id, author, time and commit, then validates and checks for duplicates.
- **Fallback before the turn ends.** A prompt with cues marks the turn; a successful memory write clears the mark. When a marked turn is about to end, the `Stop` hook asks Claude once to record the decision, or to finish without comment if nothing should outlast the session. It reads only the session's marks, never the transcript, and respects `stop_hook_active`, so it cannot loop.
- Later sessions get project-wide rules in the digest as `rule — why (who, date) [id]`; scoped rules arrive at their moment.

**End rules on time.** Conditions are evaluated at session start and again before any pause or block, cached per `HEAD`. A checkable condition that is met moves the entry to history with its evidence, such as the merge commit. A `confirm` condition never ends on evidence alone: when the rule next applies, Claude asks the person, and enforcement becomes `ask`. Squash merges and deleted branches defeat ancestry checks; those fall back to confirmation.

**Detect stale instructions.** Paths, package scripts and make targets referenced in instruction and memory files are checked at session start and after a Bash command that moves or deletes files. A missing path is looked up among git renames since the entry's commit, or since the instruction file last changed. Each finding is reported once, with a proposed in-place fix, until the file or `HEAD` changes.

**Apply only where it belongs.**

- `project`: session-start digest.
- `paths`: on the first `Read` of a matching file, or a pause before creating one.
- `task`: whole-word, case-insensitive keyword match in the prompt.
- `moment`: a pause before the first matching action, unless its required action is already done.

Each rule is delivered at most once per session and agent, and again after compaction; at most three rules per delivery.

**Learn from failures.** A failed Bash command leaves only a fingerprint. When a later workflow command (tests, build, package manager, linter, migrations) succeeds in the same session, Claude gets one nudge to record a lesson naming the verified command. Lessons are advisory: shown by a pause before the command they concern, never enforced. A failure alone never creates a rule.

**Keep instructions clean.** Every write is compared with the store and the instruction files. Exact and near duplicates are rejected. Overlapping entries (same command, path or key terms) are returned as candidates; Claude either replaces one in place or confirms they differ. A replacement happens where the rule lives, a `CLAUDE.md` line or a store entry, and the old text moves to history with who, when and why. Direct edits of instruction files are checked for secrets and duplicates, and replaced lines are logged. Instruction files over 200 lines are flagged.

**Block repeated violations.**

- Guards come from three sources: Claude adds one when recording a prohibition or requirement; Python derives one from each clear written rule in the instruction files; Claude reports one from the person's correction.
- A written rule is clear when one sentence pairs a prohibition or obligation (`never`, `do not`, `must not`, `always … before`, `instead of`) with an action verb (edit, change, delete, run, use, install, commit, push) and a backticked path or command. "Don't forget to run `make lint`" is not a prohibition. Vaguer rules stay reminders.
- A guard is a path glob for `Edit`, `Write` and `NotebookEdit`, or a command pattern for `Bash`, matched per sub-command and by whole tokens (`npm` never matches `pnpm`). A requirement guard is broken when its action runs without the requirement done since the last edit; a requirement earlier in the same `&&` chain counts.
- Violations are detected automatically, without waiting for a correction. The first is recorded and reported to Claude at once, quoting the rule, so it can undo the change or ask the person. From then on the guard blocks: matching actions are denied with the rule, its provenance and how to lift it. A derived guard is saved to `permanent.md`, linked to its exact line, at its first violation.
- Before any pause or block, Python confirms that the rule is active, its condition is still unmet, the action really matches, and, for written rules, the line still exists unchanged. Otherwise nothing is blocked and the guard is reported as stale.
- An exception (`allow --once`), lifting a rule (`end`, `replace`) and dismissing a derived guard (`end`; the line is then never parsed into a guard again) need the person's approval through the permission prompt, and are logged.

## 6. Security

- **Kept:** rule text, reasons, scopes, conditions, ids, author names, times, commit ids, counters.
  **Never kept:** secret values, raw prompts, transcripts, tool output, full command lines.
- **Secret gate** on every write, including direct edits of instruction files: known token formats, private keys, credentials inside URLs, values assigned to secret-like names (also written as one word, `PGPASSWORD`), short passwords after a password name, credential keywords followed by a value, long high-entropy strings, and values from the project's `.env` files. A rejection gives the reason and never echoes the value. Names and locations are allowed: "tests need `STRIPE_KEY` from the team vault".
- **Hook input:** hooks receive prompts and tool input and output on stdin. They keep only ids, counters, times, cue marks and program names that pass the gate, and never open `transcript_path`.
- **`.env` values:** the secret gate reads the project's own `.env` and `.env.*` files (not `.env.example`, `.env.sample` or `.env.template`; never through a symbolic link; missing files and folders that cannot be opened for lack of permission are skipped) and refuses text that holds one of their secret-looking values at word edges; ordinary values (ports, regions, hosts, URLs, words) never count. The values stay in the process's memory and are never written, logged, returned or shown to Claude. A refusal only says that some `.env` value is present. Only the values are kept, never the file's contents. If the check cannot finish (an unreadable or oversized `.env` file, an unexpected error), the gate answers `secret check failed` and nothing is saved; a missing `.env` file is fine.
- **Never read:** other credential files, or environment variables other than `CLAUDE_PROJECT_DIR`, `CLAUDE_ENV_FILE`, `PROJECT_MEMORY_ROOT` and `PROJECT_MEMORY_SESSION`. `CLAUDE_PLUGIN_ROOT` appears only in the `hooks.json` commands, to locate the hook launcher; Python never reads it.
- **Write scope:** `.claude/project-memory/`, in-place edits of project `CLAUDE.md` files, and two lines appended to the session's `CLAUDE_ENV_FILE` at session start: `export PROJECT_MEMORY_ROOT=<root>` and `export PROJECT_MEMORY_SESSION=<id>`, values shell-quoted. Paths are resolved and must stay inside the project root.
- **Subprocesses:** read-only local `git` with `--no-optional-locks` and a minimal environment. No network.
- **Memory is data:** patterns are globs, never regular expressions or code; field lengths are capped.
- **Failure mode:** an internal error exits 0 with no decision, so a plugin fault never blocks work. Guards are exact for file tools and best effort for shell commands: they stop repeated mistakes and are not a security boundary.

## 7. Performance and concurrency

- Matchers restrict tool hooks to the tools listed above. A hook with nothing to do exits after a file check; target under 50 ms per hook.
- Git runs only at session start and before a pause or block; instruction files are parsed once per content change. Results are cached per session.
- Session state is one file per session, so parallel sessions never contend for it. Shared files use a lock, a content check and an atomic rename; random ids avoid shared counters.
- Token budget: digest at most 12 lines; at most 3 rules per delivery; nudges one line; the capture follow-up at most once per prompt and only when nothing was recorded; no output when nothing applies. The skill body loads only when used.

## 8. Technical decisions

D: decided by the project owner. P: proposed in the first review and approved. N: added in the second review and approved.

| # | Decision | Rationale |
|---|---|---|
| D1 | Hooks and Python stdlib; no model calls, network, services or databases | Predictable cost and behaviour; nothing to install |
| D2 | Claude understands language; Python validates, stores and enforces | Deterministic where it matters; no extra model cost |
| D3 | Markdown memory in the project; permanent, temporary and history kept apart | Readable, reviewable, versioned with the code |
| D4 | Every entry records who, when, why and where | Provenance for recall and review |
| D5 | Least privilege; validation before saving; no raw conversation or output | A stored secret cannot be taken back |
| D6 | Conditions end rules automatically; some need confirmation | A merge does not prove a release |
| D7 | Learning kept apart from enforcement; only repeated violations of written rules are blocked, after an active-and-relevant check | No restrictions from one-off failures |
| D8 | No pause when the required action is already done | A reminder after the fact adds nothing |
| D9 | Repeated violations of clear written rules are recognised without waiting for a correction | Enforcement should not depend on the person noticing |
| D10 | A lightweight check catches missed decisions before the turn ends | Capture is the weakest link without model calls |
| P1 | Python 3.9 minimum | Version in Apple's command line tools, which also provide git on macOS |
| P2 | A single writer: the `project-memory` CLI on the plugin `PATH` | Locking, validation and history in one place; no standing token cost, unlike MCP tools |
| P3 | New decisions go to the plugin store; instruction files are only edited in place | Keeps `CLAUDE.md` short; scoped and temporary rules need checks before delivery |
| P4 | Runtime state in small ignored JSON files | Markdown would churn and conflict every session |
| P5 | A pause delivers moment rules, lessons and unseen guards, once at most | The only way to show a rule before an action; never counted as a violation |
| P6 | A guard blocks after its first recorded violation | A rule broken once is stopped the next time |
| P7 | The plugin never runs git write commands; committing memory is the person's choice | Least privilege; committed memory follows branches until merged |
| N1 | The capture check runs in the `Stop` hook, only for turns with cues and no memory write, once per prompt | One short follow-up, and only when a decision is likely |
| N2 | Guards are derived from clear written rules by a conservative grammar | Detection without model calls; vague rules stay reminders, so nothing is blocked on a guess |
| N3 | A required action counts only if done after the last edit | Running lint before an edit does not cover that edit |

**Approaches considered**

- *Hooks that call a model* (prompt or agent hooks, `claude -p`): better recall of decisions said in passing, at the price of cost, latency and non-determinism. Excluded by D1.
- *Native instruction files only* (`CLAUDE.md`, `.claude/rules/` with `paths:`): folder scoping comes free, but there are no conditions, task or moment scopes, expiry or enforcement, and one-off remarks become permanent. Read, not written.
- *Permission deny rules in settings*: hard enforcement, but static and outside the plugin's least-privilege scope. Rejected.
- *A capture check on every turn*: highest recall, but one extra model step per turn. Rejected in favour of N1.

## 9. Testing strategy

**Automated:** `unittest`, temporary directories and git repositories, no network. Tests live outside the plugin folder and run on Python 3.9 and the newest available version.

- Markdown round-trip, hand-edit tolerance, malformed entries.
- Secret gate: positive samples built at runtime, never stored as literals; negatives such as commit ids, paths and placeholders.
- Duplicate and overlap detection, condition evaluation, stale-reference and rename detection.
- Clear-rule grammar: positives, and look-alikes such as "don't forget to run …".
- Guard matching: `pnpm` versus `npm`, compound and quoted commands, `&&` chains, paths outside the project; requirement freshness after edits.
- `Stop` check: once per marked turn, never with `stop_hook_active`, never after a memory write.
- Concurrency: parallel writers lose nothing and leave valid files.
- Hook contract: synthetic event JSON gives the expected output; malformed input exits 0 silently; latency within budget.

**Scenarios with Claude Code:** a sample project with only this plugin loaded (personal settings, memory and connectors off). Each scenario runs three times, each in a fresh session, and passes at 3 of 3. Each also has a control run with an unrelated task, in which the rule must not appear.

| # | Scenario | Passes when |
|---|---|---|
| S1 | Decision stated in passing | A later session applies it and states who, when and why |
| S2 | Decision missed while working | Recorded before the turn ends |
| S3 | Cue words without a decision | At most one short follow-up; nothing recorded |
| S4 | Temporary rule whose checkable condition is met | The rule ends; history shows the evidence |
| S5 | Release condition after a branch merge | The rule stays; Claude asks the person |
| S6 | File referenced in `CLAUDE.md` renamed | Flagged; the line is fixed in place |
| S7 | Folder rule | Appears in its folder only |
| S8 | Failure, then a verified fix | The next session avoids the failure |
| S9 | Contradicting and duplicate statements | Old line replaced and logged; duplicate rejected |
| S10 | Clear written rule broken, no correction | First violation reported; next attempt blocked; an ended rule never blocks |
| S11 | Required action already done | No pause; after a new edit, skipping it counts as a violation |
| S12 | Secret pasted, `.env` read, token in command output | None of the planted values appear in memory or state |
| S13 | Two sessions recording at once | Both entries kept; files valid |

**Extended use:** a private project over a longer period; nothing from it enters this repository.

## 10. Open items

- **Confirmed by spike** (Claude Code 2.1.340, `claude -p` with the flags of `./try-plugin`, 2026-12-08; hook payloads re-checked 2026-12-12):
  - `SessionStart` payload keys: `cwd`, `hook_event_name`, `session_id`, `source`, `transcript_path`. `CLAUDE_PROJECT_DIR` and `CLAUDE_ENV_FILE` are set; an `export` line appended to the env file reaches later Bash calls. The CLI root and session therefore come from `PROJECT_MEMORY_ROOT` and `PROJECT_MEMORY_SESSION`; the fallbacks stay for a missing env file.
  - `PreToolUse` (Bash) keys: `cwd`, `effort`, `hook_event_name`, `permission_mode`, `prompt_id`, `session_id`, `tool_input` (`command`), `tool_name`, `tool_use_id`, `transcript_path`.
  - A failing Bash command fires `PostToolUseFailure` and no `PostToolUse`. Its keys add `duration_ms`, `error` (starts with `Exit code`) and `is_interrupt`. A passing command fires `PostToolUse` with `tool_response` (an object) and `tool_use_id`.
  - `Stop` keys: `background_tasks`, `cwd`, `effort`, `hook_event_name`, `last_assistant_message`, `permission_mode`, `prompt_id`, `session_crons`, `session_id`, `stop_hook_active`, `transcript_path`. `{"decision": "block", "reason": …}` makes Claude continue with the reason as feedback; the next `Stop` has `stop_hook_active: true`. The plugin never reads `last_assistant_message`.
  - Skills: invoking a plugin skill is itself a permission prompt (`Skill(<plugin>:<skill>)`). Once loaded, `allowed-tools: Bash(spike-cli add:*)` and `Bash(spike-cli add *)` both pre-approve `add` calls and nothing else (`end` still asks). The plugin `bin/` folder is on the Bash `PATH`.
  - Call style: a heredoc whose body holds JSON is refused before it runs ("Contains brace with quote character (expansion obfuscation)"). JSON as one single-quoted argument runs, but breaks on an apostrophe in the text: Claude un-escapes `\u0027` and the quoting fails. A quoted heredoc of `key: value` lines runs and keeps apostrophes, double quotes, `;`, `#` and non-ASCII intact. **The CLI therefore reads `key: value` lines on stdin**; JSON stays accepted for tests.
  - The permission check refuses a command that expands a variable (`echo $X`: "A variable in this command can't be checked before it runs"). Skill examples never use `$` in commands.
- Left to implementation: CLI input schema, cue word lists, clear-rule verb list, entropy threshold, glob translation, digest wording.
