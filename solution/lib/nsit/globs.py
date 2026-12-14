"""Glob matching on project paths and parsed shell commands.

Path globs respect folder boundaries: ``*`` and ``?`` stay inside one folder name, ``**``
spans any number of folders, and a trailing ``/**`` (or ``/``) also covers the folder
itself. Command globs match the words of one parsed command joined by single spaces:
``*`` matches anything, and a trailing `` *`` also matches the bare command.

``command_parts`` is a small shell parser. It never runs anything and returns ``None``
for anything it can't parse, which callers treat as "no evidence": nothing is blocked or
paused on a command it could not read.
"""
from __future__ import annotations

import os
import posixpath
import re
import sys
import unicodedata
from collections import namedtuple
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, FrozenSet, List, Optional, Pattern, Set, Tuple, Union

Part = namedtuple("Part", "words joiner folder needs redirects env", defaults=((), ()))
Part.__doc__ = ("words: unquoted words, the executable's file name first; joiner: &&, ||, ;, | "
                "or None; folder: working folder after any cd (None when unknown); needs: "
                "indices of earlier parts that succeeded whenever this one runs; redirects: (operator, "
                "target) pairs in order, heredoc delimiters included; env: VAR=value words before the "
                "executable, kept out of words")

MAX_DEPTH = 3
MAX_COMMAND = 1024 * 1024
# Default for match_path: macOS and Windows disks treat letter case (and, on macOS,
# accents written in either Unicode form) as the same name.
FOLD_CASE = sys.platform in ("darwin", "win32")

# Prefixes that run the command after them, and shell words that start a command.
WRAPPERS = frozenset({"sudo", "env", "command", "exec", "time", "nohup", "timeout", "nice", "stdbuf", "xargs",
                      "ionice", "doas", "setsid", "caffeinate", "taskpolicy", "chronic", "unbuffer"})
# Positional words a wrapper takes before the command (timeout DURATION).
_WRAPPER_POSITIONAL = {"timeout": 1}
_WRAPPER_ARGS = {
    "sudo": frozenset({"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-T", "-D", "-R",
                   "--user", "--group", "--host", "--prompt", "--chdir", "--other-user"}),
    "env": frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}),
    "exec": frozenset({"-a"}),
    "time": frozenset({"-f", "-o"}),
    "command": frozenset(),
    "nohup": frozenset(),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "xargs": frozenset({"-I", "-i", "-n", "-P", "-d", "-a", "-L", "-l", "-s", "-E", "-e", "--max-args",
                        "--max-procs", "--delimiter", "--arg-file", "--max-lines", "--max-chars", "--eof",
                        "--replace"}),
    "ionice": frozenset({"-c", "-n", "-p", "-P", "-u", "--class", "--classdata"}),
    "doas": frozenset({"-u", "-C"}),
    "setsid": frozenset(),
    "caffeinate": frozenset({"-t", "-w"}),
    "taskpolicy": frozenset({"-c", "-d", "-g", "-t", "-l", "-p"}),
    "chronic": frozenset(),
    "unbuffer": frozenset(),
}
# Options with which a wrapper runs no command: short letters, long names.
_NO_RUN = {
    "command": ("vV", ()),
    "sudo": ("lveVK", ("--list", "--validate", "--edit", "--version", "--remove-timestamp")),
}
KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!"})
# Words that may come before a ( … ) or { …; } group.
_GROUP_LEAD = KEYWORDS | {"time"}
# Stands in a word for the text of a $(…), `…` or <(…) substitution, which is parsed
# as its own part: plain characters, so a re-parse (bash -c, eval) leaves it alone.
SUBSTITUTED = "\ufffc"
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})

_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")
_PLAIN = re.compile(r"[^ \t\n;&|()<>\\'\"$`]+")
_DQ_PLAIN = re.compile(r"[^\"\\$`]+")
_BREAK = " \t\n;&|()<>"
_REDIRECTS = ("&>>", "&>", "<<<", "<<-", "<<", "<>", "<&", ">>", ">|", ">&", "<", ">")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


# ---------------------------------------------------------------- paths

