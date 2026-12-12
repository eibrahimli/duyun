"""Secret gate: nothing that looks like a secret is ever kept (design §6, D5).

`find_secret` returns one fixed label, or None. A label never holds any part of
the text that was read, so callers can show it in errors and logs as it is.

Token formats are written as regex classes, so this file never matches the
secret patterns `./check` looks for.
"""
from __future__ import annotations

import errno
import math
import os
import re
import stat
from collections import Counter, deque
from typing import Iterable, Iterator, Optional, Pattern

TOKEN = "token"
PRIVATE_KEY = "private key"
URL_CREDENTIALS = "credentials in URL"
SECRET_ASSIGNMENT = "secret assignment"
CREDENTIAL_VALUE = "credential value"
HIGH_ENTROPY = "high-entropy string"
ENV_VALUE = "value from .env"
CHECK_FAILED = "secret check failed"  # the check could not finish: save nothing
LABELS = (TOKEN, PRIVATE_KEY, URL_CREDENTIALS, SECRET_ASSIGNMENT, CREDENTIAL_VALUE, HIGH_ENTROPY, ENV_VALUE, CHECK_FAILED)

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
    r"""(?<![A-Za-z0-9_{-])-{0,2}["']?([A-Za-z][A-Za-z0-9_-]*)["']?\]?"""
    + _SPACE + r"(?P<sep>[?+:]?=|:)(?P<gap>" + _SPACE + ")"
)
_SECRET_PARTS = frozenset(
    "KEY KEYS TOKEN TOKENS SECRET SECRETS PASSWORD PASSWORDS PASSWD PWD PASS PASSPHRASE "
    "CREDENTIAL CREDENTIALS AUTH DSN APIKEY".split()
)
_SECRET_NAMES = frozenset(("DATABASE_URL", "CONNECTION_STRING"))
# Names written as one word: a word ending in one of these is a secret name
# (PGPASSWORD, AUTHTOKEN, CLIENTSECRET); TOKENIZER or SECRETARY are not.
_END_WORDS = ("PASSWORD", "PASSWD", "PASSPHRASE", "SECRET", "TOKEN", "CREDENTIAL", "CREDENTIALS", "APIKEY")
_KEY_PREFIXES = (
    "API", "ACCESS", "SECRET", "PRIVATE", "SIGNING", "ENCRYPTION", "MASTER", "LICENSE",
    "DEPLOY", "SSH", "AUTH", "CLIENT", "APP", "PASS",
)  # SECRETKEY, SIGNINGKEY yes; MONKEY, TURKEY no
_NOT_PASS = frozenset("BYPASS COMPASS SURPASS TRESPASS OVERPASS UNDERPASS ENCOMPASS".split())
_NOT_PWD = frozenset(("OLDPWD",))
_PASSWORD_END_WORDS = ("PASSWORD", "PASSWD", "PASSPHRASE")
# camelCase words all count, unless the last one says what the name is about:
# sessionTokenHandler, accessTokenExpiry are not secrets; secretKeyBase, apiKeyV2 are.
_CAMEL_TAILS = frozenset(
    "HANDLER EXPIRY EXPIRES EXPIRATION COUNT TYPE URL URI PATH FILE DIR ID IDS NAME LENGTH TTL SIZE "
    "LIMIT FIELD HEADER PREFIX SUFFIX FORMAT MODE STORE PROVIDER SERVICE MANAGER FACTORY BUILDER "
    "VALIDATOR PARSER COOKIE ENDPOINT".split()
)
_TITLE_WORD_RE = re.compile(r"[A-Z][a-z]+")
# Short passwords: a value of 4 or more characters after a password name. One
# character type is enough in NAME=value or in quotes, unless it is one of these.
_MIN_SHORT = 4
_NOT_PASSWORDS = frozenset(
    "true false yes no on off null none nil empty blank unset required optional disabled enabled "
    "hidden masked redacted secret password passwd passphrase string str text bool boolean int "
    "integer number default todo tbd prompt ask vault same".split()
)
_QUOTES = "\"'`"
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

    If the check cannot finish (an unreadable or oversized `.env` file, text
    that is not a str, any unexpected error), the answer is `secret check
    failed`, so the caller saves nothing. A missing `.env` file is fine.
    """
    try:
        if not isinstance(text, str):
            return CHECK_FAILED
        if root is not None:
            matcher = _env_matcher(root)
            if matcher is not None and matcher.search(text):
                return ENV_VALUE
        return _scan(text)
    except Exception:  # never let an error, or a value in it, through; never say "no secret"
        return CHECK_FAILED


def _scan(text: str) -> Optional[str]:
    """The rules that need nothing but the text."""
    if not text:
        return None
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
        name = m.group(1)
        if not _is_secret_name(name):
            continue
        value = _value_at(text, m.end())
        if _secret_like(value):
            return SECRET_ASSIGNMENT
        kind = _password_kind(name)
        if not kind:
            continue
        quoted = m.end() < len(text) and text[m.end()] in _QUOTES
        one_type = kind == "strong" or (
            kind == "bare" and (quoted or (name.isupper() and m.group("sep").endswith("=")) or _many_digits(value))
        )
        if _short_password(value, one_type_ok=one_type):
            return SECRET_ASSIGNMENT
    for m in _KEYWORD_RE.finditer(text):
        value = _value_at(text, m.end())
        if _secret_like(value):
            return CREDENTIAL_VALUE
        if m.group().lower().startswith("pass") and _short_password(value, one_type_ok=False):
            return CREDENTIAL_VALUE
    for m in _RUN_RE.finditer(text):
        if _high_entropy(m.group()):
            return HIGH_ENTROPY
    return None


def _name_words(name: str) -> list[str]:
    """Each `_`/`-` piece, and its camelCase words unless the last is a tail such as Handler."""
    words: list[str] = []
    for piece in re.split(r"[_-]+", name):
        if piece:
            words.append(piece.upper())
            camel = [c.upper() for c in _NAME_PARTS_RE.findall(piece)]
            if len(camel) > 1 and camel[-1] not in _CAMEL_TAILS:
                words.extend(camel)
    return words


def _name_tokens(name: str) -> list[str]:
    return [c.upper() for c in _NAME_PARTS_RE.findall(name)]


def _is_secret_name(name: str) -> bool:
    words = _name_words(name)
    if any(w in _SECRET_PARTS or _ends_in_secret_word(w) for w in words):
        return True
    return "_".join(p.upper() for p in _NAME_PARTS_RE.findall(name)) in _SECRET_NAMES


def _ends_in_secret_word(word: str) -> bool:
    if word.endswith(_END_WORDS):
        return True
    if word.endswith("PWD"):
        return not word.endswith(tuple(_NOT_PWD))
    if word.endswith("PASS"):
        return not word.endswith(tuple(_NOT_PASS))  # cacheBypass, digitalCompass
    return word.endswith("KEY") and len(word) > 3 and word[:-3].endswith(_KEY_PREFIXES)


def _last_word(name: str) -> str:
    tokens = _name_tokens(name)
    return tokens[-1] if tokens else ""


def _password_kind(name: str) -> str:
    """How a password name treats short values.

    `strong`: a word before a password word (DB_PASSWORD, PGPASSWORD, dbPassword,
    ADMIN_PWD): one character type is enough. `bare`: only `password`, `passwd`
    or `passphrase`: one type only in quotes, after an all-caps name and `=`, or
    as 6+ digits. `pass`: a word before PASS (SMTP_PASS, DBPASS): two types.
    `""`: not a password name, so bare `pass` and `PWD` never are.
    """
    tokens = _name_tokens(name)
    if not tokens:
        return ""
    last = tokens[-1]
    bare = len(tokens) == 1 and last in ("PASSWORD", "PASSWD", "PASSPHRASE", "PASS", "PWD")
    if last.endswith(_PASSWORD_END_WORDS):
        return "bare" if bare else "strong"
    if last.endswith("PWD") and not last.endswith(tuple(_NOT_PWD)):
        return "" if bare else "strong"
    if last.endswith("PASS") and not last.endswith(tuple(_NOT_PASS)):
        return "" if bare else "pass"
    return ""


def _many_digits(value: str) -> bool:
    return len(value) >= _MIN_VALUE and value.isdigit()


def _ends_like_secret_name(name: str) -> bool:
    """The name's last word is a secret word: DB_PASSWORD, apiKey; not PASSWORD_HASHER."""
    last = _last_word(name)
    if last in _SECRET_PARTS or _ends_in_secret_word(last):
        return True
    return "_".join(_name_tokens(name)) in _SECRET_NAMES


