---
paths:
  - "tests/**"
  - "solution/**/*.py"
---

# Testing

Source: design §9; the step order of each task in the plan.

- Follow each task's steps in order: write the listed failing tests, run them and see the expected failure, implement, then run both commands. Both pass before any commit.

  ```bash
  python3 -m unittest discover -s tests -t . -q
  /usr/bin/python3 -m unittest discover -s tests -t . -q
  ```

- `unittest` only. Tests live in `tests/`, never in `solution/`. No network, no model calls.
- Every test project is a temporary folder or git repo (`tests.helpers.TempProject`). Nothing is copied from a real project.
- Secret samples come from `tests.helpers.fake_secret` at runtime, never as literals, or `./check` fails.
- Pair each positive case with its look-alikes: `pnpm` against `npm`, "don't forget to run `make lint`", commit ids and paths against secrets.
- Hook tests send synthetic event JSON (`tests.helpers.hook_event`). Malformed input must exit 0 with no output.
- Scenario runs (Task 15): a fresh sample and a fresh session per run, 3 of 3 to pass, plus a control run on an unrelated task where the rule must not appear. A failing scenario first becomes a failing unit test in the owning module, then the fix, then 3 new runs. Samples live in the session scratchpad, never in the repo.
