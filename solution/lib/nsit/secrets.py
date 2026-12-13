"""Secret guard: decide whether text may be kept, and find where secrets are.

Four detectors, in this order (a later one skips text an earlier one already flagged):

1. known formats: provider keys, private key blocks, JWTs, URLs with a password;
2. a value after a word such as password, PIN or token (by context);
3. high-entropy tokens and long hex strings that aren't git objects;
4. values from the project's ``.env`` files, read fresh on each call and kept in memory only.

Hits name only the detector or the ``.env`` key, never the value. Much of the code below
exists to let ordinary code through: identifiers (``max_tokens``, ``passwordHash``,
``getUserAuthToken``), paths, env-var references and placeholders are not secrets.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter, namedtuple
from pathlib import Path
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:
    from typing import Dict, Iterable, List, Optional, Tuple, Union

Verdict = namedtuple("Verdict", "status reasons")
Hit = namedtuple("Hit", "start end reason")

CLEAN, SECRET, FAILED = "clean", "secret", "failed"
FAILED_REASON = "the secret check failed"

# ---------------------------------------------------------------- known formats

_B = r"(?<![A-Za-z0-9_])"  # no match inside a longer word ("risk-..." is not "sk-...")
KNOWN = (
    ("Anthropic or OpenAI API key", re.compile(_B + r"sk-(?:ant-)?[A-Za-z0-9_-]{20,}")),
    ("GitHub token", re.compile(_B + r"(?:(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("npm token", re.compile(_B + r"npm_[A-Za-z0-9]{30,}")),
    ("AWS access key ID", re.compile(_B + r"AKIA[0-9A-Z]{16}(?![0-9A-Z])")),
    ("Slack token", re.compile(_B + r"xox[abprs]-[A-Za-z0-9-]{10,}")),
    ("private key block", re.compile(r"-{5}BEGIN[A-Z ]* PRIVATE KEY-{5}")),
    ("JWT", re.compile(_B + r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")),
)
URL_CREDS = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:(?P<val>[^/\s@]+)@")
BEARER = re.compile(r"\b[Bb]earer +(?P<val>[A-Za-z0-9._~+/-]{20,})")

# ---------------------------------------------------------------- by context

# The keyword ends a word: "DB_PASSWORD", "dbPassword" and "api-key" count, but not
# "password_hash", "passwordHash", "tokenizer" or "max_tokens". A closing quote or backtick
# may follow (JSON keys, `markdown`). Then "=" or ":", or blanks and an optional "is"/"was".
KEYWORD = re.compile(
    r"(?P<kw>pass(?:word|wd|code|phrase)|pwd|pin|secret|token|api[ _-]?key|credentials?)"
    r"(?![A-Za-z0-9_])[\"'`]?"
    r"(?:(?P<sep>[ \t]*[:=][ \t]*)|[ \t]+(?:(?:is|was)[ \t]+)?)"
    r"(?P<val>\S+)",
    re.I)
KEYWORD_NAMES = {
    "password": "password", "passwd": "password", "pwd": "password", "passcode": "passcode",
    "passphrase": "passphrase", "pin": "PIN", "secret": "secret", "token": "token",
    "credential": "credentials", "credentials": "credentials",
}
# A variable named with one of these holds a secret rather than being one.
SECRET_WORDS = frozenset(KEYWORD_NAMES) | {"key", "apikey"}
# Keywords whose value is chosen by a person: an identifier after them is still refused.
CHOSEN = frozenset({"password", "passcode", "passphrase", "PIN"})
COMMON_WORDS = frozenset("""
    see from in stored required none limit is was the a an to for of on at by with via and
    or not no must should will can may be set unset here there it this that your our their
    field value values env file files true false null nil undefined empty missing optional
    str string int integer number bool boolean bytes any object type name length count size
    changed reset rotated expired manager only used needed protected hidden masked redacted
    n/a tbd todo