def rel_path(root: Union[str, Path], path: Union[str, Path]) -> Optional[str]:
    """``path`` (absolute, or relative to ``root``) as a POSIX path relative to the real
    project root, after resolving symlinks and ``..``; ``"."`` for the root itself and
    ``None`` outside it."""
    if not isinstance(path, (str, Path)) or not isinstance(root, (str, Path)):
        return None
    if (isinstance(path, str) and not path) or "\x00" in str(path) or "\x00" in str(root):
        return None  # Python 3.9's realpath lets a NUL through
    try:
        base = os.path.realpath(str(root))
        full = os.path.realpath(os.path.join(str(root), str(path)))
    except (OSError, ValueError):
        return None
    if full == base:
        return "."
    prefix = base.rstrip("/") + "/"
    if full.startswith(prefix):
        return full[len(prefix):]
    if not _folds_case(base):
        return None
    # Same disk, other spelling of the root: compare names as the disk does.
    base_names, names = base.rstrip("/").split("/"), full.split("/")
    if len(names) < len(base_names) or any(
            _fold(a) != _fold(b) for a, b in zip(base_names, names)):
        return None
    return "/".join(names[len(base_names):]) or "."


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


@lru_cache(maxsize=64)
def _folds_case(base: str) -> bool:
    """Whether the disk holding ``base`` treats letter case as the same name (macOS)."""
    flipped = base.swapcase()
    if flipped == base:
        return False
    try:
        return os.path.samefile(base, flipped)
    except (OSError, ValueError):
        return False


def _segments(pattern: str) -> List[str]:
    segs = [s for s in pattern.split("/") if s not in ("", ".")]
    if pattern.endswith("/") and segs:
        segs.append("**")
    out = []  # type: List[str]
    for s in segs:
        if not (s == "**" and out and out[-1] == "**"):
            out.append(s)
    return out


@lru_cache(maxsize=512)
def _path_glob(pattern: str, fold: bool) -> Optional[Tuple[Any, ...]]:
    """Per folder level: None for ``**``, else the chunks of that name's glob."""
    segs = _segments(_fold(pattern) if fold else pattern)
    if not segs:
        return None
    return tuple(None if seg == "**" else tuple(_chunk(c) for c in re.sub(r"\*+", "*", seg).split("*"))
                 for seg in segs)


def _match_names(globs: Tuple[Any, ...], names: List[str]) -> bool:
    """Match folder names level by level; ``**`` takes any number of levels, none included."""
    reach = {0}  # how many names the globs so far can have used up
    for g in globs:
        if g is None:
            reach = set(range(min(reach), len(names) + 1))
        else:
            reach = {j + 1 for j in reach if j < len(names) and _glob_match(g, names[j])}
        if not reach:
            return False
    return len(names) in reach


def match_path(pattern: str, rel: str, fold: Optional[bool] = None) -> bool:
    """Whether project-relative ``rel`` (from ``rel_path``) matches path glob ``pattern``.

    With ``fold`` (default ``FOLD_CASE``) letter case and Unicode form are ignored, as
    the disk ignores them."""
    if not isinstance(pattern, str) or not isinstance(rel, str):
        return False
    fold = FOLD_CASE if fold is None else fold
    while rel.startswith("./"):
        rel = rel[2:]
    if rel in ("", "."):
        return False
    globs = _path_glob(pattern, fold)
    if globs is None:
        return False
    return _match_names(globs, (_fold(rel) if fold else rel).split("/"))


def pattern_error(kind: str, pattern: str) -> Optional[str]:
    """Why ``pattern`` can't be a ``path`` or ``command`` glob, or None if it can.

    The message never repeats the pattern."""
    if kind not in ("path", "command"):
        raise ValueError("unknown pattern kind")
    if not isinstance(pattern, str) or not pattern.strip():
        return "the %s pattern is empty" % kind
    if _CONTROL.search(pattern):
        return "the %s pattern contains a line break or control character" % kind
    if kind == "path":
        if pattern.startswith(("/", "~")):
            return "a path pattern must be relative to the project folder"
        segs = _segments(pattern)
        if ".." in segs:
            return "a path pattern must stay inside the project folder"
        if all(set(s) <= {"*", "?", "."} for s in segs):
            return "a path pattern must name a fixed folder or file, not match every file"
        return None
    if any(op in pattern for op in (";", "|", "&", "`", "$(", "(", ")", "<", ">")):
        return "a command pattern must be one command, without ; | & ( ) < > or substitutions"
    if any(q in pattern for q in "'\"\\"):
        return "a command pattern is matched against unquoted words: leave out quotes and backslashes"
    if any(w.startswith("#") for w in pattern.split()):
        return "a command pattern can't hold a # comment: comments are never run"
    head = pattern.split()[0]
    first = _basename(head)
    if not first or first.endswith("/") or "*" in first or "?" in first:
        return "a command pattern must start with a fixed command name"
    if first in WRAPPERS or first in _GROUP_LEAD or first in ("{", "}") or _ASSIGN.match(head):
        return ("a command pattern must start with the command itself, "
                "not a prefix such as sudo, env or VAR=value")
    return None