def _short_password(value: str, one_type_ok: bool) -> bool:
    if len(value) < _MIN_SHORT or any(c.isspace() for c in value) or _is_placeholder(value):
        return False
    if value.lower() in _NOT_PASSWORDS or value.startswith(("/", "~")):
        return False
    types = 1 if _TITLE_WORD_RE.fullmatch(value) else sum(1 for r in _CLASS_RES if r.search(value))
    return types >= 2 or one_type_ok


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
_ENV_MAX_BYTES = 1024 * 1024  # a bigger .env file fails the check
_ENV_MAX_LINE = 64 * 1024  # a longer line fails the check
_ENV_COMMON_NAMES = (".env", ".env.local", ".env.development", ".env.production", ".env.test", ".env.staging")
_ENV_MAX_QUOTED_LINES = 200  # a quote not closed within this many lines is read as one line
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
# A path part that vanished, or is a link: the file is skipped, as if missing.
_SKIP_ERRNOS = frozenset((errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EMLINK))
# A folder that cannot be opened for lack of permission is skipped (a root-owned
# docker volume must not block every save); any other folder error fails the check.
_SKIP_FOLDER_ERRNOS = _SKIP_ERRNOS | {errno.EACCES, errno.EPERM}

_Parts = tuple  # path parts below the root, never through a symbolic link
_Signature = tuple  # (inode, size, mtime_ns, ctime_ns) of an opened file
# Process memory only, never written anywhere, and never file contents:
_ENV_WALK: dict[str, tuple[tuple[tuple[_Parts, int, int, int], ...], list[_Parts]]] = {}  # root -> folders, files
_ENV_VALUES: dict[tuple[str, _Parts], tuple[_Signature, frozenset[str]]] = {}  # file -> its secret values
_ENV_CACHE: dict[str, tuple[frozenset[str], Optional[Pattern[str]]]] = {}  # root -> values, matcher


