"""The Markdown store in `.claude/project-memory/` (design §4, §7).

Files are read as bytes and decoded with `surrogateescape`, and encoded the same way
on write, so bytes that are not valid UTF-8 survive a rewrite. A file with problems
is never rewritten; history still accepts appends.
"""
from __future__ import annotations

import errno
import fcntl
import os
import re
import tempfile
import time
from typing import Optional

from project_memory.model import ID_PREFIXES, KINDS, LIFETIMES, MODES, Entry

MEMORY_DIR = ".claude/project-memory"
NAMES = ("permanent", "temporary", "history")

TITLES = {
    "permanent": "Permanent project rules",
    "temporary": "Temporary project rules",
    "history": "Project rule history",
}
NOTE = "<!-- Managed by project-memory. Hand edits are allowed; run `project-memory check` afterwards. -->"
SEP = " · "
BOM = "﻿"

# Bullets holding one field each, in render order: these come after id, why and by,
# with the guard bullet between the two groups.
_BEFORE_GUARD = (("applies", "applies"), ("requires", "requires"), ("until", "until"))
_AFTER_GUARD = (("source", "source"), ("verified", "verified"), ("ended", "ended"), ("replaced by", "replaced_by"))
_OPTIONAL = _BEFORE_GUARD + _AFTER_GUARD
_RESERVED = {"id", "why", "by", "guard"} | {key for key, _ in _OPTIONAL}
_KNOWN_KEYS = _RESERVED | {"kind", "lifetime"}
# Plan Task 2: a prefix from `model.ID_PREFIXES`, `-`, then 4 characters. New ids use the
# base32 alphabet; any digit is accepted so the design example `t-9m4d` stays valid.
_ID_SHAPE = re.compile(r"[%s]-[a-z0-9]{4}" % "".join(ID_PREFIXES))
_LOCK_RETRY = 0.02


class StoreError(Exception):
    """The store cannot be used as asked."""


class LockTimeout(StoreError):
    """Another writer held the store lock for longer than the timeout."""


class ConcurrentEdit(StoreError):
    """The file changed on disk since it was read, or was not read before writing."""


class HasProblems(StoreError):
    """The file has problems, so it is never rewritten."""

    def __init__(self, name: str, problems: list[str]) -> None:
        self.name = name
        self.problems = list(problems)
        super().__init__("%s.md has problems: %s" % (name, "; ".join(self.problems)))


# ---------------------------------------------------------------- parsing


def _is_conflict_marker(line: str) -> bool:
    return line.startswith("<<<<<<<") or line.startswith(">>>>>>>") or line.rstrip() == "======="


def _split_lines(text: str) -> list[str]:
    """Split on `\\n` only (not `str.splitlines`, which also splits on U+2028 and others)."""
    if text.startswith(BOM):
        text = text[1:]
    return [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]


def parse_entries(text: str) -> tuple[list[Entry], list[str]]:
    """Parse a memory file into (entries, problems).

    Entries with a problem of their own are left out; a non-empty problem list means
    the file must not be rewritten and its entries must not pause or block.
    """
    lines = _split_lines(text)
    markers = [n for n, line in enumerate(lines, 1) if _is_conflict_marker(line)]
    if markers:
        return [], ["merge conflict markers at line %s" % ", ".join(str(n) for n in markers[:5])]

    problems: list[str] = []
    blocks: list[tuple[int, str, list[tuple[int, str]]]] = []
    for n, raw in enumerate(lines, 1):
        line = raw.rstrip(" \t")
        if "\r" in line:
            problems.append("line %d: stray carriage return" % n)
        if line.startswith("### ") or line == "###":
            blocks.append((n, line[4:].strip(), []))
        elif blocks:
            blocks[-1][2].append((n, line))
        elif line and not line.startswith("# ") and not (line.startswith("<!--") and line.endswith("-->")):
            problems.append("line %d: text outside an entry" % n)

    entries: list[Entry] = []
    first_line: dict[str, int] = {}
    for n, title, body in blocks:
        parsed, entry_problems = _parse_block(n, title, body)
        problems.extend(entry_problems)
        if parsed is None:
            continue
        if parsed.id in first_line:
            shown = parsed.id + " " if _ID_SHAPE.fullmatch(parsed.id) else ""
            problems.append("duplicate `id` %sat lines %d and %d" % (shown, first_line[parsed.id], n))
        else:
            first_line[parsed.id] = n
        entries.append(parsed)
    return entries, problems


def _key_label(key: str) -> str:
    """A key fit to quote in a problem: only known keys are named, hand-written ones never echoed."""
    return "`%s`" % key if key in _KNOWN_KEYS else "a key"