# ---------------------------------------------------------------- commands

def _basename(word: str) -> str:
    if "/" in word and not word.endswith("/"):
        return word.rsplit("/", 1)[1]
    return word


def _chunk(chunk: str) -> Tuple[Pattern[str], int]:
    """A piece of a command glob between ``*``s, and its fixed length."""
    rx = re.compile("".join("." if c == "?" else re.escape(c) for c in chunk), re.DOTALL)
    return rx, len(chunk)


@lru_cache(maxsize=512)
def _command_glob(pattern: str) -> Optional[Tuple[Tuple[Tuple[Pattern[str], int], ...], ...]]:
    """The pattern's accepted forms, each a tuple of chunks; a trailing `` *`` adds the
    bare command as a second form."""
    words = pattern.split()
    if not words:
        return None
    words[0] = _basename(words[0])
    if not words[0] or "*" in words[0] or "?" in words[0]:
        return None
    forms = [" ".join(words)]
    if len(words) > 1 and words[-1] == "*":
        forms.append(" ".join(words[:-1]))
    return tuple(tuple(_chunk(c) for c in f.split("*")) for f in forms)


def _glob_match(chunks: Tuple[Tuple[Pattern[str], int], ...], text: str) -> bool:
    """Glob match without backtracking: chunks have fixed lengths, so the first sits at
    the start, the last at the end, and each one between is taken leftmost."""
    if len(chunks) == 1:
        return bool(chunks[0][0].fullmatch(text))
    (first, flen), (last, llen) = chunks[0], chunks[-1]
    end = len(text) - llen
    if end < flen or not first.match(text, 0, flen) or not last.match(text, end):
        return False
    pos = flen
    for rx, _ in chunks[1:-1]:
        m = rx.search(text, pos, end)
        if not m:
            return False
        pos = m.end()
    return True


def match_command(pattern: str, part: Part) -> bool:
    """Whether one parsed command matches command glob ``pattern``."""
    words = getattr(part, "words", None)
    if not isinstance(pattern, str) or not words:
        return False
    forms = _command_glob(pattern)
    text = " ".join(words)
    return bool(forms) and any(_glob_match(f, text) for f in forms)


class _Fail(Exception):
    """The command can't be parsed."""


class _Cmd:
    __slots__ = ("tokens", "subs", "bg")

    def __init__(self, tokens: List[List[Any]], subs: List[Tuple[Any, int]]) -> None:
        self.tokens = tokens  # [text, kind, quote position]; kind w(ord), r(edirect), t(arget)
        self.subs = subs      # (sequence, depth) of each substitution in its words
        self.bg = False       # ended by &: runs in the background, in a subshell


class _Group:
    __slots__ = ("subshell", "body", "depth", "subs", "bg", "neg", "redirects", "lead")

    def __init__(self, subshell: bool, body: List[Tuple[Optional[str], Any]], depth: int) -> None:
        self.subshell = subshell
        self.body = body
        self.depth = depth
        self.subs = []  # type: List[Tuple[Any, int]]
        self.bg = False
        self.neg = False  # preceded by !
        self.redirects = ()  # type: Tuple[Tuple[str, str], ...]  # after the ) or }
        self.lead = ()  # type: Tuple[str, ...]  # keywords before it: if, then, do, …


