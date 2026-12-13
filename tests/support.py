"""Shared setup for the tests: an isolated project, environment and git."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SOLUTION = REPO / "solution"
LIB = SOLUTION / "lib"
FIXTURES = REPO / "tests" / "fixtures" / "hooks"

if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

ENV_KEYS = (
    "HOME", "CLAUDE_PROJECT_DIR", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM",
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "PATH", "NSIT_PROJECT_ROOT", "CLAUDE_ENV_FILE",
)


class ProjectCase(unittest.TestCase):
    """Each test gets a temporary HOME and project, and git that ignores machine config."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="nsit test ")
        self.tmp = Path(self._tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.project = self.tmp / "project"
        self.project.mkdir()
        self._saved = {k: os.environ.get(k) for k in ENV_KEYS}
        for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "NSIT_PROJECT_ROOT", "CLAUDE_ENV_FILE"):
            os.environ.pop(k, None)
        os.environ.update({
            "HOME": str(self.home),
            "CLAUDE_PROJECT_DIR": str(self.project),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test Author",
            "GIT_AUTHOR_EMAIL": "author@example.invalid",
            "GIT_COMMITTER_NAME": "Test Author",
            "GIT_COMMITTER_EMAIL": "author@example.invalid",
        })

    def tearDown(self) -> None:
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def git(self, *args: str, cwd: Path | None = None) -> str:
        out = subprocess.run(
            ["git", *args], cwd=str(cwd or self.project), check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        return out.stdout.decode("utf-8", "replace")

    def init_repo(self, path: Path | None = None, sha256: bool = False) -> Path:
        path = path or self.project
        path.mkdir(parents=True, exist_ok=True)
        fmt = ["--object-format=sha256"] if sha256 else []
        self.git("init", "-q", "-b", "main", *fmt, cwd=path)
        (path / "README.txt").write_text("demo\n", encoding="utf-8")
        self.git("add", "README.txt", cwd=path)
        self.git("commit", "-q", "-m", "first", cwd=path)
        return path


def fixture(name: str) -> dict:
    with open(FIXTURES / name, encoding="utf-8") as f:
        return json.load(f)


def run_hook(event: str, payload: bytes, plugin: Path = SOLUTION, env: dict | None = None,
             python: str = sys.executable) -> subprocess.CompletedProcess:
    """Run dispatch.py the way hooks.json does."""
    return subprocess.run(
        [python, "-I", str(plugin / "hooks" / "dispatch.py"), event],
        input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env if env is not None else dict(os.environ), timeout=30,
    )


def copy_plugin(dest: Path) -> Path:
    """Copy solution/ so a test can add a handler module without touching the repo."""
    target = dest / "plugin"
    shutil.copytree(str(SOLUTION), str(target), ignore=shutil.ignore_patterns("__pycache__"))
    return target
