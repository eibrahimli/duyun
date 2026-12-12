"""Secret gate: nothing that looks like a secret is ever kept (design §6, D5).

`find_secret` returns one fixed label, or None. A label never holds any part of
the text that was read, so callers can show it in errors and logs as it is.

Token formats are written as regex classes, so this file never matches the
secret patterns `./check` looks for.
"""
from __future__ import annotations

import math
import os
import re
import stat
from collections import Counter
from typing import Optional, Pattern

TOKEN = "token"
PRIVATE_KEY = "private key"
URL_CREDENTIALS = "credentials in URL"
SECRET_ASSIGNMENT = "secret assignment"
CREDENTIAL_VALUE = "credential value"
HIGH_ENTROPY = "high-entropy string"
ENV_VALUE = "value from .env"
LABELS = (TOKEN, PRIVATE_KEY, URL_CREDENTIALS, SECRET_ASSIGNMENT, CREDENTIAL_VALUE, HIGH_ENTROPY, ENV_VALUE)

# A token starts where a word starts, so "task-..." or "disk-..." never match.
_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"sk-(?:ant-)?[A-Za-z0-9_-]{20,}"  # Anthropic and OpenAI style keys
    r"|gh[oprsu]_[A-Za-z0-9]{30,}"  # GitHub tokens
    r"|github_pat_[A-Za-z0-9_]{30,}"
    r"|npm_[A-Za-z0-9]{30,}"
    r"|AKIA[0-9A-Z]{16}"  # AWS access key id
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"  # Slack
    r"|AIza[0-9A-Za-z_-]{35}"  # Google API key
    r"|[rs]k_(?:live|test)_[0-9A-Za-z]{10,}"  # Stripe secret and restricted keys
    r"|eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"  # JWT
    r")"
)
_BEARER_RE = re.compile(r"(?i)(?<![A-Za-z0-9])bearer[ \t]+([A-Za-z0-9._~+/-]{20,})")
_PRIVATE_KEY_RE = re.compile(r"-----BEGIN[ A-Z]*PRIVATE KEY(?: BLOCK)?-----")
# The user may be empty, as in redis and amqp URLs.
_URL_CREDENTIALS_RE = re.compile(r"(?i)(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://[^/\s:@]*:([^/\s@]+)@")

# NAME=value, NAME: value, "NAME": "value", --NAME=value, x['NAME'] = value,
# NAME ?= value (also += and :=). Not inside ${...}, where ":-" gives a default.
_SPACE = r"[^\S\r\n]*"  # spaces and tabs, a no-break space included; never a line break
_ASSIGN_RE = re.compile(
    r"""(?<![A-Za-z0-9_{-])-{0,2}["']?([A-Za-z][A-Za-z0-9_-]*)["']?\]?""" + _SPACE + r"(?:[?+:]?=|:)" + _SPACE
)
_SECRET_PARTS = frozenset(
    "KEY KEYS TOKEN TOKENS SECRET SECRETS PASSWORD PASSWORDS PASSWD PWD PASS PASSPHRASE "
    "CREDENTIAL CREDENTIALS AUTH DSN APIKEY".split()
)
_SECRET_NAMES = frozenset(("DATABASE_URL", "CONNECTION_STRING"))
_NAME_PARTS_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")

_KEYWORD_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_{])"  # not inside a NAME or a ${...} default
    r"(?:passwords?|passwd|passphrase|secrets?|tokens?|api[ _-]?key|access[ _-]?key|private[ _-]?key|credentials)"
    r"[\"'`]?(?:[^\S\r\n]+is(?:" + _SPACE + r":)?[^\S\r\n]+|" + _SPACE + r"(?:=>|->|=|:)" + _SPACE + r")"
)