class _Parser:
    """Turns a command string into a sequence of (joiner, _Cmd or _Group)."""

    def __init__(self, s: str) -> None:
        self.s = s
        self.n = len(s)
        self.i = 0
        self.heredocs = []  # type: List[Tuple[str, bool]]

    def parse(self, depth: int) -> List[Tuple[Optional[str], Any]]:
        if depth > MAX_DEPTH:
            raise _Fail
        seq = self.seq(depth, None)
        if self.heredocs:
            raise _Fail
        return seq

    def seq(self, depth: int, end: Optional[str]) -> List[Tuple[Optional[str], Any]]:
        items = []  # type: List[Tuple[Optional[str], Any]]
        joiner = None  # type: Optional[str]
        pending = False  # an &&, || or | still waits for its command
        while True:
            item, sep = self.command(depth, end)
            if item is not None:
                items.append((joiner, item))
                joiner, pending = None, False
                if sep == "&":  # the whole &&, || or | chain before it goes to the background
                    for k in range(len(items) - 1, -1, -1):
                        items[k][1].bg = True
                        if items[k][0] not in ("&&", "||", "|"):
                            break
            elif sep in ("&&", "||", "|") or (pending and sep in (";", "&")):
                raise _Fail
            if sep in ("eof", "end"):
                if pending or (sep == "eof") != (end is None):
                    raise _Fail
                return items
            if item is not None:
                if sep in ("&&", "||", "|"):
                    joiner, pending = sep, True
                else:
                    joiner = ";"

    def command(self, depth: int, end: Optional[str]) -> Tuple[Any, str]:
        s, n = self.s, self.n
        toks = []  # type: List[List[Any]]
        subs = []  # type: List[Tuple[Any, int]]
        group = None  # type: Optional[_Group]
        target = False  # the next word is a redirect target

        def done(sep: str) -> Tuple[Any, str]:
            if target:
                raise _Fail
            if group is not None:
                group.subs = subs
                group.redirects = _redirects(toks)
                return group, sep
            return (_Cmd(toks, subs) if toks else None), sep

        while True:
            while self.i < n and s[self.i] in " \t":
                self.i += 1
            if self.i >= n:
                return done("eof")
            c = s[self.i]
            nxt = s[self.i + 1] if self.i + 1 < n else ""
            if c == "\\" and nxt == "\n":
                self.i += 2
            elif c == "#":
                j = s.find("\n", self.i)
                self.i = n if j < 0 else j
            elif c == "\n":
                self.i += 1
                self.skip_heredocs()
                return done("\n")
            elif c == ";":
                if nxt == ";":
                    raise _Fail  # case clauses are not parsed
                self.i += 1
                return done(";")
            elif c == "&" and nxt != ">":
                self.i += 2 if nxt == "&" else 1
                return done("&&" if nxt == "&" else "&")
            elif c == "|":
                self.i += 2 if nxt in "|&" and nxt else 1
                return done("||" if nxt == "|" else "|")
            elif c == ")":
                if end != ")":
                    raise _Fail
                self.i += 1
                return done("end")
            elif c == "(":
                if not _group_may_start(toks) or group is not None or depth >= MAX_DEPTH:
                    raise _Fail
                neg, lead = _negated(toks), _lead(toks)
                del toks[:]
                self.i += 1
                group = _Group(True, self.seq(depth + 1, ")"), depth + 1)
                group.neg, group.lead = neg, lead
            elif (c == "{" and _group_may_start(toks) and group is None
                  and nxt in (" ", "\t", "\n")):
                if depth >= MAX_DEPTH:
                    raise _Fail
                neg, lead = _negated(toks), _lead(toks)
                del toks[:]
                self.i += 1
                group = _Group(False, self.seq(depth + 1, "}"), depth + 1)
                group.neg, group.lead = neg, lead
            elif (c == "}" and end == "}" and not toks and group is None
                  and (nxt == "" or nxt in _BREAK)):
                self.i += 1
                return done("end")
            elif c in "<>&" and nxt != "(":
                if target:
                    raise _Fail
                target = self.redirect("", toks, depth, subs)
            else:
                text, qpos = self.word(depth, subs)
                if (not target and text.isdigit() and qpos == len(text)
                        and self.i < n and s[self.i] in "<>"
                        and s[self.i + 1:self.i + 2] != "("):
                    target = self.redirect(text, toks, depth, subs)
                    continue
                if group is not None and not target:
                    raise _Fail  # only redirects may follow a group
                toks.append([text, "t" if target else "w", qpos])
                target = False

    def redirect(self, fd: str, toks: List[List[Any]], depth: int,
                 subs: List[Tuple[Any, int]]) -> bool:
        """Read a redirect operator; return whether a target word must follow."""
        s = self.s
        op = next(o for o in _REDIRECTS if s.startswith(o, self.i))
        self.i += len(op)
        toks.append([fd + op, "r", len(fd + op)])
        if op not in ("<<", "<<-"):
            return True
        while self.i < self.n and s[self.i] in " \t":
            self.i += 1
        if self.i >= self.n or s[self.i] in _BREAK:
            raise _Fail
        delim, qpos = self.word(depth, [])
        toks.append([delim, "t", qpos])
        self.heredocs.append((delim, op == "<<-"))
        return False

    def skip_heredocs(self) -> None:
        s = self.s
        for delim, strip in self.heredocs:
            while True:
                if self.i >= self.n:
                    raise _Fail
                j = s.find("\n", self.i)
                line = s[self.i:] if j < 0 else s[self.i:j]
                self.i = self.n if j < 0 else j + 1
                if (line.lstrip("\t") if strip else line) == delim:
                    break
        self.heredocs = []

    def word(self, depth: int, subs: List[Tuple[Any, int]]) -> Tuple[str, int]:
        """Read one word; return its unquoted text and where quoting first starts in it."""
        s, n = self.s, self.n
        out = []  # type: List[str]
        qpos = -1
        if s[self.i] in "<>" and s[self.i + 1:self.i + 2] == "(":
            self.substitution(depth, subs, 2)
            out.append(SUBSTITUTED)
        while self.i < n:
            c = s[self.i]
            if c in _BREAK:
                break
            if c in "\\'\"" or (c == "$" and s[self.i + 1:self.i + 2] in ("'", '"')):
                if qpos < 0:
                    qpos = len("".join(out))
            if c == "\\":
                if s.startswith("\\\n", self.i):
                    self.i += 2
                elif self.i + 1 < n:
                    out.append(s[self.i + 1])
                    self.i += 2
                else:
                    out.append(c)
                    self.i += 1
            elif c == "'":
                j = s.find("'", self.i + 1)
                if j < 0:
                    raise _Fail
                out.append(s[self.i + 1:j])
                self.i = j + 1
            elif c == '"':
                self.double_quoted(depth, subs, out)
            elif c == "$":
                self.dollar(depth, subs, out, False)
            elif c == "`":
                self.backtick(depth, subs, out)
            else:
                m = _PLAIN.match(s, self.i)
                out.append(m.group())  # type: ignore[union-attr]
                self.i = m.end()  # type: ignore[union-attr]
        text = "".join(out)
        return text, (len(text) if qpos < 0 else qpos)

    def double_quoted(self, depth: int, subs: List[Tuple[Any, int]], out: List[str]) -> None:
        s, n = self.s, self.n
        self.i += 1
        while self.i < n:
            c = s[self.i]
            if c == '"':
                self.i += 1
                return
            if c == "\\":
                nxt = s[self.i + 1:self.i + 2]
                if nxt == "\n":
                    self.i += 2
                elif nxt and nxt in '$`"\\':
                    out.append(nxt)
                    self.i += 2
                else:
                    out.append(c)
                    self.i += 1
            elif c == "$":
                self.dollar(depth, subs, out, True)
            elif c == "`":
                self.backtick(depth, subs, out)
            else:
                m = _DQ_PLAIN.match(s, self.i)
                out.append(m.group())  # type: ignore[union-attr]
                self.i = m.end()  # type: ignore[union-attr]
        raise _Fail

    def substitution(self, depth: int, subs: List[Tuple[Any, int]], skip: int) -> None:
        if depth >= MAX_DEPTH:
            raise _Fail
        self.i += skip
        subs.append((self.seq(depth + 1, ")"), depth + 1))

    def dollar(self, depth: int, subs: List[Tuple[Any, int]], out: List[str], quoted: bool) -> None:
        s, n = self.s, self.n
        start, found = self.i, len(subs)
        nxt = s[self.i + 1:self.i + 2]
        if s.startswith("$((", self.i):
            level = 2
            self.i += 3
            while level:
                if self.i >= n:
                    raise _Fail
                c = s[self.i]
                if c == "$":
                    self.dollar(depth, subs, [], True)
                elif c == "`":
                    self.backtick(depth, subs, [])
                else:
                    level += {"(": 1, ")": -1}.get(c, 0)
                    self.i += 1
        elif nxt == "(":
            self.substitution(depth, subs, 2)
        elif nxt == "{":
            self.i += 2
            while True:
                if self.i >= n:
                    raise _Fail
                c = s[self.i]
                if c == "}":
                    self.i += 1
                    break
                if c == "\\":
                    self.i += 2
                elif c == "'" and not quoted:
                    j = s.find("'", self.i + 1)
                    if j < 0:
                        raise _Fail
                    self.i = j + 1
                elif c == '"':
                    self.double_quoted(depth, subs, [])
                elif c == "$":
                    self.dollar(depth, subs, [], quoted)
                elif c == "`":
                    self.backtick(depth, subs, [])
                else:
                    self.i += 1
        elif nxt == "'" and not quoted:
            self.ansi_c(out)
            return
        elif nxt == '"' and not quoted:
            self.i += 1
            self.double_quoted(depth, subs, out)
            return
        else:
            self.i += 1
        out.append(SUBSTITUTED if len(subs) > found else s[start:self.i])

    def ansi_c(self, out: List[str]) -> None:
        s, n = self.s, self.n
        self.i += 2
        escapes = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b"}
        while self.i < n:
            c = s[self.i]
            if c == "'":
                self.i += 1
                return
            if c == "\\" and self.i + 1 < n:
                e = s[self.i + 1]
                out.append(escapes.get(e, e))
                self.i += 2
            else:
                out.append(c)
                self.i += 1
        raise _Fail

    def backtick(self, depth: int, subs: List[Tuple[Any, int]], out: List[str]) -> None:
        s, n = self.s, self.n
        j = self.i + 1
        inner = []
        while True:
            if j >= n:
                raise _Fail
            c = s[j]
            if c == "`":
                break
            if c == "\\" and j + 1 < n:
                inner.append(s[j + 1] if s[j + 1] in "$`\\" else s[j:j + 2])
                j += 2
            else:
                inner.append(c)
                j += 1
        if depth >= MAX_DEPTH:
            raise _Fail
        subs.append((_Parser("".join(inner)).parse(depth + 1), depth + 1))
        self.i = j + 1
        out.append(SUBSTITUTED)