""".split())
PLACEHOLDER = re.compile(
    r"<.*|\[[A-Za-z _-]*\]|\$\{.*|\$\(.*|\$[A-Z_][A-Z0-9_]*|%[A-Za-z_]\w*%|\{\{.*"
    r"|%[-#0-9.]*[A-Za-z]|\{[\w.]*\}.*"  # format strings: %r, %s, {0}, {name}
    r"|x+|X+|(?:~|\.\.?)?/.*"  # xxxx, and paths: /etc/x, ~/.aws/credentials, ./key.pem
    r"|(?:process\.env|os\.environ|os\.getenv|getenv|ENV\[|env\(|secrets\.|vars\.).*",
    re.S)
# Code, not a value: a call, a subscript or a dotted name (token = next(g),
# password = auth[2], token = self.config.api_token). Only when unquoted.
CODE = re.compile(r"[A-Za-z_][\w.]*[(\[].*|[A-Za-z_]+(?:\.[A-Za-z_]+)+", re.S)
NAME_PARTS = re.compile(r"[_.]+|(?<=[a-z0-9])(?=[A-Z])")
ENV_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_.]*")
_PUNCT = ".,;:!?)]}*"
_QUOTES = "\"'`"

# ---------------------------------------------------------------- entropy

TOKEN = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{20,}={0,2}(?![A-Za-z0-9+/_-])")
HEX = re.compile(r"[0-9a-fA-F]+")
UUID = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9A-Za-z])")
WORD_PART = re.compile(r"[A-Z]?[a-z]{3,}")
TOKEN_PART = re.compile(r"[^/_+-]+")
RUN = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
MIN_TOKEN, MIN_HEX, MIN_BITS = 20, 32, 4.0
# Identifiers and paths are made of words: average run length (camelCase, digits and
# separators split runs) of 3 or more. Random tokens average about 2 (measured on the
# Python standard library and on generated tokens; see the T02 PR).
MIN_WORDY = 3.0

# ---------------------------------------------------------------- .env

ENV_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv"})
ENV_SKIP_SUFFIXES = (".example", ".sample", ".template")
ENV_MAX_DEPTH = 3
ENV_MAX_READ = 1024 * 1024
ENV_LINE = re.compile(r"\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?P<val>.*)")
SECRET_KEY_PART = re.compile(
    r"PASS|PASSWORDS?|PASSWD|PASSCODE|PASSPHRASE|PWD|PIN|SECRETS?|TOKENS?|KEYS?|APIKEY|AUTH"
    r"|AUTHTOKEN|CREDENTIALS?")
NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?")
BOOLEAN = frozenset({"true", "false", "yes", "no", "on", "off"})
PLAIN_URL = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^\s@]*")
MIN_SECRET_VALUE, MIN_OTHER_VALUE = 4, 12


# ---------------------------------------------------------------- public

def check(texts: Iterable[str], root: Union[str, Path, None]) -> Verdict:
    """clean only when every text was fully checked and nothing was found; secret with
    the detector or key names; failed on any error. Never raises."""
    try:
        envs = _env_values(root)
        cache = {}  # type: Dict[str, bool]
        reasons = []  # type: List[str]
        for text in texts:
            for hit in _scan_text(text, root, envs, cache):
                if hit.reason not in reasons:
                    reasons.append(hit.reason)
        if reasons:
            return Verdict(SECRET, reasons)
        return Verdict(CLEAN, [])
    except Exception:  # noqa: BLE001 - any failure must fail closed
        return Verdict(FAILED, [FAILED_REASON])


def find(text: str, root: Union[str, Path, None]) -> List[Hit]:
    """Where each secret in text is, sorted by position. Raises on internal error."""
    return _scan_text(text, root, _env_values(root), {})


# ---------------------------------------------------------------- scanning

def _scan_text(text: str, root: Union[str, Path, None], envs: List[Tuple[str, str]],
               cache: Dict[str, bool]) -> List[Hit]:
    if not isinstance(text, str):
        raise TypeError("text must be str")
    hits = []  # type: List[Hit]

    def add(start: int, end: int, reason: str) -> None:
        if not any(start < h.end and h.start < end for h in hits):
            hits.append(Hit(start, end, reason))

    for reason, pattern in KNOWN:
        for m in pattern.finditer(text):
            add(m.start(), m.end(), reason)
    for m in URL_CREDS.finditer(text):
        if not _harmless(m.group("val")):
            add(m.start("val"), m.end("val"), "URL with a password")
    for m in BEARER.finditer(text):
        if not _wordy(m.group("val")):
            add(m.start("val"), m.end("val"), "bearer token")
    for start, end, reason in _keyword_hits(text):
        add(start, end, reason)
    for start, end, reason in _entropy_hits(text, root, cache):
        add(start, end, reason)
    for key, value in envs:
        pattern = re.compile(r"(?<![A-Za-z0-9])" + re.escape(value) + r"(?![A-Za-z0-9])")
        for m in pattern.finditer(text):
            add(m.start(), m.end(), ".env key " + key)
    hits.sort()
    return hits


def _keyword_hits(text: str) -> Iterable[Tuple[int, int, str]]:
    for m in KEYWORD.finditer(text):
        start = m.start("kw")
        if start and text[start - 1].isalnum():
            # inside a word: only a camelCase tail counts ("dbPassword", not "Spin")
            if not (text[start - 1].islower() or text[start - 1].isdigit()) or not text[start].isupper():
                continue
        kw = m.group("kw").lower()
        name = "API key" if kw.startswith("api") else KEYWORD_NAMES[kw]
        raw = m.group("val")
        if raw[0] not in _QUOTES and (CODE.fullmatch(raw.lstrip("(")) or _harmless(raw.rstrip(_PUNCT))):
            continue
        value, quote = _unwrap(raw)
        if value is None or _harmless(value):
            continue
        if not quote and IDENTIFIER.fullmatch(value) and SECRET_WORDS & set(_name_parts(value)):
            continue  # a variable holding a secret: pwd = pwd, password = credentials
        if not m.group("sep"):
            if name not in CHOSEN and quote in ("", "`") and _is_identifier(value):
                continue  # code: "the token refreshToken", "the secret `stripeKey`"
            if not (quote or _odd(value)):
                continue
        offset = m.start("val") + raw.find(value)
        yield offset, offset + len(value), name + " value"


def _unwrap(raw: str) -> Tuple[Optional[str], str]:
    """The value without sentence punctuation or quotes, and the quote it had ("" if
    none). None if nothing is left."""
    value = raw.lstrip("([{").rstrip(_PUNCT + _QUOTES)
    quote = value[0] if value and value[0] in _QUOTES else ""
    value = value.strip(_QUOTES).rstrip(_PUNCT)
    if not any(c.isalnum() for c in value):
        return None, quote  # empty, "***", "&&", "|"
    return value, quote


def _name_parts(name: str) -> List[str]:
    return [p.lower() for p in NAME_PARTS.split(name) if p]


def _harmless(value: str) -> bool:
    """Placeholders, env-var references, paths and plain words."""
    return (value.lower() in COMMON_WORDS or bool(PLACEHOLDER.fullmatch(value))
            or bool(ENV_NAME.fullmatch(value)))


def _odd(value: str) -> bool:
    """A digit, a symbol or mixed case: what a password looks like and a word doesn't."""
    if any(not c.isalpha() for c in value):
        return True
    return any(c.isupper() for c in value[1:]) and any(c.islower() for c in value)