_PLACEHOLDER_WHOLE_RE = re.compile(
    r"<[^<>]*>"  # <your key>
    r"|\$\{[^{}]*\}"  # ${API_KEY}
    r"|\$[A-Z_][A-Z0-9_]*"  # $API_KEY; "$up3r..." is a value
    r"|\{\{.*\}\}"  # {{ api_key }}
    r"|(?:process\.env|import\.meta\.env|os\.environ|os\.getenv|ENV|env|secrets|vars)[.\[(].*"  # env lookups
)
_PLACEHOLDER_PART_RE = re.compile(r"(?i)…|\.\.\.|(?<![a-z])(?:changeme|example)(?![a-z])|^your[-_]")
_MASK_RE = re.compile(r"[xX]{4,}|\*{3,}")  # a placeholder when it is a third of the value or more

_RUN_RE = re.compile(r"[A-Za-z0-9]{24,}")
_HEX_RE = re.compile(r"[0-9a-fA-F]+")
_DIGIT_GROUP_RE = re.compile(r"[0-9]+")
_CLASS_RES = (re.compile(r"[^\W\d_A-Z]"), re.compile(r"[A-Z]"), re.compile(r"\d"), re.compile(r"[\W_]"))
_WORD_RE = re.compile(r"\S{1,1024}")  # same bound as _MAX_VALUE_SCAN

_MIN_VALUE = 6
_MAX_VALUE_SCAN = 1024
_MIN_ENTROPY = 3.7
_MIN_DIGIT_SHARE = 0.15
_MIN_SWITCH_RATE = 0.5
_TRAILING = ".,;\"'`"
_CLOSERS = {")": "(", "]": "[", "}": "{"}


def find_secret(text: str, root: Optional[str] = None) -> Optional[str]:
    """The label of the first secret found in `text`, or None.

    With `root`, `text` is also compared with the values in the project's
    `.env` files. Those values stay in this process's memory: they are never
    written, logged, returned or put in an error.
    """
    if not isinstance(text, str):
        raise TypeError("find_secret expects str")  # before any .env value is touched
    if not text:
        return None
    if root is not None:
        matcher = _env_matcher(root)
        if matcher is not None and matcher.search(text):
            return ENV_VALUE
    for m in _TOKEN_RE.finditer(text):
        if not _is_placeholder(m.group()):
            return TOKEN
    for m in _BEARER_RE.finditer(text):
        value = m.group(1)
        if any(c.isdigit() or c.isupper() for c in value) and not _is_placeholder(value):
            return TOKEN
    if _PRIVATE_KEY_RE.search(text):
        return PRIVATE_KEY
    for m in _URL_CREDENTIALS_RE.finditer(text):
        if not _is_placeholder(m.group(1)):
            return URL_CREDENTIALS
    for m in _ASSIGN_RE.finditer(text):
        if _is_secret_name(m.group(1)) and _secret_like(_value_at(text, m.end())):
            return SECRET_ASSIGNMENT
    for m in _KEYWORD_RE.finditer(text):
        if _secret_like(_value_at(text, m.end())):
            return CREDENTIAL_VALUE
    for m in _RUN_RE.finditer(text):
        if _high_entropy(m.group()):
            return HIGH_ENTROPY
    return None


def _is_secret_name(name: str) -> bool:
    parts: list[str] = []
    for piece in re.split(r"[_-]+", name):
        if piece:
            parts.append(piece.upper())
            parts.extend(p.upper() for p in _NAME_PARTS_RE.findall(piece))
    if any(p in _SECRET_PARTS for p in parts):
        return True
    words = "_".join(p.upper() for p in _NAME_PARTS_RE.findall(name))
    return words in _SECRET_NAMES


