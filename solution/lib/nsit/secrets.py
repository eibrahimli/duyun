"""Secret guard: decide whether text may be kept, and find where secrets are.

Four detectors, in this order (a later one skips text an earlier one already flagged):

1. known formats: provider keys, private key blocks, JWTs, URLs with a password, and
   passwords given as command-line options (mysql -pPW, curl -u user:PW);
2. a value after a word such as password, PIN or token (by context);
3. high-entropy tokens and long hex strings that aren't git objects;
4. values from the project's ``.env`` files, read fresh on each call and kept in memory only.

Hits name only the detector or the ``.env`` key, never the value. Much of the code below
exists to let ordinary code through: identifiers (``max_tokens``, ``passwordHash``,
``getUserAuthToken``), paths, env-var references and placeholders are not secrets.
"""
from __future__ import annotations

import bisect
import math
import os
import re
from collections import Counter, namedtuple
from pathlib import Path
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:
    from typing import Dict, Iterable, List, Optional, Pattern, Tuple, Union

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
# The scheme starts a word and is short, so long dotted text stays linear; the user may be
# empty (redis://:password@host).
URL_CREDS = re.compile(r"(?i)(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,30}://[^/\s:@]*:(?P<val>[^/\s@]+)@")
BEARER = re.compile(r"\b[Bb]earer +(?P<val>[A-Za-z0-9._~+/-]{20,})")

# ---------------------------------------------------------------- password options (T12)

# A password typed on a command line (a pasted connection command): the program, then in
# the same command (no newline, |, ; or &) the option that takes it. Case matters: -P is
# a port. An option with nothing attached (mysql -p, curl -u admin) asks for the password.
_SEG = r"[^\n|;&]{0,300}?"  # bounded: one long line of "curl curl curl ..." stays linear
_OPT_VAL = r"(?P<val>'[^'\n]+'|\"[^\"\n]+\"|[^\s'\"]+)"
PASSWORD_OPTIONS = (
    # mysql family: -pVALUE attached (-p alone prompts; mysql -p shop names a database)
    re.compile(r"\b(?:mysql|mariadb)[\w-]*" + _SEG + r"(?<=\s)-p" + _OPT_VAL),
    re.compile(r"\bsshpass\b" + _SEG + r"(?<=\s)-p\s*" + _OPT_VAL),
    re.compile(r"\bredis-cli\b" + _SEG + r"(?<=\s)-a\s+" + _OPT_VAL),
    re.compile(r"\b(?:mongosh|mongo|mongodump|mongorestore|mongoexport|mongoimport)\b" + _SEG
               + r"(?<=\s)-p\s+" + _OPT_VAL),
    re.compile(r"\bdocker\s+login\b" + _SEG + r"(?<=\s)-p\s+" + _OPT_VAL),
    # user:password for HTTP clients (docker -u 1000:1000 is a uid:gid)
    re.compile(r"\b(?:curl|wget|http|https|xh)\b" + _SEG
               + r"(?<=\s)(?:-u\s*|--user[= ]\s*)['\"]?[^\s:'\"]*:(?P<val>[^\s'\"]+)"),
    # any program: --password VALUE, --pass=VALUE, --passwd, --http-password, ...
    re.compile(r"(?<![\w-])--(?:[a-z]+-)?pass(?:word|wd)?(?![\w-])(?:=|[ \t]+)" + _OPT_VAL),
)

# ---------------------------------------------------------------- by context

# The keyword ends a word: "DB_PASSWORD", "dbPassword", "api-key" and, for password words,
# "PGPASSWORD" count, but not "password_hash", "passwordHash", "tokenizer", "max_tokens" or
# "ERRORTOKEN". A closing quote or
# backtick may follow (JSON keys, `markdown`). Then a separator (=, :, :=, =>), or blanks
# and an optional "is"/"was". The value is the next token, or a whole placeholder.
KEYWORD = re.compile(
    r"(?P<kw>pass(?:word|wd|code|phrase)|pwd|pin|secret|token|api[ _-]?key|credentials?)"
    r"(?![A-Za-z0-9_])[\"'`]?"
    r"(?:(?P<sep>[ \t]*(?::=|=>|=|:)[ \t]*)|[ \t]+(?:(?P<verb>is|was)[ \t]+)?)"
    r"(?P<val>\$\{\{[^}\n]{0,200}\}\}|\$\{[^}\n]{0,200}\}|\{\{[^}\n]{0,200}\}\}|\$\([^)\n]{0,200}\)"
    r"|<[^<>\n]{0,200}>(?=[\s.,;:!?)\]}\"'`]|$)|\{[\w.]*\}(?!\w)|\S+)",
    re.I)