def _is_assignment(text: str, qpos: int) -> bool:
    m = _ASSIGN.match(text)
    return bool(m) and m.end() <= qpos  # type: ignore[union-attr]


def _group_may_start(toks: List[List[Any]]) -> bool:
    """Whether a ( or { here starts a group: nothing but keywords such as ``if`` before it."""
    return all(t[1] == "w" and t[2] == len(t[0]) and t[0] in _GROUP_LEAD for t in toks)


def _after_wrapper(name: str, toks: List[List[Any]], i: int,
                   split: bool) -> Optional[Tuple[List[List[Any]], int]]:
    """Tokens and index where the command after wrapper ``name`` starts; None if the
    wrapper doesn't run one (``command -v``). With ``split``, ``env -S STRING`` runs the
    words of STRING."""
    with_arg, no_run = _WRAPPER_ARGS[name], _NO_RUN.get(name, ("", ()))
    while i < len(toks) and toks[i][1] == "w" and toks[i][0].startswith("-"):
        opt = toks[i][0]
        i += 1
        if opt == "--":
            break
        if opt.startswith("--"):
            flag, eq, attached = opt.partition("=")
            if flag in no_run[1]:
                return None
            if flag not in with_arg:
                continue
            value = attached if eq else None  # type: Optional[str]
        else:
            k = next((k for k in range(1, len(opt)) if "-" + opt[k] in with_arg), 0)
            if any(c in no_run[0] for c in opt[1:k or len(opt)]):
                return None
            if not k:
                continue
            flag, value = "-" + opt[k], opt[k + 1:] or None
        if value is None:
            value = toks[i][0] if i < len(toks) else None
            i += 1
        if split and name == "env" and flag in ("-S", "--split-string") and value:
            toks, i, split = _split_string(value) + toks[i:], 0, False
    for _ in range(_WRAPPER_POSITIONAL.get(name, 0)):
        if i < len(toks) and toks[i][1] == "w":
            i += 1
    return toks, i


