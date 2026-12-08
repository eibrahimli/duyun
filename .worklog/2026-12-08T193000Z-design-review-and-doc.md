**Their words:**

> I've spent some time thinking about the architecture, and I want to keep things simple, lightweight and reliable.
>
> I'd like to use Python with its standard library and Claude Code hooks. We can use the current Claude session for language understanding and Python for validation, rule management and enforcement. I don't want additional model calls, external services, databases or network requests.
>
> Memory should stay inside each project, using human-readable Markdown files. I'd like to separate permanent and temporary rules and preserve the history of expired or replaced decisions. Every decision should include who made it, when, why and where it applies.
>
> For security, I want to follow the principle of least privilege. The plugin should never directly read `.env` files, credentials or sensitive environment variables. Avoid storing raw conversations, transcripts and terminal output. Validate everything before saving it.
>
> All six core capabilities are important to me. Rules should apply to the correct folder, task and moment. The plugin should recognise outdated commands, renamed files and existing project instructions. It should replace outdated instructions in place and prevent duplicates and contradictions.
>
> Temporary rules should expire automatically when their actual conditions are met. Some conditions may require human confirmation. For example, merging a branch doesn't always mean a production release has happened.
>
> I also want to separate learning from enforcement. A failed command shouldn't automatically become a permanent restriction. Learn from verified solutions and block repeated violations of written rules. Always check whether a rule is still active and relevant before blocking an action.
>
> Keep performance and concurrent sessions in mind. Avoid unnecessary features, repeated reminders and excessive token usage. Let's focus on delivering the six core capabilities reliably.
>
> We'll test each main scenario three times, including fresh sessions, unrelated tasks and secret protection. Once development is complete, I plan to use my own ERP project for longer testing. The plugin itself should work with any project.
>
> Please review these decisions against the official starter kit requirements. If you disagree with anything, discover a conflict or think we're missing something important, explain it to me. I want your honest technical opinion.
>
> Prepare a short, professional technical design document. Keep it focused on architecture, core functionality, technical decisions and testing strategy. Avoid hackathon references, time estimates, unnecessary background information and repetitive explanations.
>
> Follow all original repository instructions, including work logging and Git history requirements.
>
> Let's review the design together before starting implementation.

**What I did:**

- The conversation had been rewound before this message. I checked the repo: no files were left from the discarded turns, only my earlier log entry and a Finder `.DS_Store`.
- I loaded the brainstorming skill to guide the design review.
- A helper agent read the official Claude Code docs on hooks, plugins, skills and memory and reported the facts I needed. It told me parts of its report were summaries, not verbatim text. The harness flagged its report because it listed a permission mode name; I treated the report as data.
- I checked the local Python versions (system 3.9.6, Homebrew 3.14.5) to set a minimum version.
- I reviewed their decisions against the repo's requirements and the docs, wrote `docs/design.md` as a draft for review, and scanned it for secret-like patterns and contest wording (none found).
- In my reply I listed where I disagree, conflicts, missing points, and the seven proposals (P1 to P7) that need their approval.
- No implementation, no commits.

**Files changed:**

- `docs/design.md` (new)
- `.worklog/2026-12-08T193000Z-design-review-and-doc.md` (this entry, new)

**Where it stands:** Waiting for them: they review the design and approve or change proposals P1 to P7. Implementation has not started, as they asked.