KEYWORD_NAMES = {
    "password": "password", "passwd": "password", "pwd": "password", "passcode": "passcode",
    "passphrase": "passphrase", "pin": "PIN", "secret": "secret", "token": "token",
    "credential": "credentials", "credentials": "credentials",
}
# A lowercase variable named with one of these holds a secret rather than being one.
SECRET_WORDS = frozenset(KEYWORD_NAMES) | {"key", "apikey"}
# Keywords whose value a person chooses: an identifier or a capitalised word after them is
# still refused.
CHOSEN = frozenset({"password", "passcode", "passphrase"})
# A PIN is digits, or after a separator anything with a digit. A version (pin: ^18.2.0,
# pin: v20) or a package (pin react@18, pin: node/20) is a dependency rule.
VERSION = re.compile(r"[v^~<>=!]*\d+(?:\.[\dxX*]+)+\S*|v\d+|.*[@/].*")
COMMON_WORDS = frozenset("""
    see from in stored required none limit is was the a an to for of on at by with via and
    or not no must should will can may be set unset here there it this that your our their
    field value values env file files true false null nil undefined empty missing optional
    str string int integer number bool boolean bytes any object type name length count size
    changed reset rotated expired manager only used needed protected hidden masked redacted
    n/a and/or tbd todo use never always hashed encrypted salted min max await
""".split())
# Whole values that stand for a secret without being one.
PLACEHOLDER = re.compile(
    r"<[^<>]*>|\[[A-Za-z _-]*\]|\$\{\{[^}]*\}\}|\$\{[^}]*\}|\$\([^)]*\)|\$[A-Z_][A-Z0-9_]*"
    r"|\{\{[^}]*\}\}|%[A-Za-z_]\w*%|%[-#0-9.]*[a-z]|%\([\w.]+\)[a-z]|\{[\w.]*\}|![a-z]+"
    r"|x+|X+|(?:~|\.\.?)/\S*|/[\w.-]+/[\w./-]*"  # xxxx; paths: ~/.aws/credentials, /etc/x
    r"|process\.env\.\w+|os\.environ\[.*\]|os\.environ\.get\(.*\)|(?:os\.)?getenv\(.*\)"
    r"|ENV\[.*\]|env\(.*\)|(?:secrets|vars)\.[A-Z_][A-Z0-9_]*",
    re.S)
# Code, not a value, when unquoted: a call or subscript (token = next(g), password =
# auth[2], password = hashlib.sha256( at the end of a line), an attribute of self/this,
# or a lowercase dotted name with an underscore (config.api_token).
CALL = re.compile(r"(?P<name>[A-Za-z_][\w.?]*)[(\[]")
CODE_WINDOW = 300
LITERAL_ARGS = re.compile(r"[^A-Za-z_()\s][^A-Za-z_()]*\)")  # only digits and symbols
DOTTED = re.compile(r"(?:self|this|cls)(?:\??\.\w+)+|(?=[\w.]*_)[a-z_]\w*(?:\.[A-Za-z_]\w*)+")
NAME_PARTS = re.compile(r"[_.]+|(?<=[a-z0-9])(?=[A-Z])")
ENV_NAME = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_.]*")
_PUNCT = ".,;:!?)]}*"
_QUOTES = "\"'`"

# ---------------------------------------------------------------- entropy

TOKEN = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{20,}={0,2}(?![A-Za-z0-9+/_-])")
HEX = re.compile(r"[0-9a-fA-F]+")
UUID = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9A-Za-z])")
WORD_PART = re.compile(r"[A-Z]?[a-z]{3,}[0-9]*|[A-Z]{3,}[0-9]*")
TOKEN_PART = re.compile(r"[^/_+-]+")
LETTER_RUN = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+")
DIGIT_RUN = re.compile(r"[0-9]+")
MIN_TOKEN, MIN_HEX, MIN_BITS = 20, 32, 4.0
# Identifiers and paths are made of words: runs (split by case, digits and separators) of
# 3 or more characters on average, and letters at least a quarter vowels. Random tokens
# average about 2 and about a fifth. Measured on the Python standard library and on
# generated tokens (see the T02 PR).
MIN_WORDY, MIN_VOWELS = 3.0, 0.25

# ---------------------------------------------------------------- .env