def _split_string(value: str) -> List[List[Any]]:
    """The tokens of ``env -S STRING``: one simple command, quotes removed."""
    seq = _Parser(value).parse(MAX_DEPTH)  # no substitutions
    if len(seq) != 1 or not isinstance(seq[0][1], _Cmd):
        raise _Fail
    return [[t[0], "w", t[2]] for t in seq[0][1].tokens]  # env passes > on as a word


def _redirects(tokens: List[List[Any]]) -> Tuple[Tuple[str, str], ...]:
    """(operator, target) pairs; the parser always puts a target after an operator."""
    return tuple((t[0], tokens[k + 1][0]) for k, t in enumerate(tokens) if t[1] == "r")


def _words(tokens: List[List[Any]]) -> Tuple[List[str], Tuple[Tuple[str, str], ...], Tuple[str, ...]]:
    """Words of one command, without assignments, wrappers or redirects; its redirects; and
    the assignments before it."""
    toks = [t for t in tokens if t[1] == "w"]
    i, split = 0, True
    env = []  # type: List[str]
    while i < len(toks):
        text, kind, qpos = toks[i]
        if _is_assignment(text, qpos):
            env.append(text)
            i += 1
            continue
        if qpos == len(text) and text in KEYWORDS:
            i += 1
            continue
        name = _basename(text)
        if name in WRAPPERS:
            after = _after_wrapper(name, toks, i + 1, split)
            if after is not None:
                split = split and after[0] is toks
                toks, i = after
                continue
        break
    words = [t[0] for t in toks[i:]]
    if words:
        words[0] = _basename(words[0])
    return words, _redirects(tokens), tuple(env)