def _is_identifier(value: str) -> bool:
    """A code name such as refreshToken or access_token: letters only, made of words."""
    return bool(IDENTIFIER.fullmatch(value)) and _wordy(value, 4.0)


def _wordy(token: str, minimum: float = MIN_WORDY) -> bool:
    runs = RUN.findall(token)
    return bool(runs) and sum(map(len, runs)) / len(runs) >= minimum


def _bits(token: str) -> float:
    n = len(token)
    return -sum(c / n * math.log2(c / n) for c in Counter(token).values())


def _entropy_hits(text: str, root: Union[str, Path, None],
                  cache: Dict[str, bool]) -> Iterable[Tuple[int, int, str]]:
    masked = UUID.sub(lambda m: " " * len(m.group()), text)
    for m in TOKEN.finditer(masked):
        token = m.group().rstrip("=")
        parts = [(m.start() + p.start(), p.group()) for p in TOKEN_PART.finditer(token)]
        if not any(WORD_PART.fullmatch(p) for _, p in parts):
            parts = [(m.start(), token)]
        # else a path or name made of words, such as src/components/UserCard, out_inC14N3
        # or blob/<commit>/README: each part is judged on its own
        for start, part in parts:
            reason = _judge(part, root, cache)
            if reason:
                yield start, start + len(part), reason


