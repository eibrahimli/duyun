---
paths:
  - "solution/**/*.py"
  - "solution/bin/**"
  - "solution/hooks/**"
  - "tests/**/*.py"
  - "dev/**"
---
# Python

The plan's Global constraints set the target (3.9+, standard library only, the `__future__` import, no removed modules). Easy ways to miss it:

- No 3.10+ features: `match`, `X | Y` outside annotations (`isinstance`, type aliases), parenthesised multi-item `with`, `zip(strict=)`, `itertools.pairwise`, `tomllib`, `datetime.UTC`, `dataclass(slots=, kw_only=)`, `typing.TypeAlias`/`Self`/`ParamSpec`. Never evaluate annotations at runtime (`typing.get_type_hints`).
- No `pip`, requirements file, vendored package or formatter dependency.
- Code runs under `python3 -I`: never rely on the working folder, `PYTHONPATH` or user site packages. `bin/nsit` puts `lib/` on `sys.path` itself, as `dispatch.py` does (T01).
- Outside text (payloads, stdin, files, git output) is read as bytes and decoded so invalid UTF-8 can't raise: `errors="surrogateescape"` where bytes must round-trip, `errors="replace"` where they are only read. Where the plan refuses invalid UTF-8 (CLI stdin, T05), decode strictly and refuse.
- `subprocess` with an argument list, never `shell=True`.
- Follow the plan's return values (Interfaces) instead of raising where it defines one. Anything else unexpected raises.
- `dispatch.py` catches errors per handler and still sends any deny already collected, so one handler failing never cancels another's deny. A secret gate's `try` starts as soon as the tool is one it guards and covers every step to the verdict; on error it fails closed in its own way (deny in `PreToolUse`, refuse in `store` and the CLI, record nothing in capture, report a failed check in the sweep).
- The CLI entry point catches everything and prints a fixed message naming only the exception type, never its text (it may hold input), with exit 1 as the plan defines for refusals. Only `cli.py` prints.
- Public functions have type hints and match the plan's Interfaces. If an interface must change, say so in the PR.
- PEP 8, 4 spaces, short docstrings where the name isn't enough. Executables (`bin/nsit`, `dev/*` scripts) keep their exec bit.
