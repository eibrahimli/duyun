---
name: remember
description: Use when the user states a decision, convention or correction for this project ("from now on", "always", "never", "don't", "we decided", "no, use…", "that's wrong"), when a different command fixed a failed one (a lesson), when a rule should end, or when a written project rule was broken. Records the rule with the nsit CLI so it comes back where it applies.
allowed-tools: Bash(nsit add *), Bash(nsit list), Bash(nsit similar *), Bash(nsit keep *), Bash(nsit adopt *), Bash(nsit breach *)
---

# Record a project rule

## When

- **Decision or correction:** the user says how things are done here from now on, or corrects you.
- **Lesson:** a command failed and a different command did the same job (`npm test` failed, `pnpm test` passed).
- **Ending:** a rule no longer applies. Ask the user first, then `nsit end ID --reason "..."`. When nsit says a temporary rule "may be over", ask the user: end it with their OK, or run `nsit keep ID` to silence the notice until the evidence changes.
- **Broken rule:** the user says a rule or a CLAUDE.md line was broken. See "Broken rule" below.

One-off instructions for the current task are not rules: skip them.

## How to write the rule

- `title:` one imperative sentence ("Use pnpm, not npm").
- `why:` the reason the user gave, or the one the failure showed.
- `by:` only if the user names who decided ("Jane decided"); otherwise leave it out and nsit fills it in.
- Scope, as narrow as it really is: `path:` globs (`src/**/*.ts`), `command:` globs (`npm *`) and 2–4 `keyword:` lines (words the user would type when it matters). `global: yes` only for rules that apply everywhere.
- `forbid_path:` / `forbid_command:` only for a clear action the rule rules out. `requires:` only for a command that must succeed after edits and before a `command:` in scope (`make test` before `git push`).
- `until:` for a rule that ends: `merged <branch> -> <target>` (a branch glob such as `feature/*`; leave out `-> <target>` for the default branch), `exists <path>` or `missing <path>` (committed or staged), `date YYYY-MM-DD` (ends the day after), `session` (this session only, until it ends or `/clear`) or `manual`. nsit fills in the target's commit and ends the rule itself once the evidence is clear.
- A rule limited in time without saying who it is for ("just for today", "for now", "this week"): ask the user once whether it is for only this session (`until: session`) or for the whole project until a date (`until: date`). A `date` or `merged` rule reaches every session and, once committed, teammates.
- **Lesson:** the failing executable and its subcommand only (`npm test`, `make build`) as `command:` and `forbid_command:`, plus `enforce: advisory`. Never copy other arguments: they may hold a password. If one mattered, describe it in words in `why:`. A glob without `*` matches only that exact command, not the fixed one. It reminds once and never blocks.
- Secrets: never write a secret value anywhere, private files included. Name the `.env` key that holds it instead ("the token in `.env` key `DEPLOY_TOKEN`"). Don't open or list `.env` to find the key: ask the user which key to name.

## Flow

1. `nsit similar 'use pnpm not npm'` (single quotes, no apostrophes inside). Read what is close.
2. Then one of:
   - nothing close: `nsit add`;
   - close but a different rule: `nsit add --distinct ID` (or `--distinct FILE:LINE`), one per candidate;
   - the new rule supersedes one: ask the user, and only with their explicit OK run `nsit replace ID` (or `nsit replace FILE:LINE`, which prints an edit to propose).
3. Send the rule as `key: value` lines in a quoted heredoc, one line per list item. Never JSON: Claude Code stops a heredoc with a brace next to a quote for approval.

```bash
nsit add <<'EOF'
title: Use pnpm, not npm
why: the repo uses pnpm-lock.yaml; npm writes a second lockfile
keyword: install
keyword: dependency
command: npm *
forbid_command: npm *
EOF
```

A lesson:

```bash
nsit add <<'EOF'
title: Run tests with pnpm test, not npm test
why: npm test fails here because the workspace needs pnpm
command: npm test
forbid_command: npm test
enforce: advisory
EOF
```

## Broken rule

A clear written prohibition ("Never run `npm install`") is enforced already: nsit pauses, then blocks after it is broken once. For any other rule the user says was broken:

1. If it has no `forbid_*` or `requires` yet, give it one: `nsit adopt ID` (a memory rule) or `nsit adopt FILE:LINE` (an instruction line; nsit records a link, never the text), with `forbid_command:`, `forbid_path:` or `requires:` lines on stdin. For an instruction line with `requires:`, add the `command:` lines it must come before.
2. `nsit breach ID`: from now on nsit blocks its breaking actions.

```bash
nsit adopt CLAUDE.md:12 <<'EOF'
forbid_command: make deploy
EOF
```

When nsit blocks an action, tell the user the rule and why. Only if they explicitly approve an exception, run `nsit allow ID`: it lets one such action through, in this session only. Run that action alone, one per command: a command that does it twice is denied whole.

If nsit refuses, its message says why: fix the input or ask the user. Tell the user in one line what was recorded (the ID and title). `nsit list` shows the active rules.

## Always

- Get the user's explicit OK before `nsit replace`, `nsit end` or `nsit allow`.
- Name `.env` keys, never values; never put a secret into any file.
