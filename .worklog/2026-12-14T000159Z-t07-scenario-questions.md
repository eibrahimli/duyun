# T07: questions about six scenarios

**Their words:**

> Let's say lint command is `pnpm exec lint. ` and it passes. will plugin still pause my commit ?
> If lint passes and I run true || git add ., will my lint result still count?
> If I edit a file, run make lint successfully and then commit, will the plugin pause me?
> If I run lint in web/ and then commit in api/, will the plugin ask me to run lint again?
> What happens if a rule is too long to fit in the pause message?
> Suppose I have a rule for api/** with the keyword "validation". Will it appear if I ask "Can't fix validation in api/x.ts, what's wrong?"

**What I did:**

- I answered each question with a probe in the scratchpad, driving the hooks the way the tests do. The last question I answered from the code.
- **Two bugs from today's second-review fixes:**
  - **Lint through `pnpm exec`:** `pnpm exec lint` never counts as run, because the new early-exit check treats the word `exec` anywhere as the shell's `exec`. So a commit is paused even after it passed.
  - **Apostrophes in prompts:** a prompt with two apostrophes ("Can't … what's") is read as one quoted span, so `api/x.ts` inside it is lost and the `api/**` rule doesn't appear.
- Confirmed as designed:
  - edit, `make lint`, commit gives no pause, and the rule comes with the result;
  - lint in `web/` and commit in `api/` pauses;
  - `true || git add .` counts as an edit, although git add didn't run (the cautious side).
- I changed nothing.

**Files changed:** none. This log entry is the only new file, and it is not committed.

**Where it stands:** waiting for the user to decide whether to fix the two bugs on PR #9.