def _value_at(text: str, i: int) -> str:
    """The value starting at `i`: a quoted string, a <placeholder>, or one word."""
    n = len(text)
    if i >= n:
        return ""
    limit = min(n, i + _MAX_VALUE_SCAN)  # bounded, so long text stays linear
    line_end = text.find("\n", i, limit)
    if line_end == -1:
        line_end = limit
    if text[i] in "\"'`":
        close = text.find(text[i], i + 1, line_end)
        if close != -1:
            return text[i + 1:close]
        i += 1
    if i < n and text[i] == "<":
        close = text.find(">", i + 1, line_end)
        if close != -1:
            return text[i:close + 1]
    m = _WORD_RE.match(text, i)
    if not m:
        return ""
    value = m.group().rstrip(_TRAILING)
    # Drop a closing bracket only when it closes nothing in the value: "${X})".
    while value and value[-1] in _CLOSERS and value.count(value[-1]) > value.count(_CLOSERS[value[-1]]):
        value = value[:-1].rstrip(_TRAILING)
    return value


def _is_placeholder(value: str) -> bool:
    if _PLACEHOLDER_WHOLE_RE.fullmatch(value) or _PLACEHOLDER_PART_RE.search(value):
        return True
    masked = sum(len(m.group()) for m in _MASK_RE.finditer(value))
    return masked > 0 and masked * 3 >= len(value)


def _secret_like(value: str) -> bool:
    if len(value) < _MIN_VALUE or any(c.isspace() for c in value) or _is_placeholder(value):
        return False
    return sum(1 for r in _CLASS_RES if r.search(value)) >= 2


def _char_class(c: str) -> int:
    if c.isdigit():
        return 0
    return 1 if c.isupper() else 2


def _high_entropy(run: str) -> bool:
    """A long letter-and-digit run that looks random rather than like a name.

    Random if its entropy is high and either digits make up a good share of it,
    spread over at least two groups (so `Name2018` stays a name), or its
    character type changes at half the places (camelCase changes far less).
    """
    n = len(run)
    if _HEX_RE.fullmatch(run) and (n < 32 or n == 40):
        return False  # short hex and 40-character git commit ids
    if _entropy(run) < _MIN_ENTROPY:
        return False
    digits = sum(1 for c in run if c.isdigit())
    if digits / n >= _MIN_DIGIT_SHARE and len(_DIGIT_GROUP_RE.findall(run)) >= 2:
        return True
    switches = sum(1 for a, b in zip(run, run[1:]) if _char_class(a) != _char_class(b))
    return switches / (n - 1) >= _MIN_SWITCH_RATE


def _entropy(s: str) -> float:
    n = len(s)
    return -sum(k / n * math.log2(k / n) for k in Counter(s).values())


# --- Values from the project's .env files (kept in memory only) ---------------

_ENV_SKIP_DIRS = frozenset(("node_modules", "vendor", "venv", "dist", "build", "target", "__pycache__"))
_ENV_SKIP_SUFFIXES = (".example", ".sample", ".template")
_ENV_MAX_DEPTH = 2  # the root, its folders and their folders: apps/web/.env
_ENV_MAX_DIRS = 5000
_ENV_MAX_ENTRIES = 20000  # per folder
_ENV_MAX_BYTES = 1024 * 1024
_ENV_MAX_QUOTED = 64 * 1024  # a quoted value with no closing quote within this is read as one line
_ENV_MIN_MIXED = 8
_ENV_MIN_SWITCHES = 5
_ENV_MIN_SPACED = 12
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")
_ENV_EXPORT_RE = re.compile(r"export\s+")
_ENV_DQUOTE_RE = re.compile(r'\\.|"', re.S)
_ENV_ESCAPE_RE = re.compile(r"\\(.)", re.S)
_ENV_ESCAPES = {"n": "\n", "r": "\n", "t": "\t"}
_HOST_RE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)

_Parts = tuple  # path parts below the root, never through a symbolic link
# Process memory only, never written anywhere:
# root -> (folder signature, .env files found); root -> (file contents, matcher).
_ENV_WALK: dict[str, tuple[tuple[tuple[_Parts, int, int], ...], list[_Parts]]] = {}
_ENV_CACHE: dict[str, tuple[tuple[tuple[_Parts, bytes], ...], Optional[Pattern[str]]]] = {}


