"""Shared test helpers: temporary projects, fake secrets, synthetic hook events."""
from __future__ import annotations

import os
import random
import shutil
import string
import subprocess
import tempfile
from typing import Any, Optional, Union

_RNG = random.SystemRandom()
_ALNUM = string.ascii_letters + string.digits


class TempProject:
    """A throwaway project folder, optionally a git repository.

    Git runs with HOME set to a sibling temporary folder, so the user's own git
    configuration never applies.
    """

    def __init__(self, git: bool = True) -> None:
        self._git = git
        self._base: Optional[str] = None
        self.root = ""

    def __enter__(self) -> "TempProject":
        self._base = os.path.realpath(tempfile.mkdtemp(prefix="pm-test-"))
        self.root = os.path.join(self._base, "project")
        self._home = os.path.join(self._base, "home")
        os.mkdir(self.root)
        os.mkdir(self._home)
        if self._git:
            self.git("-c", "init.defaultBranch=main", "init", "-q")
            self.git("config", "user.name", "Test User")
            self.git("config", "user.email", "test@example.invalid")
            self.git("config", "commit.gpgsign", "false")
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._base:
            shutil.rmtree(self._base, ignore_errors=True)

    def path(self, rel: str) -> str:
        return os.path.join(self.root, rel)

    def write(self, rel: str, text: Union[str, bytes]) -> str:
        """Write text (no newline translation) or bytes; returns the full path."""
        full = self.path(rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        data = text if isinstance(text, bytes) else text.encode("utf-8", "surrogateescape")
        with open(full, "wb") as f:
            f.write(data)
        return full

    def read(self, rel: str) -> str:
        with open(self.path(rel), "rb") as f:
            return f.read().decode("utf-8", "surrogateescape")

    def read_bytes(self, rel: str) -> bytes:
        with open(self.path(rel), "rb") as f:
            return f.read()

    def git(self, *args: str) -> str:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": self._home,
            "LC_ALL": "C",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        out = subprocess.run(
            ["git", "-C", self.root, *args],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        return out.stdout.decode("utf-8", "replace").strip()

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "--short", "HEAD")


def _chars(n: int, alphabet: str = _ALNUM) -> str:
    return "".join(_RNG.choice(alphabet) for _ in range(n))


def fake_secret(kind: str) -> str:
    """A fresh fake secret of the given kind, assembled at runtime.

    Prefixes are split into fragments so no literal in this file matches a
    secret pattern.
    """
    if kind == "anthropic":
        return "s" + "k-" + "an" + "t-" + _chars(40)
    if kind == "github":
        return "gh" + "p_" + _chars(36)
    if kind == "aws":
        return "AK" + "IA" + _chars(16, string.ascii_uppercase + string.digits)
    if kind == "slack":
        return "xo" + "xb-" + _chars(12, string.digits) + "-" + _chars(24)
    if kind == "private_key":
        label = "RSA " + "PRIV" + "ATE KEY"
        return "-----BEGIN " + label + "-----\n" + _chars(64) + "\n-----END " + label + "-----"
    if kind == "url_credentials":
        return "https" + "://" + "deploy" + ":" + _chars(20) + "@" + "db.example.invalid/app"
    if kind == "bearer":
        return "Bea" + "rer " + _chars(40)
    if kind == "random":
        # Lowercase, uppercase and digits in turn, so every sample is a key the
        # gate must catch; plain random keys are measured in test_secretgate.
        classes = (string.ascii_lowercase, string.ascii_uppercase, string.digits)
        return "".join(_RNG.choice(classes[i % 3]) for i in range(40))
    raise ValueError("unknown secret kind: " + kind)


def hook_event(event: str, root: str, **fields: Any) -> dict:
    """A synthetic hook payload with the common keys filled in."""
    payload: dict = {
        "session_id": "s1",
        "transcript_path": "/nonexistent",
        "cwd": root,
        "hook_event_name": event,
    }
    payload.update(fields)
    return payload
