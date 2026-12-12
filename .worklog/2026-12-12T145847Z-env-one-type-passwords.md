**Their words:**

> Let's go with Option 2. Even common passwords like `postgres` or `admin` can be real credentials, so I'd rather avoid making exceptions for them.
>
> If `postgres` is used as a password, we should protect it. If it's just a database host, it should be fine.
>
> Please update the plan and tests accordingly, run an independent review and update the existing PR. Don't merge or start Task 4 yet.

**What I did:**

- I kept the code change from the last turn: a short `.env` value of one character type counts after a password name, as inline `NAME=value` does (`REDIS_PASSWORD=willow`, `DB_PASSWORD=postgres`); a word before `PASS` still needs two types. I removed a helper that became unused.
- I changed the two tests that pinned `DB_PASSWORD=postgres` as harmless: `postgres` as a host (`DB_HOST`, `PGHOST`) never blocks, as a password it does, and so does `ADMIN_PWD=admin`; `postgresql` does not.
- I updated the plan's `.env` rule and added a fourth-round decision note. Both test commands passed; `./check` shows no secrets (its only FAIL is the README brief). Committed and pushed as `feat: count one-type .env passwords after password names`.
- A fresh general-purpose subagent reviewed that commit read-only. It reported nothing important and five nits. I confirmed and fixed three: each word of a spaced value got the one-type rule (`"change me later"` blocked `change`), now they need two types as inline text does; a docstring said host names never count; missing tests (lowercase `password=`, Title case, `PWD=`/`PASS=` alone, spaced words). I checked the new test fails without the fix. I left lowercase quoted `password="willow"` (outside the plan, rare) and raised symbols-only values (`DB_PASSWORD=----`) for the person, since changing it would change the approved Short passwords rule.
- Both test commands passed again, the gate tests 20 times in a row, `./check` no secrets. Committed and pushed `fix: words of a spaced .env value still need two types`, and updated PR 5's body (round 4, the person's decisions, review 4 findings).

**Files changed:** `solution/lib/project_memory/secretgate.py`, `tests/test_secretgate.py`, `docs/implementation-plan.md`, this entry.

**Where it stands:** done and pushed to PR 5; not merged, Task 4 not started. One open question for them: whether symbols-only values should count.