def _env_matcher(root: str) -> Optional[Pattern[str]]:
    """A pattern matching any secret-looking .env value at word edges; None on any error."""
    try:
        contents = []
        for parts in _env_files(root):
            data = _read_env_file(root, parts)
            if data is not None:
                contents.append((parts, data))
        key = tuple(contents)
        cached = _ENV_CACHE.get(root)
        if cached is not None and cached[0] == key:
            return cached[1]
        values: set[str] = set()
        for _parts, data in contents:
            values.update(_parse_env(data.decode("utf-8", "surrogateescape")))
        matcher = None
        if values:
            alternatives = "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True))
            matcher = re.compile(r"(?<![A-Za-z0-9])(?:" + alternatives + r")(?![A-Za-z0-9])")
        _ENV_CACHE[root] = (key, matcher)
        return matcher
    except Exception:  # never let a value reach an error message or a traceback
        return None


def _env_files(root: str) -> list[_Parts]:
    """`.env` and `.env.*` files, walked once per process and again when a folder changes."""
    cached = _ENV_WALK.get(root)
    if cached is not None:
        signature = _folder_signature(root, [d for d, _m, _i in cached[0]])
        if signature == cached[0]:
            return cached[1]
    folders: list[_Parts] = []
    files: list[_Parts] = []
    fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))  # the root itself may be a link
    try:
        _walk(fd, (), folders, files)
    finally:
        os.close(fd)
    _ENV_WALK[root] = (_folder_signature(root, folders), files)
    return files


def _walk(fd: int, prefix: _Parts, folders: list[_Parts], files: list[_Parts]) -> None:
    if len(folders) >= _ENV_MAX_DIRS:
        return
    folders.append(prefix)
    entries = []
    try:
        with os.scandir(fd) as it:
            for n, entry in enumerate(it):
                if n >= _ENV_MAX_ENTRIES:
                    break
                try:
                    if entry.is_symlink():
                        continue
                    entries.append((entry.name, entry.is_dir(follow_symlinks=False), entry.is_file(follow_symlinks=False)))
                except OSError:
                    continue
    except OSError:
        return
    entries.sort()
    for name, is_dir, is_file in entries:
        if is_file and _is_env_name(name):
            files.append(prefix + (name,))
    if len(prefix) >= _ENV_MAX_DEPTH:
        return
    for name, is_dir, _is_file in entries:
        if not is_dir or name.startswith(".") or name in _ENV_SKIP_DIRS:
            continue
        try:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)  # refuses a folder swapped for a link
        except OSError:
            continue
        try:
            _walk(child, prefix + (name,), folders, files)
        finally:
            os.close(child)


def _folder_signature(root: str, folders: list[_Parts]) -> tuple[tuple[_Parts, int, int], ...]:
    out = []
    for parts in folders:
        try:
            st = os.lstat(os.path.join(root, *parts))
            out.append((parts, st.st_ino, st.st_mtime_ns))
        except OSError:
            out.append((parts, -1, -1))
    return tuple(out)


def _is_env_name(name: str) -> bool:
    if name == ".env":
        return True
    return name.startswith(".env.") and not name.endswith(_ENV_SKIP_SUFFIXES)


def _read_env_file(root: str, parts: _Parts) -> Optional[bytes]:
    """The file's bytes, opened folder by folder without following any link."""
    try:
        fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return None
    try:
        for name in parts[:-1]:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        file_fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=fd)
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _ENV_MAX_BYTES:
            return None
        with os.fdopen(file_fd, "rb") as f:
            file_fd = -1
            data = f.read(_ENV_MAX_BYTES + 1)
        return data if len(data) <= _ENV_MAX_BYTES else None
    except OSError:
        return None
    finally:
        if file_fd != -1:
            os.close(file_fd)


