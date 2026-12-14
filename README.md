# Duyun – Never Say It Twice

A Claude Code plugin that gives Claude a project memory. While you work, it records the rules you agree on, along with who said them, when and why. It brings each rule back only in the folder, command or task it belongs to. It ends temporary rules when their condition is met and flags instructions that went stale when the code moved. When a rule keeps getting broken, it blocks the action. It never keeps a secret.

Plain Python 3.9+ (standard library only), Claude Code hooks, one skill and a small CLI. It makes no network calls and no model calls, and needs no dependencies or database.

## Install

In Claude Code:

```
/plugin install never-say-it-twice --marketplace eibrahimli/duyun
```

Or in two steps: `/plugin marketplace add eibrahimli/duyun`, then `/plugin install never-say-it-twice@never-say-it-twice`. Restart Claude Code afterwards.

Needs `python3` 3.9 or later on `PATH` (macOS's `/usr/bin/python3` works). Git is optional: without a repository, the features that need git stay quiet.

To try it from a clone without installing: `./try-plugin ~/some-project`.

## What it does

| Job | How |
|---|---|
| **Remember what was agreed, and why** | When you state a decision or correct Claude ("from now on…", "we decided…", "no, use…"), a hook nudges Claude to use the `remember` skill. The skill records the rule with the `nsit` CLI: title, reason, who decided (named in the conversation, else `git config user.name`), date and commit. A later session gets it back when it matters. |
| **Apply a rule only where it belongs** | Each rule has a scope: `global`, path globs, command globs or prompt keywords. Path-scoped rules arrive when Claude reads a matching file, before it edits. Command rules arrive with the command, keyword rules with your prompt. Global rules arrive at session start and again after `/compact`. A rule with paths never shows outside them. |
| **Know when a rule stops applying** | Temporary rules carry an `until:`: `merged redesign -> main`, `exists <path>`, `missing <path>`, `date 2026-12-31`, `session` or `manual`. A merge ends a rule only on commit-ID evidence: the branch's own commit inside the target, never just a new empty branch. A merge made between sessions counts too. The ended rule moves to `history.md` with that evidence. At session start, references to renamed or deleted files and to missing `package.json` scripts and `make` targets are flagged with the rename's commit or a close name, and Claude proposes fixing the line in place. |
| **Learn from what went wrong** | When a command fails and a different command does the same job (`npm test` fails, `pnpm test` passes; `make test` fails, `make test ENV=test` passes), Claude is asked once to record an advisory lesson. Next time, the lesson is shown when that command comes up. It reminds at most once and never blocks. |
| **Keep the instructions clean** | Before adding, `nsit similar` compares the new rule with memory and with `CLAUDE.md` lines, and labels each match (same or different scope, opposite, different values). A rule that means something else is added with `--distinct`. A contradiction replaces the old rule (`nsit replace`), which moves to history. `CLAUDE.md` text is never copied into memory: a rule cites `FILE:LINE`. |
| **Stop a rule being broken again** | Rules with a breaking action (`forbid` a command or path, or `requires` a command after the last edit, such as lint before `git commit`) pause the first unseen attempt and show the rule. After one confirmed violation they block. Clear written prohibitions in `CLAUDE.md` (``Never run `npm publish`.``) are enforced as they stand, with no correction needed. Other lines can be adopted with `nsit adopt`. One approved exception (`nsit allow`) lets exactly one action through. |

## What it writes, and where

Everything goes into the project you work in:

```text
.claude/project-memory/
  permanent.md      rules with no end condition
  temporary.md      rules with an until: condition
  history.md        ended, replaced and expired rules and exceptions used, with reason and evidence (append-only)
  .state/           runtime JSON, ignored by git through its own .gitignore ("*")
    state.json      violations, branch observations, derived-rule records, caches: IDs, hashes, counts, no rule text
    session-*.json  per-session record of rules shown, last edit and failures, deleted when the session ends
    lock            lock file for every memory and state write
```

The three Markdown files are plain text: one `## R-xxxxxx: title` block per rule. You can read them, edit them by hand, review them in a PR and commit them, so teammates get the same rules. Text outside the rule blocks is kept as written. A damaged or conflicted file is reported, never overwritten.

Outside the project, it writes only two lines, `export NSIT_PROJECT_ROOT='…'` and `export NSIT_SESSION_ID='…'`, to the session environment file that Claude Code provides at session start (`CLAUDE_ENV_FILE`). They are how `nsit`, run from Claude's shell, finds the project root and knows which session it is in. `NSIT_SESSION_ID` ties an `until: session` rule to the session that recorded it. That rule is shown, listed (`nsit list`) and matched (`nsit similar`) only in that session, and ends when it ends. In your own terminal, where `NSIT_SESSION_ID` isn't set, `nsit list` shows every rule, other sessions' included. It never edits `CLAUDE.md` or any other instruction file itself. To fix a stale line, it prints the edit for Claude to propose to you.

## What needs your approval

- `nsit replace`, `nsit end` and `nsit allow` ask through Claude Code's own "Do you want to proceed?" dialog, marked `[plugin:never-say-it-twice]`, in every permission mode. Press Esc and nothing changes. In headless `claude -p` runs, the dialog can't be answered, so these are refused.
- Claude edits memory files only through `nsit`. Edit, Write and shell writes to `.claude/project-memory/` are denied.
- `nsit add`, `similar`, `list`, `keep`, `adopt` and `breach` run without a prompt; the skill allows them.

## Secrets

Nothing it keeps between sessions may contain a secret.

- Detectors: known key formats, URLs with a password, passwords typed into commands (`mysql -pPW`, `curl -u user:PW`, `sshpass -p`, `redis-cli -a`, `--password PW`), values after words such as password or token, high-entropy strings, and your `.env` values.
- Every write is checked first: the CLI input, rule text, reasons and evidence. A hit refuses the whole write, and the message names only the detector or the `.env` key, never the value. If the check itself fails, nothing is written.
- Claude's Edit, Write and NotebookEdit calls on instruction files (`CLAUDE.md`, `.claude/rules/`, and private ones such as `CLAUDE.local.md`) are checked too, and denied if the new text holds a secret.
- If a secret reaches a memory file another way (a hand edit, a git merge), it is reported at the next session start or stop, with the file, line and detector. That rule stops being shown, and the file is never rewritten behind your back.
- **Why it reads `.env`:** to recognise your real values, including short ones such as a 6-digit PIN, that no pattern would catch. It reads `.env` and `.env.*` files (not `*.example`, `*.sample` or `*.template`) at most 3 folders deep, fresh on each check. Values stay in memory for that check only, and are never logged, printed, cached or stored.
- Private instruction files (`CLAUDE.local.md` in any letter case, git-ignored instruction files, and your user-level `~/.claude/CLAUDE.md` and `~/.claude/rules/`) are never read, copied, edited or enforced by the plugin.

No network calls: the plugin never connects anywhere. Git is used read-only (`--no-optional-locks`, with a timeout, never `fetch`).

## The `nsit` CLI

Claude runs it through the skill: Claude Code puts the plugin's `bin/` on Claude's shell `PATH`. You can run it yourself too, from the project, as `<plugin folder>/bin/nsit`.

```text
nsit add [--distinct ID|FILE:LINE]       a rule as key: value lines on stdin
nsit similar TEXT                        what is already close
nsit list                                active rules
nsit replace ID|FILE:LINE                replace a rule (approval)
nsit end ID --reason TEXT                end a rule, keeping it in history (approval)
nsit allow ID                            one exception, this session (approval)
nsit adopt ID|FILE:LINE                  give a rule or a CLAUDE.md line a forbid or requires
nsit breach ID                           you say it was broken: it blocks from now on
nsit keep ID                             silence a "may be over" notice until the evidence changes
```

```bash
nsit add <<'EOF'
title: Use pnpm, not npm
why: the repo uses pnpm-lock.yaml; npm writes a second lockfile
keyword: install
command: npm *
forbid_command: npm *
EOF
```

Keys: `title`, `why`, `by`, `global`, `path`, `command`, `keyword`, `forbid_path`, `forbid_command`, `requires`, `ref`, `until`, `enforce` (`advisory` for lessons). Exit codes: 0 done, 1 refused (the message says why), 2 usage error.

## Limits

- **Shell writes bypass path rules and edit tracking.** `sed -i`, `echo >` and the like aren't matched against `forbid` path globs, and don't count as an edit for `requires`. Only Edit, Write, NotebookEdit and `git add` do. Shell writes to the memory files themselves are recognised and denied. A `git add` of files Claude already edited with its own tools isn't a new edit; anything else staged is.
- **A required command must prove it succeeded.** It must run alone or before `&&`. Piped (`npm run lint | tail`) or after `;`, its exit status is hidden, so it doesn't count, and the block message says so.
- **Lessons come from clear evidence only.** The failure must be visible: an exit status, or, for a command piped into `tail`, `head`, `cat` or `tee`, a known failure marker in its output (make, npm, pnpm and yarn errors, "command not found"). The fix must be proven: an exit status, or a piped `make` whose output isn't sent to a file, since make always prints a marker when it fails. A piped `npm test | tail` proves nothing, because npm prints no error when a script fails. The fix must do the same job: same subcommand with another runner (`npm test` → `pnpm test`), or with a `VAR=value` added (`make test ENV=test`). A different command that happens to work isn't recognised; you can still say it, and Claude records it.
- **Clear written rules follow one strict pattern:** never, don't, do not or must not, then a backticked command or path, with no condition after it. ``Never run `npm install` unless…`` isn't enforced automatically; adopt it with `nsit adopt CLAUDE.md:N`. A written command also covers it with arguments, but not other spellings (`npm i`).
- **Matching is by glob and keyword, not meaning.** A rule shows when its path, command or keyword comes up, so a task described in other words may not bring it. Path-scoped rules arrive when Claude reads a file there.
- **Approvals need an interactive session.** In headless `-p` runs, `replace`, `end` and `allow` are always refused.
- `claude plugin validate` warns that claude.ai's plugin directory refuses plugins with files in `bin/`. That applies to a claude.ai directory submission only. The marketplace install in Claude Code loads `bin/nsit`.

## This repo

```text
solution/          the plugin: hooks/, skills/remember/, bin/nsit, lib/nsit/ (Python package)
.claude-plugin/    marketplace manifest (installs solution/)
tests/             unit tests (unittest), run on /usr/bin/python3 3.9 and the newest python3: dev/test
dev/               test runner and the hook probe used to check Claude Code's real behaviour
docs/              implementation plan, decisions and the verified hook behaviour
try-plugin         Claude in another project with only this plugin loaded
check              plugin validation checks
.worklog/          work log, one entry per reply
```

Every job was checked end to end in real Claude Code sessions, headless and interactive, on a demo project of our own. The runs, results and bugs they found are in `.worklog/`.