def _label_id(value: str, line: int) -> str:
    """An id fit to quote in a problem; anything else is named by its line, never echoed."""
    return value if _ID_SHAPE.fullmatch(value) else "at line %d" % line


def _parse_block(start: int, title: str, body: list[tuple[int, str]]) -> tuple[Optional[Entry], list[str]]:
    values: dict[str, str] = {}
    problems: list[str] = []
    for n, line in body:
        if not line:
            continue
        key, colon, value = line[2:].partition(":") if line.startswith("- ") else ("", "", "")
        if not colon or not key or key != key.strip() or (value and not value.startswith(" ")):
            problems.append("line %d: not a `- key: value` line" % n)
            continue
        if key in values:
            problems.append("line %d: %s given twice" % (n, _key_label(key)))
            continue
        values[key] = value.strip()

    label = _label_id(values.get("id", "").split(SEP)[0].strip(), start)
    fields: dict = {"title": title, "extra": {}}

    def fail(message: str) -> None:
        problems.append("entry %s: %s" % (label, message))

    if not title:
        fail("no title after `###`")
    for key, value in values.items():
        if value == "":
            fail("missing `%s`" % key if key in ("id", "why", "by") else "empty value for %s" % _key_label(key))

    first = values.get("id", "")
    if first:
        parts = first.split(SEP)
        fields["id"] = parts[0].strip()
        if not _ID_SHAPE.fullmatch(fields["id"]):
            fail("`id` must be a short id such as d-7kq2")
        for part in parts[1:]:
            name, colon, value = part.partition(": ")
            if name in ("kind", "lifetime") and colon and name not in fields:
                fields[name] = value.strip()
            else:
                fail("unexpected text in the id line")
    elif "id" not in values:
        fail("missing `id`")

    kind = fields.get("kind", "")
    if not kind:
        fail("missing `kind`")
    elif kind not in KINDS:
        fail("unknown `kind`")
    lifetime = fields.setdefault("lifetime", "")
    if lifetime and lifetime not in LIFETIMES:
        fail("unknown `lifetime`")
    elif not lifetime and kind != "event":
        fail("missing `lifetime`")

    if values.get("why"):
        fields["why"] = values["why"]
    elif "why" not in values:
        fail("missing `why`")

    by = values.get("by", "")
    if by:
        parts = by.split(SEP)
        if len(parts) < 3 or not parts[-1].startswith("commit ") or not parts[-2].strip():
            fail("`by` must read `<who> · <time> · commit <id>`")
        else:
            fields["by"] = SEP.join(parts[:-2]).strip()
            fields["at"] = parts[-2].strip()
            fields["commit"] = parts[-1][len("commit "):].strip()
            if not fields["by"] or not fields["commit"]:
                fail("`by` must read `<who> · <time> · commit <id>`")
    elif "by" not in values:
        fail("missing `by`")

    guard = values.get("guard", "")
    if guard:
        parts = guard.split(SEP)
        count = parts[-1][len("violations "):] if parts[-1].startswith("violations ") else ""
        if len(parts) < 3 or not count.isdigit() or not count.isascii():
            fail("`guard` must read `<pattern> · <mode> · violations <n>`")
        elif parts[-2].strip() not in MODES:
            fail("unknown guard mode")
        else:
            fields["guard"] = SEP.join(parts[:-2]).strip()
            fields["mode"] = parts[-2].strip()
            fields["violations"] = int(count)

    for key, attr in _OPTIONAL:
        if values.get(key):
            fields[attr] = values[key]
    for key, value in values.items():
        if key not in _RESERVED and value:
            fields["extra"][key] = value

    if problems:
        return None, problems
    return Entry(**fields), []


# ---------------------------------------------------------------- rendering


def _check_renderable(e: Entry) -> None:
    """Refuse an entry whose rendering would not parse back to itself.

    Messages name the id only once it has the id shape, and never quote other values.
    """
    if not isinstance(e.id, str) or not _ID_SHAPE.fullmatch(e.id):
        raise ValueError("entry id must be a short id such as d-7kq2")
    texts = [e.title, e.kind, e.lifetime, e.why, e.by, e.at, e.commit, e.applies, e.requires,
             e.until, e.guard, e.mode, e.source, e.verified, e.ended, e.replaced_by]
    texts += list(e.extra.keys()) + list(e.extra.values())
    if any("\n" in t or "\r" in t for t in texts):
        raise ValueError("entry %s: a field holds a line break" % e.id)
    for name in ("title", "kind", "why", "by", "at", "commit"):
        if not getattr(e, name).strip():
            raise ValueError("entry %s: `%s` is empty" % (e.id, name))
    if any(SEP in t for t in (e.at, e.commit)):
        raise ValueError("entry %s: `at` and `commit` cannot hold %r" % (e.id, SEP))
    if e.kind not in KINDS:
        raise ValueError("entry %s: unknown kind" % e.id)
    if e.lifetime not in LIFETIMES and not (e.kind == "event" and e.lifetime == ""):
        raise ValueError("entry %s: unknown lifetime" % e.id)
    if e.mode not in MODES or not isinstance(e.violations, int) or e.violations < 0:
        raise ValueError("entry %s: bad guard mode or count" % e.id)
    for key, value in e.extra.items():
        if (not key or key != key.strip() or ":" in key or key in _RESERVED
                or key.startswith("#") or not value.strip()):
            raise ValueError("entry %s: an extra key cannot be stored" % e.id)