def _parse_env(text: str) -> set[str]:
    """Secret-looking values of `NAME=value` lines: quoted, escaped, `export`ed, commented."""
    values: set[str] = set()
    text = text.lstrip("﻿")
    n = len(text)
    pos = 0
    while pos < n:
        eol = text.find("\n", pos)
        eol = n if eol == -1 else eol
        line_start, next_pos = pos, eol + 1
        pos = next_pos
        line = text[line_start:eol]
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        offset = line_start + len(line) - len(stripped)
        m = _ENV_EXPORT_RE.match(stripped)
        if m:
            stripped, offset = stripped[m.end():], offset + m.end()
        name, sep, raw = stripped.partition("=")
        name = name.strip()
        if not sep or not _ENV_NAME_RE.fullmatch(name):
            continue
        start = text.index("=", offset) + 1
        while start < eol and text[start] in " \t":
            start += 1
        quote = text[start] if start < eol else ""
        pieces: list[str]
        if quote in ("'", '"', "`"):
            end = _closing_quote(text, start + 1, quote)
            if end != -1:
                body = text[start + 1:end]
                if quote == '"':
                    body = _ENV_ESCAPE_RE.sub(lambda e: _ENV_ESCAPES.get(e.group(1), e.group(1)), body)
                pieces = body.split("\n")
                after = text.find("\n", end)
                pos = n if after == -1 else after + 1
            else:
                pieces = [text[start:eol]]
        else:
            pieces = [text[start:eol].split(" #", 1)[0].split("\t#", 1)[0]]
        for piece in pieces:
            values.update(_secret_parts(name, piece.strip()))
    return values


def _closing_quote(text: str, start: int, quote: str) -> int:
    limit = min(len(text), start + _ENV_MAX_QUOTED)
    if quote != '"':
        return text.find(quote, start, limit)
    for m in _ENV_DQUOTE_RE.finditer(text, start, limit):
        if m.group() == '"':
            return m.start()
    return -1


def _secret_parts(name: str, piece: str) -> set[str]:
    """The piece itself, its words and any URL password, where each counts as secret."""
    out: set[str] = set()
    if not piece:
        return out
    words = piece.split()
    if len(words) > 1:
        if find_secret(piece) is not None or (
            len(piece) >= _ENV_MIN_SPACED and _name_ends_secret(name) and not _is_placeholder(piece)
        ):
            out.add(piece)
    for word in words:
        if _counts_as_secret(name, word):
            out.add(word)
        for m in _URL_CREDENTIALS_RE.finditer(word):
            if _secret_like(m.group(1)):
                out.add(m.group(1))
    return out


def _name_ends_secret(name: str) -> bool:
    """`DB_PASSWORD` or `apiKey` yes; `PASSWORD_HASHER` or `AUTH_URL` no."""
    pieces = [p for p in re.split(r"[_-]+", name) if p]
    if not pieces:
        return False
    last = pieces[-1]
    camel = _NAME_PARTS_RE.findall(last)
    if last.upper() in _SECRET_PARTS or (camel and camel[-1].upper() in _SECRET_PARTS):
        return True
    return "_".join(p.upper() for p in _NAME_PARTS_RE.findall(name)) in _SECRET_NAMES


def _counts_as_secret(name: str, value: str) -> bool:
    """Only values worth refusing, so `production`, `3000` or `us-east-1` never block.

    A value counts when the gate flags it on its own, when it is secret-like
    under a name ending in a secret word and is not a URL, path or host name,
    or when it mixes uppercase, lowercase and digits the way random text does.
    """
    if _is_placeholder(value):
        return False
    if find_secret(value) is not None:
        return True
    if _name_ends_secret(name) and _secret_like(value) and not _is_location(value):
        return True
    if len(value) < _ENV_MIN_MIXED or "/" in value or value.startswith("-"):
        return False
    if not all(r.search(value) for r in _CLASS_RES[:3]):
        return False
    alnum = [c for c in value if c.isalnum()]
    switches = sum(1 for a, b in zip(alnum, alnum[1:]) if _char_class(a) != _char_class(b))
    return switches >= _ENV_MIN_SWITCHES


def _is_location(value: str) -> bool:
    return "://" in value or value.startswith(("/", "./", "../", "~/")) or bool(_HOST_RE.fullmatch(value))