def _judge(token: str, root: Union[str, Path, None], cache: Dict[str, bool]) -> Optional[str]:
    if HEX.fullmatch(token):
        if token.isdigit() or len(token) < MIN_HEX or _git_object(root, token, cache):
            return None
        return "long hex string"
    if len(token) < MIN_TOKEN or _bits(token) < MIN_BITS or _wordy(token):
        return None
    return "high-entropy string"


def _git_object(root: Union[str, Path, None], oid: str, cache: Dict[str, bool]) -> bool:
    if root is None:
        return False
    if oid not in cache:
        cache[oid] = env.run_git(root, "cat-file", "-e", oid.lower()) is not None
    return cache[oid]


# ---------------------------------------------------------------- .env values

def _env_values(root: Union[str, Path, None]) -> List[Tuple[str, str]]:
    """(key, value) pairs worth comparing, from every .env file under root."""
    if root is None:
        return []
    pairs = []  # type: List[Tuple[str, str]]
    for path in _env_files(Path(root)):
        data = env.read_nofollow(path, ENV_MAX_READ)
        if data is None:
            continue
        for line in data.decode("utf-8", "replace").splitlines():
            m = ENV_LINE.fullmatch(line)
            if not m:
                continue
            key, value = m.group("key"), _env_value(m.group("val"))
            if value and _compare(key, value) and (key, value) not in pairs:
                pairs.append((key, value))
    return pairs


def _env_files(root: Path) -> Iterable[str]:
    """.env and .env.* files at most ENV_MAX_DEPTH folders down, never through a symlink.
    Raises OSError if root itself can't be listed."""
    stack = [(str(root), 0)]
    first = True
    while stack:
        folder, depth = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            if first:
                raise
            continue
        first = False
        for e in entries:
            if e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                if (depth < ENV_MAX_DEPTH and e.name not in ENV_SKIP_DIRS
                        and not os.path.lexists(os.path.join(e.path, "pyvenv.cfg"))):
                    stack.append((e.path, depth + 1))
            elif (e.name == ".env" or e.name.startswith(".env.")) and not e.name.endswith(ENV_SKIP_SUFFIXES):
                yield e.path


def _env_value(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] in "\"'" and raw[0] in raw[1:]:
        return raw[1:raw.index(raw[0], 1)]
    return re.split(r"\s+#", raw, 1)[0].strip()


def _compare(key: str, value: str) -> bool:
    if PLACEHOLDER.fullmatch(value) and not value.startswith(("/", "~", ".")):
        return False
    parts = re.split(r"[_.-]+", key.upper())
    if any(SECRET_KEY_PART.fullmatch(p) for p in parts):
        return len(value) >= MIN_SECRET_VALUE
    return (len(value) >= MIN_OTHER_VALUE and not NUMBER.fullmatch(value)
            and value.lower() not in BOOLEAN and not PLAIN_URL.fullmatch(value))