ENV_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv"})
ENV_SKIP_SUFFIXES = (".example", ".sample", ".template")
ENV_MAX_DEPTH = 3
ENV_MAX_READ = env.MAX_READ
ENV_LINE = re.compile(r"\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?P<val>.*)")
SECRET_KEY_PART = re.compile(
    r"PASS|PASSWORDS?|PASSWD|PASSCODE|PASSPHRASE|PWD|PIN|SECRETS?|TOKENS?|KEYS?|APIKEY|AUTH"
    r"|AUTHTOKEN|CREDENTIALS?")
# Inside a run-together name (PGPASSWORD, SECRETKEY): these anywhere, PASS or PWD at the
# end (DBPASS, MYSQLPWD), except words that only end that way.
SECRET_KEY_WORD = re.compile(r"PASSWORD|PASSWD|PASSCODE|PASSPHRASE|SECRET|TOKEN|CREDENTIAL|APIKEY")
SECRET_KEY_END = re.compile(r".*(?:PASS|PWD)")
NOT_SECRET_KEYS = frozenset({"BYPASS", "COMPASS", "SURPASS", "TRESPASS", "OLDPWD"})
# A key ending in one of these names a setting about the secret, not the secret.
SETTING_SUFFIXES = frozenset("""
    URL URI HOST PORT PATH FILE DIR TTL EXPIRY EXPIRES TIMEOUT PROVIDER PREFIX HEADER NAME
    LENGTH SIZE TYPE ENABLED ID
""".split())
NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?")
BOOLEAN = frozenset({"true", "false", "yes", "no", "on", "off"})
PLAIN_URL = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^\s@]*")
MIN_SECRET_VALUE, MIN_OTHER_VALUE = 4, 12


# ---------------------------------------------------------------- public

def check(texts: Iterable[str], root: Union[str, Path, None]) -> Verdict:
    """clean only when every text was fully checked and nothing was found; secret with
    the detector or key names; failed on any error. Never raises."""
    try:
        if isinstance(texts, (str, bytes)):
            raise TypeError("texts must be a list of str")
        envs = _env_values(root)
        env_re = _env_pattern(envs)
        cache = {}  # type: Dict[str, bool]
        reasons = []  # type: List[str]
        for text in texts:
            for hit in _scan_text(text, root, env_re, cache):
                if hit.reason not in reasons:
                    reasons.append(hit.reason)
        if reasons:
            return Verdict(SECRET, reasons)
        return Verdict(CLEAN, [])
    except Exception:  # noqa: BLE001 - any failure must fail closed
        return Verdict(FAILED, [FAILED_REASON])


def find(text: str, root: Union[str, Path, None]) -> List[Hit]:
    """Where each secret in text is, sorted by position. Raises on internal error."""
    return _scan_text(text, root, _env_pattern(_env_values(root)), {})


# ---------------------------------------------------------------- scanning

def _scan_text(text: str, root: Union[str, Path, None],
               env_re: Optional[Tuple[Pattern[str], Dict[str, str]]],
               cache: Dict[str, bool]) -> List[Hit]:
    if not isinstance(text, str):
        raise TypeError("text must be str")
    hits = []  # type: List[Hit]
    starts = []  # type: List[int]

    def add(start: int, end: int, reason: str) -> None:
        """Keep hits sorted and apart: a later detector skips flagged text."""
        i = bisect.bisect_left(starts, start)
        if (i < len(hits) and hits[i].start < end) or (i and hits[i - 1].end > start):
            return
        starts.insert(i, start)
        hits.insert(i, Hit(start, end, reason))

    for reason, pattern in KNOWN:
        for m in pattern.finditer(text):
            add(m.start(), m.end(), reason)
    for m in URL_CREDS.finditer(text):
        if not _harmless(m.group("val")):
            add(m.start("val"), m.end("val"), "URL with a password")
    for m in BEARER.finditer(text):
        if not _wordy(m.group("val")):
            add(m.start("val"), m.end("val"), "bearer token")
    for start, end in _option_hits(text):
        add(start, end, "password option")
    for start, end, reason in _keyword_hits(text):
        add(start, end, reason)
    for start, end, reason in _entropy_hits(text, root, cache):
        add(start, end, reason)
    if env_re:
        pattern, keys = env_re
        for m in pattern.finditer(text):
            add(m.start(), m.end(), ".env key " + keys[m.group()])
    return hits


