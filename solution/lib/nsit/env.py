"""Project root, read-only git, and runtime state under .claude/project-memory/.state/.

State is JSON that holds no free text. A string is allowed only under a field whose
name declares its kind, and it must have that kind's shape (see ``KINDS``):

- a field is named in snake_case; its last ``_`` segment is its kind, singular or
  plural: ``head_commit``, ``last_edit_path``, ``shown_ids``, ``sig``;
- a map keyed by data is named ``<value>_by_<key kind>``: ``commit_by_branch`` maps
  branch names to commit IDs, ``count_by_id`` maps IDs to non-text values;
- a field without a kind holds only numbers, booleans, null, lists of those and
  nested fields.

Anything else raises ``ValueError`` before a byte is written.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import stat
import time
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only: typing costs import time in every hook
    from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Union

MEMORY_PARTS = (".claude", "project-memory")
STATE_NAME = ".state"
STATE_FILE = "state.json"
LOCK_FILE = "lock"
TMP_PREFIX = "nsit-tmp-"
SESSION_MAX_AGE = 7 * 86400
MAX_READ = 8 * 1024 * 1024

GIT_READ_ONLY = frozenset({
    "blame", "cat-file", "check-ignore", "describe", "diff", "for-each-ref", "log", "ls-files",
    "ls-tree", "merge-base", "name-rev", "rev-list", "rev-parse", "show", "show-ref", "status",
    "version", "config",
})
GIT_CONFIG_READ = frozenset({"--get", "--get-all", "--get-regexp"})
# Passed to git from the environment: finding git and the user's config (safe.directory
# included). Nothing else, so GIT_DIR and the like can't redirect it and no secret
# reaches it.
GIT_ENV_KEEP = ("PATH", "HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
                "GIT_CONFIG_NOSYSTEM", "GIT_CEILING_DIRECTORIES")

_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")


ROOT_VAR = "NSIT_PROJECT_ROOT"
RepoInfo = namedtuple("RepoInfo", "is_repo shallow head")
RepoInfo.__doc__ = "is_repo: bool, shallow: bool, head: commit ID (40 or 64 hex) or None"


class Unsafe(Exception):
    """A memory or state path is a symlink, not the right kind of file, or unreadable,
    so nothing was saved. ``notice`` says why, for the user."""

    def __init__(self, rel: str, what: str) -> None:
        super().__init__(rel)
        self.rel = rel
        self.what = what

    @property
    def notice(self) -> str:
        if self.what.startswith("larger than"):
            fix = "Move it away to start with empty state."
        else:
            fix = "nsit reads and writes nothing there until it is a real %s inside the project " \
                  "that you can read and write." % ("folder" if self.what.endswith("folder") else "file")
        return "nsit: project memory is off because `%s` is %s. %s" % (self.rel, self.what, fix)


class _Gone(Unsafe):
    """.state/ disappeared while locking: writers start again."""


# ---------------------------------------------------------------- root and git

def project_root(start: Union[str, Path, None] = None) -> Path:
    """CLAUDE_PROJECT_DIR (hooks), else NSIT_PROJECT_ROOT (Claude's Bash, exported by
    SessionStart through CLAUDE_ENV_FILE), else the nearest folder holding
    .claude/project-memory/, else the git top level, else the start folder (default:
    the current folder)."""
    for var in ("CLAUDE_PROJECT_DIR", ROOT_VAR):
        env_dir = os.environ.get(var)
        if env_dir and os.path.isdir(env_dir):
            return Path(env_dir).resolve()
    here = (Path(start) if start is not None else Path.cwd()).resolve()
    while not here.is_dir() and here != here.parent:
        here = here.parent
    for folder in (here, *here.parents):
        if _is_real_dir(folder / MEMORY_PARTS[0]) and _is_real_dir(folder.joinpath(*MEMORY_PARTS)):
            return folder
    top = run_git(here, "rev-parse", "--show-toplevel")
    if top and top.strip("\n"):
        return Path(top.strip("\n")).resolve()
    return here


def export_root(root: Union[str, Path]) -> None:
    """At SessionStart, export NSIT_PROJECT_ROOT through CLAUDE_ENV_FILE, which Claude
    Code sources before each Bash command, so `nsit` uses the hooks' root (V1)."""
    export_var(ROOT_VAR, str(root))


def export_var(name: str, value: str) -> None:
    """Append `export NAME='value'` to CLAUDE_ENV_FILE (set only at SessionStart; one
    file per session). Does nothing without it, or for a value with control characters."""
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if not env_file or _CTRL.search(value) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name):
        return
    import shlex
    line = "export %s=%s\n" % (name, shlex.quote(value))
    try:
        fd = os.open(env_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "ab") as f:
            f.write(line.encode("utf-8", "surrogateescape"))
    except OSError:  # a symlinked or unwritable file: the CLI falls back to the memory folder
        pass