class _CheckFailed(Exception):
    """The .env comparison could not be done; the message never holds a value."""


def _env_matcher(root: str) -> Optional[Pattern[str]]:
    """A pattern matching any secret-looking .env value at word edges, or None if there is none.

    Raises when an existing .env file cannot be checked; a missing one is fine.
    """
    values: set[str] = set()
    files = _env_files(root)
    current = set(files)
    for stale in [k for k in _ENV_VALUES if k[0] == root and k[1] not in current]:
        del _ENV_VALUES[stale]  # forget the values of files that are gone
    for parts in files:
        values.update(_env_file_values(root, parts))
    key = frozenset(values)
    cached = _ENV_CACHE.get(root)
    if cached is not None and cached[0] == key:
        return cached[1]
    matcher = None
    if key:
        alternatives = "|".join(re.escape(v) for v in sorted(key, key=len, reverse=True))
        matcher = re.compile(r"(?<![A-Za-z0-9])(?:" + alternatives + r")(?![A-Za-z0-9])")
        re.purge()  # keep the pattern, which holds the values, out of re's own cache
    _ENV_CACHE[root] = (key, matcher)
    return matcher


def _open_root(root: str) -> Optional[int]:
    try:
        return os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))  # the root itself may be a link
    except OSError as e:
        if e.errno in _SKIP_ERRNOS:
            return None  # no project folder: nothing to compare with
        raise _CheckFailed("project folder unreadable") from None