def _option_hits(text: str) -> Iterable[Tuple[int, int]]:
    """Passwords given as command-line options; variables, substitutions and placeholders
    (-p$MYSQL_PWD, --password=$(cat f), -u admin:<password>) are not values."""
    for pattern in PASSWORD_OPTIONS:
        for m in pattern.finditer(text):
            raw = m.group("val")
            value, _quote = _unwrap(raw)
            if value is None or value.startswith("$") or _harmless(value):
                continue
            offset = m.start("val") + raw.find(value)
            yield offset, offset + len(value)


def _keyword_hits(text: str) -> Iterable[Tuple[int, int, str]]:
    for m in KEYWORD.finditer(text):
        start, word = m.start("kw"), m.group("kw")
        kw = word.lower()
        if start and text[start - 1].isalnum():
            # inside a word: only a camelCase tail ("dbPassword") or capitals ("PGPASSWORD")
            prev = text[start - 1]
            camel = (prev.islower() or prev.isdigit()) and word[0].isupper()
            caps = prev.isupper() and word.isupper() and kw.startswith("pass")
            if caps:
                j = start
                while j and text[j - 1].isalnum():
                    j -= 1
                caps = text[j:start] != "NO"  # sudoers NOPASSWD
            if not camel and not caps:
                continue
        name = "API key" if kw.startswith("api") else KEYWORD_NAMES[kw]
        raw = m.group("val")
        if raw[0] not in _QUOTES and (_is_code(text, m.start("val"), raw)
                                      or _harmless(raw) or _harmless(raw.rstrip(_PUNCT))):
            continue
        value, quote = _unwrap(raw)
        if value is None or _harmless(value):
            continue
        if name == "PIN":
            if VERSION.fullmatch(value) or not (
                    value.isdigit() or (m.group("sep") and any(c.isdigit() for c in value))):
                continue
        elif not quote and _names_secret(value, kw):
            continue  # a variable holding the secret: pwd = pwd, token = current_token
        elif not m.group("sep"):
            if name not in CHOSEN and quote in ("", "`") and _is_identifier(value):
                continue  # code: "the token refreshToken", "the secret `stripeKey`"
            # "the password is Hunter", but not a heading: "Password Rotation"
            capital = name in CHOSEN and bool(m.group("verb")) and value[0].isupper()
            if not (quote or capital or _odd(value)):
                continue
        offset = m.start("val") + raw.find(value)
        yield offset, offset + len(value), name + " value"


def _is_code(text: str, start: int, raw: str) -> bool:
    """A call is code if its name is dotted, its bracket closes later on the line, or the
    line ends after it: "env(hunter2" is not code."""
    window = text[start:start + CODE_WINDOW].split("\n", 1)[0].lstrip("(")
    m = CALL.match(window)
    if m:
        after = window[m.end():]
        if window[m.end() - 1] == "(" and "." not in m.group("name") and LITERAL_ARGS.match(after):
            return False  # hunter(2), Pass(123): a password, not a call
        if "." in m.group("name") or not after.strip() or ")" in after or "]" in after:
            return True
    return bool(DOTTED.fullmatch(raw.rstrip(_PUNCT)))


def _unwrap(raw: str) -> Tuple[Optional[str], str]:
    """The value without sentence punctuation or quotes, and the quote it had ("" if
    none). None if nothing is left."""
    value = raw.lstrip("([{").rstrip(_PUNCT + _QUOTES)
    quote = value[0] if value and value[0] in _QUOTES else ""
    value = value.strip(_QUOTES).rstrip(_PUNCT)
    if not any(c.isalnum() for c in value):
        return None, quote  # empty, "***", "&&", "|"
    return value, quote


def _names_secret(value: str, kw: str) -> bool:
    """A lowercase variable name that holds a secret: pwd, cache_token, self.password."""
    if not IDENTIFIER.fullmatch(value) or not value.islower():
        return False
    parts = [p for p in NAME_PARTS.split(value) if p]
    return value == kw or (len(parts) > 1 and bool(SECRET_WORDS & set(parts))) or value in SECRET_WORDS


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
    """Made of words, as identifiers and paths are, rather than random characters."""
    letters = LETTER_RUN.findall(token)
    if not letters:
        return False
    joined = "".join(letters)
    runs = len(letters) + len(DIGIT_RUN.findall(token))
    words = "".join(r for r in letters if not r.isupper()) or joined  # acronyms aside
    vowels = sum(c in "aeiouyAEIOUY" for c in words)
    return len(joined) / runs >= minimum and vowels / len(words) >= MIN_VOWELS


