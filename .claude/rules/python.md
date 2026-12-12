---
paths:
  - "solution/**/*.py"
  - "tests/**/*.py"
---

# Python

Source: design §2, D1; plan *Global Constraints*.

- Python 3.9+ and the standard library only, in the plugin and in tests. The code runs on macOS and Linux; nothing for Windows.
- Start every module with `from __future__ import annotations`. No `match`, and no `X | Y` outside annotations; write `Optional[X]` as the plan's interfaces do.
- Match each task's **Interfaces** block exactly: module, names, signatures, fields, error classes. Later tasks consume them.
- Entry points run as `python3 -I`. `solution/lib/main.py` puts its own folder first on `sys.path`; nothing relies on the working folder or `PYTHON*` variables.
- The launchers `solution/hooks/run` and `solution/bin/project-memory` stay POSIX `sh`: find `python3`, then `exec`. No logic in them.