def _env_files(root: str) -> list[_Parts]:
    """`.env` and `.env.*` files, walked once per process and again when a folder changes."""
    cached = _ENV_WALK.get(root)
    if cached is not None:
        if _folder_signature(root, [entry[0] for entry in cached[0]]) == cached[0]:
            return cached[1]
    fd = _open_root(root)
    if fd is None:
        return []
    folders: list[_Parts] = []
    files: list[_Parts] = []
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
    crowded = False
    try:
        with os.scandir(fd) as it:
            for n, entry in enumerate(it):
                if n >= _ENV_MAX_ENTRIES:
                    crowded = True
                    break
                try:
                    if entry.is_symlink():
                        continue
                    entries.append((entry.name, entry.is_dir(follow_symlinks=False), entry.is_file(follow_symlinks=False)))
                except OSError as e:
                    if e.errno not in _SKIP_ERRNOS:
                        raise _CheckFailed("folder unreadable") from None
    except OSError as e:
        if e.errno in _SKIP_FOLDER_ERRNOS:
            return
        raise _CheckFailed("folder unreadable") from None
    if crowded:  # too many entries to list: still look for the usual names directly
        seen = {name for name, _d, _f in entries}
        for name in _ENV_COMMON_NAMES:
            if name in seen:
                continue
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError as e:
                if e.errno in _SKIP_FOLDER_ERRNOS:
                    continue
                raise _CheckFailed("folder unreadable") from None
            if stat.S_ISREG(st.st_mode):
                entries.append((name, False, True))
    entries.sort()
    for name, _is_dir, is_file in entries:
        if is_file and _is_env_name(name):
            files.append(prefix + (name,))
    if len(prefix) >= _ENV_MAX_DEPTH:
        return
    for name, is_dir, _is_file in entries:
        if not is_dir or name.startswith(".") or name in _ENV_SKIP_DIRS:
            continue
        try:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)  # refuses a folder swapped for a link
        except OSError as e:
            if e.errno in _SKIP_FOLDER_ERRNOS:
                folders.append(prefix + (name,))  # watched, so a later chmod is seen
                continue
            raise _CheckFailed("folder unreadable") from None
        try:
            _walk(child, prefix + (name,), folders, files)
        finally:
            os.close(child)


def _folder_signature(root: str, folders: list[_Parts]) -> tuple[tuple[_Parts, int, int, int], ...]:
    out = []
    for parts in folders:
        try:
            st = os.lstat(os.path.join(root, *parts))
            out.append((parts, st.st_ino, st.st_mtime_ns, st.st_ctime_ns))  # ctime: chmod too
        except OSError:
            out.append((parts, -1, -1, -1))
    return tuple(out)


def _is_env_name(name: str) -> bool:
    if name == ".env":
        return True
    return name.startswith(".env.") and not name.endswith(_ENV_SKIP_SUFFIXES)


def _env_file_values(root: str, parts: _Parts) -> frozenset[str]:
    """One file's secret values: read line by line, kept per file until it changes."""
    fd = _open_env_file(root, parts)
    if fd is None:
        _ENV_VALUES.pop((root, parts), None)
        return frozenset()
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return frozenset()  # a FIFO or device is not an env file
        if st.st_size > _ENV_MAX_BYTES:
            raise _CheckFailed(".env file too big")
        signature = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        cached = _ENV_VALUES.get((root, parts))
        if cached is not None and cached[0] == signature:
            return cached[1]
        with os.fdopen(fd, "rb") as f:
            fd = -1
            values = frozenset(_parse_env_lines(_read_lines(f)))
        _ENV_VALUES[(root, parts)] = (signature, values)
        return values
    except OSError:
        raise _CheckFailed(".env file unreadable") from None
    finally:
        if fd != -1:
            os.close(fd)