def run_git(root: Union[str, Path], *args: str, timeout: float = 3.0) -> Optional[str]:
    """Run a read-only git command in root. Returns stdout (undecodable bytes kept as
    surrogates), or None if git is missing, fails or times out. Callers put
    ``--end-of-options`` or ``--`` before values that come from rules or payloads."""
    if not args or args[0] not in GIT_READ_ONLY or (
            args[0] == "config" and (len(args) < 2 or args[1] not in GIT_CONFIG_READ)):
        raise ValueError("refused: nsit runs only read-only git commands")
    if any(a.startswith("--output") for a in args):
        raise ValueError("refused: git --output writes a file")
    import signal
    import subprocess
    cmd = ["git", "--no-optional-locks", "-C", str(root), *args]
    run_env = {k: os.environ[k] for k in GIT_ENV_KEEP if k in os.environ}
    run_env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    try:
        with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=run_env, start_new_session=True) as proc:
            try:
                out, _ = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                proc.communicate()
                return None
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return out.decode("utf-8", "surrogateescape")


def repo_info(root: Union[str, Path]) -> RepoInfo:
    out = run_git(root, "rev-parse", "--is-inside-work-tree", "--is-shallow-repository")
    lines = out.split("\n") if out else []
    if len(lines) < 2 or lines[0] != "true":
        return RepoInfo(False, False, None)
    head = run_git(root, "rev-parse", "-q", "--verify", "HEAD^{commit}")
    head = head.strip() if head else None
    if head is not None and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        head = None
    return RepoInfo(True, lines[1] == "true", head)


# ---------------------------------------------------------------- no-follow reads

def read_nofollow(path: Union[str, Path], limit: Optional[int] = None) -> Optional[bytes]:
    """Read a regular file without following a symlink. None if it is missing, a
    symlink, not a regular file, unreadable or larger than limit (default MAX_READ)."""
    limit = MAX_READ if limit is None else limit
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks = []
        size = 0
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _is_real_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(str(path)).st_mode)
    except OSError:
        return False


# ---------------------------------------------------------------- state folder

def _state_dir(root: Path, create: bool) -> Optional[Path]:
    """The .state folder, after checking each part is a real folder (not a symlink).
    None if it doesn't exist and create is False. Raises Unsafe."""
    path = Path(root)
    parts = (*MEMORY_PARTS, STATE_NAME)
    for i, name in enumerate(parts):
        path = path / name
        rel = "/".join(parts[:i + 1])
        try:
            mode = os.lstat(str(path)).st_mode
        except FileNotFoundError:
            if not create:
                return None
            try:
                os.mkdir(str(path))
            except FileExistsError:
                pass
            mode = os.lstat(str(path)).st_mode
        if not stat.S_ISDIR(mode):
            raise Unsafe(rel, "a symlink or not a folder")
    ignore = path / ".gitignore"
    if create and not os.path.lexists(str(ignore)):
        try:
            fd = os.open(str(ignore), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(b"*\n")
    return path


# state folder (device, inode) -> [fd, depth, exclusive]; files being updated
_held = {}  # type: Dict[Any, List[Any]]
_updating = set()  # type: Set[Any]


def _dir_key(sd: Path) -> Any:
    """The same folder under any spelling (relative, symlinked) gives the same key."""
    try:
        st = os.stat(str(sd))
    except FileNotFoundError:
        raise _Gone(STATE_NAME, "gone")
    return (st.st_dev, st.st_ino)


@contextmanager
def _lock(sd: Path, exclusive: bool) -> Iterator[None]:
    """flock on .state/lock, re-entrant within this process."""
    key = _dir_key(sd)
    held = _held.get(key)
    if held is not None:
        if exclusive and not held[2]:
            raise RuntimeError("cannot take the state lock for writing while reading")
        held[1] += 1
        try:
            yield
        finally:
            held[1] -= 1
        return
    fd = _acquire(sd, exclusive)
    _held[key] = [fd, 1, exclusive]
    try:
        yield
    finally:
        del _held[key]
        os.close(fd)


def _acquire(sd: Path, exclusive: bool) -> int:
    path = str(sd / LOCK_FILE)
    rel = "/".join((*MEMORY_PARTS, STATE_NAME, LOCK_FILE))
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    for _ in range(5):
        try:
            fd = os.open(path, flags, 0o666)
        except FileNotFoundError:
            raise _Gone(STATE_NAME, "gone")
        except OSError as e:
            raise Unsafe(rel, "a symlink or not a regular file" if e.errno == errno.ELOOP
                          else "not readable and writable")
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Unsafe(rel, "a symlink or not a regular file")
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            st = os.fstat(fd)
            try:
                lst = os.lstat(path)
            except FileNotFoundError:
                lst = None
            if lst is not None and (lst.st_dev, lst.st_ino) == (st.st_dev, st.st_ino):
                return fd
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
    raise Unsafe(rel, "replaced while locking")


def prepare(root: Union[str, Path], now: Optional[float] = None) -> Optional[str]:
    """Create .claude/project-memory/.state/ with its .gitignore and remove session
    files older than 7 days. Returns a notice if a path is unsafe, else None."""
    root = Path(root)
    now = time.time() if now is None else now
    try:
        return _guarded(root, lambda: _prepare(root, now))
    except Unsafe as problem:
        return problem.notice


_DENIED = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})