def _sequence(token: str) -> bool:
    """An alphabet or digit run (abcdef..., 0123...), as in charset constants."""
    steps = sum(ord(b) - ord(a) == 1 for a, b in zip(token, token[1:]))
    return steps * 2 >= len(token)


def _bits(token: str) -> float:
    n = len(token)
    return -sum(c / n * math.log2(c / n) for c in Counter(token).values())


def _entropy_hits(text: str, root: Union[str, Path, None],
                  cache: Dict[str, bool]) -> Iterable[Tuple[int, int, str]]:
    masked = UUID.sub(lambda m: " " * len(m.group()), text)
    for m in TOKEN.finditer(masked):
        token = m.group().rstrip("=")
        parts = [(m.start() + p.start(), p.group()) for p in TOKEN_PART.finditer(token)]
        if sum(1 for _, p in parts if WORD_PART.fullmatch(p)) < 2:
            parts = [(m.start(), token)]
        # else a path or name made of words, such as src/components/UserCard,
        # test_large_32b or blob/<commit>/README: each part is judged on its own. A single
        # word (sk_live_..., glpat-...) is a prefix, and the token is judged whole.
        for start, part in parts:
            reason = _judge(part, root, cache)
            if reason:
                yield start, start + len(part), reason


def _judge(token: str, root: Union[str, Path, None], cache: Dict[str, bool]) -> Optional[str]:
    if HEX.fullmatch(token):
        if token.isdigit() or len(token) < MIN_HEX or _git_object(root, token, cache):
            return None
        return "long hex string"
    if len(token) < MIN_TOKEN or _bits(token) < MIN_BITS or _wordy(token) or _sequence(token):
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
    """(key, value) pairs worth comparing, from every .env file under root. Raises
    OSError if a .env file can't be read (unreadable, too large, gone)."""
    if root is None:
        return []
    pairs = []  # type: List[Tuple[str, str]]
    for path in _env_files(Path(root)):
        data = env.read_nofollow(path, ENV_MAX_READ)
        if data is None:
            raise OSError("a .env file could not be read")
        for line in data.decode("utf-8", "replace").splitlines():
            m = ENV_LINE.fullmatch(line)
            if not m:
                continue
            key, value = m.group("key"), _env_value(m.group("val"))
            if value and _compare(key, value):
                pairs.append((key, value))
    return pairs


def _env_pattern(pairs: List[Tuple[str, str]]) -> Optional[Tuple[Pattern[str], Dict[str, str]]]:
    """One regex for all values (longest first), and the key each value came from."""
    keys = {}  # type: Dict[str, str]
    for key, value in pairs:
        keys.setdefault(value, key)
    if not keys:
        return None
    alternation = "|".join(re.escape(v) for v in sorted(keys, key=len, reverse=True))
    return re.compile(r"(?<![A-Za-z0-9])(?:" + alternation + r")(?![A-Za-z0-9])"), keys


def _env_files(root: Path) -> Iterable[str]:
    """.env and .env.* files at most ENV_MAX_DEPTH folders down, never through a symlink.
    Raises OSError if root can't be listed. A subfolder that can't be listed is skipped:
    a database volume owned by another user would otherwise fail every check, and a .env
    in it is out of reach for Claude too."""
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
    if raw[:1] in ("\"", "'"):
        end = raw.find(raw[0], 1)
        if end > 0:
            return raw[1:end]
        first = raw[1:].strip()  # no closing quote: the first line of a multi-line value
        return "" if first.startswith("-----") else first  # a PEM header is no secret
    return re.split(r"\s+#", raw, 1)[0].strip()


def _secret_key_part(part: str) -> bool:
    if SECRET_KEY_PART.fullmatch(part):
        return True
    if part in NOT_SECRET_KEYS:
        return False
    return bool(SECRET_KEY_WORD.search(part) or SECRET_KEY_END.fullmatch(part))


def _compare(key: str, value: str) -> bool:
    if PLACEHOLDER.fullmatch(value) or PLAIN_URL.fullmatch(value):
        return False  # placeholders, paths and URLs without a password
    parts = [p for p in re.split(r"[_.-]+", key.upper()) if p]
    if parts and parts[-1] not in SETTING_SUFFIXES and any(_secret_key_part(p) for p in parts):
        return len(value) >= MIN_SECRET_VALUE
    return (len(value) >= MIN_OTHER_VALUE and not NUMBER.fullmatch(value)
            and value.lower() not in BOOLEAN)
