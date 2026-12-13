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
- Code runs under `python3 -I`: never rely on the working folder, `PYTHONPATH` or user site packages.
- Outside text (payloads, stdin, files, git output) is read as bytes and decoded so invalid UTF-8 can't raise: `errors="surrogateescape"` where bytes must round-trip, `errors="replace"` where they are only read. Where the plan refuses invalid UTF-8 (CLI stdin, T05), decode strictly and refuse.
- `subprocess` with an argument list, never `shell=True`.
- Follow the plan's return conventions (`secrets.check` gives `failed`, `run_git` and `command_parts` give `None`, expiry gives `unclear`). Anything else unexpected raises and reaches `dispatch.py`, which fails open; a secret gate catches its own errors and denies, because an exception reaching `dispatch.py` would let the action through. No `print` in `lib/`.
- Public functions have type hints and match the plan's Interfaces. If an interface must change, say so in the PR.
- PEP 8, 4 spaces, short docstrings where the name isn't enough. Executables (`bin/nsit`, `dev/*` scripts) keep their exec bit.
