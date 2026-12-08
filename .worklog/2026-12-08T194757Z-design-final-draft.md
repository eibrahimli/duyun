**Their words:**

> I’m happy with the overall design and agree with P1–P7. There are just a few things I’d like to clarify.
>
> For P5, if the required action has already been completed, I don't think we need to pause Claude again.
>
> For P6, I'd like the plugin to recognise repeated violations of clear written rules without always waiting for me to correct Claude.
>
> My biggest concern is decision capture. What happens if Claude misses an important decision during a conversation? I think we should have a lightweight fallback to catch these cases before the turn ends.
>
> I'm also happy to keep the supporting mechanisms that improve reliability, as long as we avoid unnecessary complexity and stay focused on the six core requirements.
>
> What do you think about these points? Please update the design accordingly. I want to read the final version myself before we start implementation.

**What I did:**

- I gave my view on their three points and updated `docs/design.md` to a final draft for their review:
  - no pause when a rule's required action was already done after the last edit;
  - guards derived from clear written rules, so a repeated violation is caught without their correction (first violation reported, the next blocked);
  - a `Stop` hook check that asks Claude once to record a decision it missed before the turn ends, only when the prompt had decision cues and nothing was recorded.
- I dropped the design's reliance on an unverified field in Bash results; stale references are re-checked after commands that move or delete files instead.
- I recorded their clarifications as decisions D8 to D10, my design calls for them as N1 to N3, and P1 to P7 as approved.
- I scanned the doc for secret-like patterns and leftover wording (none found).
- No implementation, no commits, no helper agents.

**Files changed:**

- `docs/design.md` (updated)
- `.worklog/2026-12-08T194757Z-design-final-draft.md` (this entry, new)

**Where it stands:** Waiting for them: they will read the final draft before implementation starts.