def _entry_lines(e: Entry) -> list[str]:
    _check_renderable(e)
    first = "- id: %s · kind: %s" % (e.id, e.kind)
    if e.lifetime:
        first += " · lifetime: %s" % e.lifetime
    lines = ["### " + e.title, first, "- why: " + e.why, "- by: %s · %s · commit %s" % (e.by, e.at, e.commit)]
    for key, attr in _BEFORE_GUARD:
        value = getattr(e, attr)
        if value and not (key == "applies" and e.kind == "event" and value == "project"):
            lines.append("- %s: %s" % (key, value))
    if e.guard:
        lines.append("- guard: %s · %s · violations %d" % (e.guard, e.mode, e.violations))
    for key, attr in _AFTER_GUARD:
        value = getattr(e, attr)
        if value:
            lines.append("- %s: %s" % (key, value))
    for key in sorted(e.extra):
        lines.append("- %s: %s" % (key, e.extra[key]))
    return lines


def render_entries(name: str, entries: list[Entry]) -> str:
    """The whole file for `name`, in the layout of the plan (Task 2)."""
    if name not in NAMES:
        raise ValueError("unknown memory file: %r" % name)
    return "# %s\n\n%s\n" % (TITLES[name], NOTE) + _render_body(entries)


def _render_body(entries: list[Entry]) -> str:
    return "".join("\n" + "\n".join(_entry_lines(e)) + "\n" for e in entries)


def _check_reads_back(name: str, entries: list[Entry]) -> None:
    """Refuse entries whose rendering would not parse back to the same entries without problems."""
    parsed, problems = parse_entries(render_entries(name, entries))
    if problems:
        raise ValueError("entries would be stored with problems: " + "; ".join(problems))
    if parsed != list(entries):
        raise ValueError("entries would not read back unchanged (whitespace, separators or unset fields)")


def _kept_header(data: Optional[bytes]) -> Optional[str]:
    """The text before the first entry of a file as read, so a rewrite keeps hand-written lines."""
    if not data:
        return None
    text = _decode(data)
    if text.startswith(BOM):
        text = text[1:]
    if _uses_crlf(data):
        text = text.replace("\r\n", "\n")
    found = re.search(r"^###(?: |$)", text, re.M)
    head = (text[:found.start()] if found else text).rstrip("\n")
    return head + "\n" if head.strip() else None


# ---------------------------------------------------------------- files


def _unlinked(path: str) -> bool:
    """True when no part of `path` below the (already resolved) root is a symbolic link.

    Links are refused even when they point inside the project: a linked `.state` or
    memory folder could make a write land on a project file such as `.gitignore`.
    """
    return os.path.realpath(path) == path


def _file_path(root: str, name: str) -> str:
    """The path of a memory file, refused when it or a folder above it is a link."""
    if name not in NAMES:
        raise ValueError("unknown memory file: %r" % name)
    path = os.path.join(root, MEMORY_DIR, name + ".md")
    if not _unlinked(path):
        raise StoreError("%s.md or the memory folder is a symbolic link" % name)
    return path