def _guarded(root: Path, op: Callable[[], Any]) -> Any:
    """Run a state operation: retry if .state/ vanished meanwhile, and turn a
    permission error anywhere on the way into Unsafe naming the path."""
    for _ in range(3):
        try:
            return op()
        except _Gone:
            continue
        except OSError as e:
            if e.errno not in _DENIED:
                raise
            raise _denied(root, e.filename)
    raise Unsafe(STATE_NAME, "deleted while in use")


def _denied(root: Path, filename: Any) -> Unsafe:
    path = os.path.abspath(str(filename)) if filename else ""
    while path and not os.path.lexists(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)  # a file that couldn't be created: blame its folder
    base = os.path.abspath(str(root))
    rel = os.path.relpath(path, base) if path.startswith(base + os.sep) else ""
    if not rel or rel.startswith(".."):
        rel = "/".join((*MEMORY_PARTS, STATE_NAME))
    rel = rel.replace(os.sep, "/")
    try:
        is_dir = stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        is_dir = True
    return Unsafe(rel, "not a readable and writable folder" if is_dir else "not readable and writable")


def _prepare(root: Path, now: float) -> None:
    sd = _state_dir(root, create=True)
    with _lock(sd, exclusive=True):
        with os.scandir(str(sd)) as entries:
            for entry in entries:
                if not (entry.name.startswith("session-") and entry.name.endswith(".json")):
                    continue
                st = entry.stat(follow_symlinks=False)
                if now - st.st_mtime > SESSION_MAX_AGE:
                    os.unlink(entry.path)
        _read_state_file(sd, STATE_FILE)


# ---------------------------------------------------------------- state files

def _state_name(session: Optional[str]) -> str:
    if session is None:
        return STATE_FILE
    if not isinstance(session, str) or not _SESSION_ID.match(session):
        raise ValueError("refused: invalid session ID")
    return "session-%s.json" % session


def _read_state_file(sd: Path, name: str) -> Optional[bytes]:
    """The file's bytes, or None if it doesn't exist. Raises Unsafe if it is a symlink,
    not a regular file, over MAX_READ (never reset: it may be someone's data) or
    unreadable."""
    path = sd / name
    rel = "/".join((*MEMORY_PARTS, STATE_NAME, name))
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise Unsafe(rel, "a symlink or not a regular file")
    if st.st_size > MAX_READ:
        raise Unsafe(rel, "larger than the %d-byte limit" % MAX_READ)
    raw = read_nofollow(path)
    if raw is None:  # changed since the lstat, or unreadable: look again
        try:
            st = os.lstat(str(path))
        except FileNotFoundError:
            return None
        if stat.S_ISREG(st.st_mode) and st.st_size > MAX_READ:
            raise Unsafe(rel, "larger than the %d-byte limit" % MAX_READ)
        raise Unsafe(rel, "not readable and writable" if stat.S_ISREG(st.st_mode)
                     else "a symlink or not a regular file")
    return raw


def _parse(raw: Optional[bytes]) -> Dict[str, Any]:
    """State from file bytes; anything unreadable, invalid or not allowed is {}."""
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
        if not isinstance(data, dict):
            return {}
        _check_fields(data, "state")
    except (ValueError, RecursionError):
        return {}
    return data


def _no_constant(name: str) -> Any:
    raise ValueError("NaN and Infinity are not allowed")


def read_state(root: Union[str, Path], session: Optional[str] = None) -> Dict[str, Any]:
    """state.json, or this session's file. {} if missing, corrupt or unsafe."""
    name = _state_name(session)
    try:
        return _guarded(Path(root), lambda: _read(Path(root), name))
    except Unsafe:
        return {}


def _read(root: Path, name: str) -> Dict[str, Any]:
    sd = _state_dir(root, create=False)
    if sd is None:
        return {}
    with _lock(sd, exclusive=False):
        return _parse(_read_state_file(sd, name))