def _inline_script(words: List[str]) -> Optional[str]:
    """The command string that ``eval`` or ``bash -c`` runs, if any."""
    if not words:
        return None
    if words[0] == "eval":
        return " ".join(words[1:]) if len(words) > 1 else None
    if words[0] not in SHELLS:
        return None
    k = 1
    while k < len(words):
        w = words[k]
        if w in ("-o", "+o", "-O", "+O"):
            k += 2
            continue
        if w == "--" or not w.startswith(("-", "+")):
            return None
        if not w.startswith("--") and "c" in w[1:]:
            return words[k + 1] if k + 1 < len(words) else None
        k += 1
    return None


def _cd(folder: Optional[str], args: List[str]) -> Optional[str]:
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        i += 1
        if args[i - 1] == "--":
            break
    if i >= len(args):
        return None  # home folder: unknown
    t = args[i]
    if not t or t == "-" or t.startswith("~") or any(c in t for c in "$`*?[" + SUBSTITUTED):
        return None
    if t.startswith("/"):
        return posixpath.normpath(t)
    if folder is None:
        return None
    return posixpath.normpath(posixpath.join(folder, t))


def _lead(tokens: List[List[Any]]) -> Tuple[str, ...]:
    """The unquoted keywords (if, then, do, …) a command starts with."""
    out = []
    for text, kind, qpos in tokens:
        if kind != "w":
            continue
        if qpos != len(text) or text not in KEYWORDS:
            break
        out.append(text)
    return tuple(out)


_CLOSERS = frozenset({"fi", "done"})


def _negated(tokens: List[List[Any]]) -> bool:
    """Whether the command starts with ``!``, so its success means it failed."""
    for text, kind, qpos in tokens:
        if not (kind == "w" and qpos == len(text) and text in KEYWORDS):
            return False
        if text == "!":
            return True
    return False