def _read_bytes(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except OSError:
        raise StoreError("%s cannot be read" % os.path.basename(path)) from None


def _decode(data: bytes) -> str:
    return data.decode("utf-8", "surrogateescape")


def _uses_crlf(data: Optional[bytes]) -> bool:
    if not data:
        return False
    crlf = data.count(b"\r\n")
    return crlf > 0 and crlf * 2 >= data.count(b"\n")


def _encode(text: str, like: Optional[bytes], bom: bool = True) -> bytes:
    """Encode `text` with the line endings (and, with `bom`, the byte-order mark) of `like`."""
    if _uses_crlf(like):
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8", "surrogateescape")
    if bom and like and like.startswith(BOM.encode("utf-8")):
        data = BOM.encode("utf-8") + data
    return data


def _atomic_write(path: str, data: bytes, expected: Optional[bytes]) -> None:
    """Write through a synced temp file and `os.replace`.

    Just before the replace, the file is read again: if it no longer holds `expected`
    (a hand edit landed while the save was being prepared), nothing is replaced and
    `ConcurrentEdit` is raised. People's editors do not take the lock, so only the
    instant between that check and the replace remains open.
    """
    folder = os.path.dirname(path)
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        mode = 0o644
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if _read_bytes(path) != expected:
            raise ConcurrentEdit("%s changed while it was being saved" % os.path.basename(path))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dir_fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def load(root: str, name: str) -> tuple[list[Entry], list[str]]:
    """Read a memory file without the lock. A missing file is `([], [])`."""
    real_root = os.path.realpath(root)
    try:
        path = _file_path(real_root, name)
        data = _read_bytes(path)
    except StoreError as exc:
        return [], [str(exc)]
    except OSError:
        return [], ["%s.md cannot be read" % name]
    if data is None:
        return [], []
    return parse_entries(_decode(data))


class Store:
    """Exclusive access to the memory files for writing (`with Store(root) as s:`)."""

    def __init__(self, root: str, timeout: float = 2.0) -> None:
        self.root = os.path.realpath(root)
        self.timeout = timeout
        self._fd: Optional[int] = None
        self._seen: dict[str, Optional[bytes]] = {}
        self._damaged: set[str] = set()

    def __enter__(self) -> "Store":
        state = os.path.join(self.root, MEMORY_DIR, ".state")
        if not _unlinked(state):
            raise StoreError("the memory folder or its .state folder is a symbolic link")
        try:
            os.makedirs(state, exist_ok=True)
            if not _unlinked(state):
                raise StoreError("the memory folder or its .state folder is a symbolic link")
            fd = os.open(os.path.join(state, ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        except OSError:
            raise StoreError("the store lock cannot be opened") from None
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                    os.close(fd)
                    raise
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise LockTimeout("the project memory is locked by another writer") from None
                time.sleep(_LOCK_RETRY)
        self._fd = fd
        try:
            ignore = os.path.join(state, ".gitignore")
            if os.path.islink(ignore):
                raise StoreError(".state/.gitignore is a symbolic link")
            current = _read_bytes(ignore)
            if current != b"*\n":
                _atomic_write(ignore, b"*\n", current)
        except BaseException:
            self._release()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self._release()

    def _release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
                self._seen.clear()
                self._damaged.clear()

    def _path(self, name: str) -> str:
        if self._fd is None:
            raise RuntimeError("Store is used outside its `with` block")
        return _file_path(self.root, name)

    def read(self, name: str) -> list[Entry]:
        """The file's entries. Raises `HasProblems` for a damaged file, which then cannot be written."""
        path = self._path(name)
        data = _read_bytes(path)
        self._seen.pop(name, None)
        self._damaged.discard(name)
        if data is None:
            self._seen[name] = None
            return []
        entries, problems = parse_entries(_decode(data))
        if problems:
            self._damaged.add(name)
            raise HasProblems(name, problems)
        self._seen[name] = data
        return entries

    def write(self, name: str, entries: list[Entry]) -> None:
        """Replace the file's entries. Raises `ConcurrentEdit` if it changed since `read`.

        History is append-only: it is written only through `append`. Text before the
        first entry is kept as it was read.
        """
        path = self._path(name)
        if name == "history":
            raise ValueError("history is append-only; use append")
        _check_reads_back(name, entries)
        current = _read_bytes(path)
        if name in self._damaged:
            raise ConcurrentEdit("%s.md has problems and is never rewritten" % name)
        if name not in self._seen and current is not None:
            raise ConcurrentEdit("%s.md was not read before writing" % name)
        if current != self._seen.get(name):
            raise ConcurrentEdit("%s.md changed since it was read" % name)
        header = _kept_header(current)
        text = render_entries(name, entries) if header is None else header + _render_body(entries)
        data = _encode(text, current)
        if data != current:
            _atomic_write(path, data, current)
        self._seen[name] = data

    def append(self, name: str, entries: list[Entry]) -> None:
        """Add rendered entries to history after the existing bytes, without parsing the file.

        Only history accepts appends: appending to an active file could add an id it
        already holds, which would leave the whole file with problems.
        """
        path = self._path(name)
        if name != "history":
            raise ValueError("only history accepts appends; use read and write for %s" % name)
        if not entries:
            return
        _check_reads_back(name, entries)
        current = _read_bytes(path)
        if current is None or not current.strip():
            data = _encode(render_entries(name, entries), current)
        else:
            blocks = _render_body(entries)
            prefix = "" if current.endswith(b"\n") else "\n"
            data = current + _encode(prefix + blocks, current, bom=False)
        _atomic_write(path, data, current)
        if name in self._seen and self._seen[name] == current:
            self._seen[name] = data