def _open_env_file(root: str, parts: _Parts) -> Optional[int]:
    """The file opened folder by folder without following any link; None if it is gone."""
    fd = _open_root(root)
    if fd is None:
        return None
    try:
        for name in parts[:-1]:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(parts[-1], _FILE_FLAGS, dir_fd=fd)
    except OSError as e:
        if e.errno in _SKIP_ERRNOS:
            return None
        raise _CheckFailed(".env file unreadable") from None
    finally:
        os.close(fd)


def _read_lines(f) -> Iterator[str]:  # type: ignore[no-untyped-def]
    """Decoded lines without their line ending; at most one line held at a time."""
    total = 0
    first = True
    while True:
        raw = f.readline(_ENV_MAX_LINE + 1)
        if not raw:
            return
        total += len(raw)
        if total > _ENV_MAX_BYTES:
            raise _CheckFailed(".env file too big")  # it grew while being read
        if len(raw) > _ENV_MAX_LINE and not raw.endswith(b"\n"):
            raise _CheckFailed(".env line too long")
        line = raw.decode("utf-8", "surrogateescape").rstrip("\r\n")
        if first:
            line, first = line.lstrip("﻿"), False
        yield line


class _Lines:
    """Lines with a bounded look-ahead, for quoted values that span lines."""

    def __init__(self, lines: Iterable[str]) -> None:
        self._it = iter(lines)
        self._ahead: deque[str] = deque()
        self.next_index = 0  # index of the line the next take() returns

    def take(self) -> Optional[str]:
        if self._ahead:
            line: Optional[str] = self._ahead.popleft()
        else:
            line = next(self._it, None)
        if line is not None:
            self.next_index += 1
        return line

    def peek(self, k: int) -> Optional[str]:
        """The k-th line ahead (0 = the next one), reading more if needed."""
        while len(self._ahead) <= k:
            line = next(self._it, None)
            if line is None:
                return None
            self._ahead.append(line)
        return self._ahead[k]


def _parse_env_lines(lines: Iterable[str]) -> set[str]:
    """Secret-looking values of `NAME=value` lines: quoted, escaped, `export`ed, commented."""
    values: set[str] = set()
    src = _Lines(lines)
    no_close = {"'": -1, '"': -1, "`": -1}  # a line index up to which no closing quote exists
    while True:
        line = src.take()
        if line is None:
            break
        index = src.next_index - 1
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _ENV_EXPORT_RE.match(stripped)
        if m:
            stripped = stripped[m.end():]
        name, sep, raw = stripped.partition("=")
        name = name.strip()
        if not sep or not _ENV_NAME_RE.fullmatch(name):
            continue
        raw = raw.lstrip(" \t")
        quote = raw[:1]
        pieces: list[str]
        if quote in ("'", '"', "`"):
            found = _quoted_body(raw[1:], quote, src, index, no_close)
            if found is None:
                pieces = [raw, raw[1:]]  # never closed: with and without the quote
            else:
                body, spanned = found
                if quote == '"':
                    body = _ENV_ESCAPE_RE.sub(lambda e: _ENV_ESCAPES.get(e.group(1), e.group(1)), body)
                pieces = body.split("\n")
                for other in spanned:  # a line inside the quotes may still be NAME=value
                    other_name, other_value = _simple_assignment(other)
                    if other_name:
                        values.update(_secret_parts(other_name, other_value))
        else:
            pieces = [raw.split(" #", 1)[0].split("\t#", 1)[0]]
        for piece in pieces:
            values.update(_secret_parts(name, piece.strip()))
    return values