def update_state(root: Union[str, Path], fn: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
                 session: Optional[str] = None) -> Dict[str, Any]:
    """Read, apply fn (which returns the new state or changes it in place), check and
    write atomically under the lock. Returns the new state. Raises Unsafe when a state
    path is a symlink or unreadable, ValueError for text state may not hold; either
    way nothing is written."""
    name = _state_name(session)
    return _guarded(Path(root), lambda: _update(Path(root), fn, name))


def _update(root: Path, fn: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
            name: str) -> Dict[str, Any]:
    sd = _state_dir(root, create=True)
    with _lock(sd, exclusive=True):
        job = (_dir_key(sd), name)
        if job in _updating:  # the outer write would overwrite the inner one
            raise RuntimeError("refused: nested update of the same state file")
        _updating.add(job)
        try:
            path = sd / name
            current = _parse(_read_state_file(sd, name))
            new = fn(current)
            if new is None:
                new = current
            if not isinstance(new, dict):
                raise ValueError("refused: state must be an object")
            _check_fields(new, "state")
            data = json.dumps(new, sort_keys=True, allow_nan=False).encode("utf-8")
            if len(data) > MAX_READ:
                raise ValueError("refused: state would be larger than the %d-byte limit" % MAX_READ)
            _write_atomic(sd, path, data)
            return new
        finally:
            _updating.discard(job)


def _write_atomic(sd: Path, path: Path, data: bytes) -> None:
    tmp = sd / (TMP_PREFIX + os.urandom(8).hex())
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(str(tmp), str(path))
    except BaseException:
        try:
            os.unlink(str(tmp))
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- what state may hold

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_FIELD = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_COMMIT = re.compile(r"[0-9a-f]{4,64}\Z")
_HASH = re.compile(r"(sha256:)?[0-9a-f]{8,128}\Z")
_SOURCE = re.compile(r"[^\x00-\x1f\x7f]{1,4096}:[0-9]{1,9} #[0-9a-f]{6,64}\Z")
_BRANCH_BAD = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//")


def _is_branch(s: str) -> bool:
    return (0 < len(s) <= 255 and not _BRANCH_BAD.search(s) and s != "@"
            and not s.startswith(("-", "/", ".")) and not s.endswith(("/", ".", ".lock"))
            and "/." not in s)


def _is_text(limit: int) -> Callable[[str], bool]:
    return lambda s: 0 < len(s) <= limit and not _CTRL.search(s)


KINDS = {  # type: Dict[str, Callable[[str], bool]]
    "id": lambda s: bool(_ID.match(s)),            # rule, agent, session and tool-use IDs
    "commit": lambda s: bool(_COMMIT.match(s)),    # commit IDs, full or abbreviated, SHA-1 or SHA-256
    "hash": lambda s: bool(_HASH.match(s)),        # file and line hashes
    "sig": lambda s: bool(_HASH.match(s)),         # failure signatures (hashes)
    "branch": _is_branch,
    "path": _is_text(4096),
    "glob": _is_text(1024),
    "source": lambda s: bool(_SOURCE.match(s)),    # FILE:LINE #hash, no copied text
}
_ALIASES = {"agent": "id", "session": "id", "rule": "id"}
_PLURALS = {"ids": "id", "commits": "commit", "hashes": "hash", "sigs": "sig", "branches": "branch",
            "paths": "path", "globs": "glob", "sources": "source", "agents": "id", "sessions": "id",
            "rules": "id"}


def _kind(word: str) -> Optional[str]:
    if word in KINDS:
        return word
    return _ALIASES.get(word) or _PLURALS.get(word)


def _refuse(where: str) -> ValueError:
    return ValueError("refused: state may not hold this value at %s" % where)


def _check_fields(obj: Dict[str, Any], where: str) -> None:
    for key, value in obj.items():
        if not isinstance(key, str) or not _FIELD.match(key):
            raise _refuse(where)
        here = where + "." + key
        if "_by_" in key:
            value_part, key_kind = key.rsplit("_by_", 1)
            key_kind = _kind(key_kind)
            if key_kind is None or not isinstance(value, dict):
                raise _refuse(here)
            value_kind = _kind(value_part.rsplit("_", 1)[-1])
            for map_key, item in value.items():
                if not isinstance(map_key, str) or not KINDS[key_kind](map_key):
                    raise _refuse(here + "[key]")
                _check_value(item, value_kind, here + "[]")
        else:
            _check_value(value, _kind(key.rsplit("_", 1)[-1]), here)


def _check_value(value: Any, kind: Optional[str], where: str) -> None:
    if value is None or isinstance(value, (bool, int, float)):
        return
    if isinstance(value, str):
        if kind is None or not KINDS[kind](value):
            raise _refuse(where)
    elif isinstance(value, list):
        for item in value:
            _check_value(item, kind, where + "[]")
    elif isinstance(value, dict) and kind is None:
        _check_fields(value, where)
    else:
        raise _refuse(where)
