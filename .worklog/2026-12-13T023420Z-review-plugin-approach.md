# Review of the proposed plugin approach

**Their words:**

> Before we put together the implementation plan, I'd like to discuss how we should build this plugin.
>
> I'm thinking of using Python 3.9+ with just the standard library. I'd like to avoid external dependencies, databases, network requests and additional model calls. Claude should understand decisions and corrections, while Python handles validation, storage, matching and enforcement.
>
> I'd prefer to keep project memory in readable Markdown files, with separate files for permanent rules, temporary rules and history. For runtime state, small JSON files ignored by Git should be enough.
>
> We could use Claude Code hooks and a skill to capture decisions, bring back relevant instructions and prevent repeated mistakes.
>
> I'd also like to keep Git operations read-only. I'm considering using `git blame` to understand when individual instructions were last changed. Do you think it's worth using here, or would a simpler Git-based approach be enough?
>
> For security, I want to collect as little data as possible. I'm considering pattern matching, entropy checks and comparing sensitive values from project `.env` files in memory only. I'd like your opinion on the trade-offs of this approach. Secrets should never be stored or exposed.
>
> We should also preserve manual edits, avoid duplicate or conflicting instructions and only block actions when there's clear evidence that a rule applies.
>
> Overall, I want to keep things simple, reliable and focused on the six core requirements.
>
> Please review these decisions against the starter kit and official Claude Code documentation. Challenge anything you disagree with and point out anything important I might have missed.
>
> Keep it brief. Let's just discuss the approach for now, without creating any design documents, implementation plans or writing code.

**What I did:**

- I started four helper agents to read web pages: the official Claude Code docs on hooks, plugins, memory and skills, and the four Proxify guide pages the brief links. They reported back. I sent the hooks helper a follow-up to confirm the points it had only summarised, and it confirmed them from the page. I used their reports and did not read the pages myself.
- I checked local versions: Claude Code 2.1.346, the Homebrew python3 (3.14.5) and the system python3 (3.9.6).
- I reviewed their approach against the starter kit and those docs. I agreed with Python 3.9 stdlib, the Claude/Python split, read-only git and blocking only on clear evidence, with tweaks. I pushed back on splitting memory files by lifetime: I suggested splitting by scope, using CLAUDE.md and `.claude/rules` as Claude Code loads them. I also pushed back on relying on the skill alone to capture decisions: I suggested hooks that detect and nudge. I suggested skipping `git blame`, gave trade-offs for the secret checks, and listed points they had missed.
- I saved their stated constraints to my memory for later sessions.
- As they asked, I wrote no code, no design document and no plan.

**Files changed:** `.worklog/2026-12-13T023420Z-review-plugin-approach.md` (this entry).

**Where it stands:** Discussion. Waiting for them to decide on the open points (file layout by scope, skipping blame, the mix of secret checks) before planning.