def _quoted_body(
    rest: str, quote: str, src: _Lines, index: int, no_close: dict[str, int]
) -> Optional[tuple[str, list[str]]]:
    """The text up to the closing quote and the lines it spans; None if it never closes.

    Each line is searched for a given quote at most once, so stray quotes stay linear.
    """
    end = _closing_quote(rest, quote)
    if end != -1:
        return rest[:end], []
    limit = index + _ENV_MAX_QUOTED_LINES
    if no_close[quote] >= limit:
        return None
    k = max(0, no_close[quote] - index)  # lines up to no_close are known to hold no closing quote
    while index + 1 + k <= limit:
        line = src.peek(k)
        if line is None:
            no_close[quote] = 1 << 60  # end of file: no later quote of this kind closes
            return None
        end = _closing_quote(line, quote)
        if end != -1:
            spanned = [src.take() or "" for _ in range(k)]
            src.take()
            return "\n".join([rest] + spanned + [line[:end]]), spanned
        k += 1
    no_close[quote] = index + k
    return None


def _simple_assignment(line: str) -> tuple[str, str]:
    """`NAME=value` on one line, quotes around the value removed; ("", "") if not one."""
    stripped = line.strip()
    m = _ENV_EXPORT_RE.match(stripped)
    if m:
        stripped = stripped[m.end():]
    name, sep, raw = stripped.partition("=")
    name = name.strip()
    if not sep or not _ENV_NAME_RE.fullmatch(name):
        return "", ""
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] in "'\"`" and raw[-1] == raw[0]:
        raw = raw[1:-1]
    return name, raw.lstrip("'\"`")


def _closing_quote(text: str, quote: str) -> int:
    if quote != '"':
        return text.find(quote)
    for m in _ENV_DQUOTE_RE.finditer(text):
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
        if _scan(piece) is not None or (
            len(piece) >= _ENV_MIN_SPACED and _ends_like_secret_name(name) and not _is_placeholder(piece)
        ):
            out.add(piece)
    for word in words:
        if _counts_as_secret(name, word, whole=len(words) == 1):
            out.add(word)
        for m in _URL_CREDENTIALS_RE.finditer(word):
            if _secret_like(m.group(1)) or _short_password(m.group(1), one_type_ok=False):
                out.add(m.group(1))
    return out


def _counts_as_secret(name: str, value: str, whole: bool = True) -> bool:
    """Only values worth refusing, so `production`, `3000` or `us-east-1` never block.

    A value counts when the gate flags it on its own; when it follows a name
    ending in a secret word and is secret-like, or is a short password as
    `_scan` reads one in `NAME=value` (so `DB_PASSWORD=postgres` counts and
    `DB_HOST=postgres` does not), and is not a URL or path (nor a host name,
    except after a password name); or when it mixes uppercase, lowercase and
    digits the way random text does. `whole` is False for one word of a spaced
    value: like `_scan`, it then needs two character types as a short password.
    """
    if _is_placeholder(value):
        return False
    if _scan(value) is not None:
        return True
    kind = _password_kind(name)
    password = kind != ""
    if _ends_like_secret_name(name) and not _is_location(value, hosts=not password):
        if _secret_like(value):
            return True
        # Every .env line is NAME=value, so one character type is enough as in
        # `_scan`: REDIS_PASSWORD=willow, PASSWORD=willow; SMTP_PASS needs two.
        one_type = whole and (kind == "strong" or (kind == "bare" and (name.isupper() or _many_digits(value))))
        if password and _short_password(value, one_type_ok=one_type):
            return True
    if len(value) < _ENV_MIN_MIXED or "/" in value or value.startswith("-"):
        return False
    if not all(r.search(value) for r in _CLASS_RES[:3]):
        return False
    alnum = [c for c in value if c.isalnum()]
    switches = sum(1 for a, b in zip(alnum, alnum[1:]) if _char_class(a) != _char_class(b))
    return switches >= _ENV_MIN_SWITCHES


def _is_location(value: str, hosts: bool = True) -> bool:
    """A URL or path, or (with `hosts`) a dotted lowercase host name; a password like `hunter2.0` is not."""
    if "://" in value or value.startswith(("/", "./", "../", "~/")):
        return True
    return hosts and bool(_HOST_RE.fullmatch(value))