def _flatten(seq: List[Tuple[Optional[str], Any]], depth: int, folder: Optional[str],
             base: FrozenSet[int], out: List[Part],
             later: List[Tuple[Any, int, Optional[str], FrozenSet[int]]]
             ) -> Tuple[Optional[str], FrozenSet[int]]:
    """Append the parts of ``seq`` to ``out`` and queue nested commands.

    Returns the folder after ``seq`` and the parts known to have succeeded if its last
    command did. ``base`` holds the parts that succeeded whenever ``seq`` runs.

    A cd counts for what follows it, except inside a pipeline, a ( … ) subshell or a
    background (&) chain, where it lasts until that ends. A part after || runs where an
    earlier command of the chain failed: that folder if they all agree, else None.

    The body of ``if a; then …`` (or ``elif``) and ``while a; do …`` runs only when the
    condition ``a`` succeeded, so its parts need what ``a``'s success proves. ``else``,
    ``fi`` and ``done`` go back to what the statement itself needed."""
    chain = ("&&", "||", "|")
    saved = folder
    start = ok = before = pipe_needs = base
    frames = []  # type: List[List[Any]]  # [keyword, needs of the statement, base before it]
    pipe_join, pipe_here, pipe_neg = None, folder, False  # type: Optional[str], Optional[str], bool
    fails = set()  # type: Set[Optional[str]]  # where each earlier pipeline of the chain could fail
    for k, (joiner, item) in enumerate(seq):
        nxt = seq[k + 1][0] if k + 1 < len(seq) else None
        piped = joiner == "|" or nxt == "|"
        if isinstance(item, _Group):
            lead, closer = item.lead, False
        else:
            lead = _lead(item.tokens)
            closer = (not lead and bool(item.tokens) and item.tokens[0][1] == "w"
                      and item.tokens[0][0] in _CLOSERS and item.tokens[0][2] == len(item.tokens[0][0]))
        opens = []  # type: List[str]
        for word in lead:
            if word in ("then", "do") and frames and frames[-1][0] in ("if", "while"):
                base = ok
            elif word in ("else", "elif") and frames and frames[-1][0] == "if":
                base = frames[-1][1]
            elif word in ("if", "while", "until"):
                opens.append(word)
        if closer and frames:
            base = frames[-1][1]
        if joiner not in chain:
            start, fails = base, set()
            if item.bg:
                saved = folder
        if joiner == "|":
            needs, here = pipe_needs, pipe_here
        else:
            pipe_join, before = joiner, ok
            needs = pipe_needs = ok if joiner == "&&" else start if joiner == "||" else base
            if joiner == "||":
                here = pipe_here = next(iter(fails)) if len(fails) == 1 else None
            else:
                here = pipe_here = folder
            pipe_neg = item.neg if isinstance(item, _Group) else _negated(item.tokens)
        for word in opens:
            frames.append([word, needs, base])
        if isinstance(item, _Group):
            first = len(out)
            after, own = _flatten(item.body, item.depth, here, needs, out, later)
            if len(out) > first:
                out[first] = out[first]._replace(joiner=joiner)
            for i in range(first, len(out)):  # the group's output goes where it is redirected
                out[i] = out[i]._replace(redirects=out[i].redirects + item.redirects)
            later.extend((sub, d, here, needs) for sub, d in item.subs)
            moved = not (item.subshell or piped) and after != here
            if moved:
                folder = None if joiner == "||" else after
            fail_here = None if moved else here
        else:
            words, redirects, env = _words(item.tokens)
            own = needs | {len(out)}
            out.append(Part(words, joiner, here, tuple(sorted(needs)), redirects, env))
            later.extend((sub, d, here, needs) for sub, d in item.subs)
            script = _inline_script(words)
            if script is not None:
                later.append((_Parser(script).parse(depth + 1), depth + 1, here, needs))
            if words and words[0] in ("cd", "pushd") and not piped:
                folder = None if joiner == "||" else _cd(here, words[1:])
            fail_here = here
        if pipe_neg:
            own = needs
        ok = before & own if pipe_join == "||" else own
        if nxt != "|":
            fails.add(pipe_here if piped else fail_here)
        if item.bg and nxt not in chain:
            folder, ok = saved, start  # a background chain returns at once, with status 0
        if closer and frames:
            base = frames.pop()[2]
    return folder, ok


def command_parts(cmd: str, cwd: Optional[str]) -> Optional[List[Part]]:
    """Split a shell command into the commands it runs, or None if it can't be parsed.

    Parts of the top-level chain come first, in order; commands nested in
    substitutions, ``bash -c`` or ``eval`` follow, with joiner None for the first of each.
    ``folder`` starts as ``cwd`` and follows ``cd`` (None once unknown)."""
    found = succeeded(cmd, cwd)
    return found[0] if found is not None else None


# Commands that can end the shell, or make it exit 0, before later parts run.
_ENDERS = frozenset({"exit", "return", "logout", "trap", "kill"})
# exec where a command starts (after VAR=value words), not as an argument (pnpm exec lint)
_EXEC = re.compile(r"(?:^|[;&|(){}\n`])\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*exec(?=\s|$|[;&|)])")


def succeeded(cmd: str, cwd: Optional[str]) -> Optional[Tuple[List[Part], FrozenSet[int]]]:
    """``command_parts``, and the indices of the parts that certainly succeeded when the
    whole command exits 0 (T07: required commands done in a chain). Nothing is proven
    when a part could end the shell early with status 0 (exit, return, logout, trap,
    kill, or exec at the start of a command): the parts after it may never have run."""
    if not isinstance(cmd, str) or len(cmd) > MAX_COMMAND:
        return None
    try:
        seq = _Parser(cmd).parse(0)
        out = []  # type: List[Part]
        later = []  # type: List[Tuple[Any, int, Optional[str], FrozenSet[int]]]
        _, ok = _flatten(seq, 0, cwd or None, frozenset(), out, later)
        k = 0
        while k < len(later):
            sub, depth, folder, base = later[k]
            k += 1
            _flatten(sub, depth, folder, base, out, later)
        if _EXEC.search(cmd) or any(p.words and p.words[0] in _ENDERS for p in out):
            ok = frozenset()
        return out, ok
    except (_Fail, RecursionError):
        return None
