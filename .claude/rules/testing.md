---
paths:
  - "solution/lib/**"
  - "solution/hooks/**"
  - "solution/bin/**"
  - "tests/**"
  - "dev/test"
---
# Testing

Applies from T01, when `dev/test` exists. T00 is verified as `pull-requests.md` describes.

- Test first: write the test, run it, see it fail for the expected reason, then write the least code that passes. Refactor only with the tests green.
- Every acceptance criterion has a test. Criteria that need a real Claude Code session get evidence in the work log instead (what was run, what happened), using a demo project outside this repo.
- Regression: a bug found anywhere (review, `./try-plugin`, the user) first gets a failing test that reproduces it, then the fix. Never delete or loosen a test to make a change pass; if a test is wrong, say so in the PR.
- `unittest` only, one `tests/test_<module>.py` per module, run with `dev/test` before review, after every fix and before every push.
- Isolation: each test builds its own project, git repo, `.env` and memory files in `tempfile.TemporaryDirectory()`, and sets `HOME`, `CLAUDE_PROJECT_DIR`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_CONFIG_NOSYSTEM=1` and git author and committer names for itself, restoring the environment afterwards. Never touch the real `~/.claude`, this repo's git or the network.
- Determinism: no dependence on today's date, random IDs or machine config. Pass them in or seed them.
- Hooks are tested through `dispatch.py` with synthetic payloads from `tests/fixtures/hooks/`, asserting the exact stdout and exit code.
