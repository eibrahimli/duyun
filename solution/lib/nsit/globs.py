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
from collections import namedtuple
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, List, Optional, Pattern, Tuple, Union

Part = namedtuple("Part", "words joiner folder")
Part.__doc__ = ("words: unquoted words, the executable's file name first; joiner: &&, ||, ;, | "
                "or None; folder: working folder after any cd (None when unknown)")

MAX_DEPTH = 3
MAX_COMMAND = 1024 * 1024

# Prefixes that run the command after them, and shell words that start a command.
WRAPPERS = frozenset({"sudo", "env", "command", "exec", "time", "nohup"})
_WRAPPER_ARGS = {
    "sudo": frozenset({"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-T", "-D", "-R"}),
    "env": frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}),
    "exec": frozenset({"-a"}),
    "time": frozenset({"-f", "-o"}),
    "command": frozenset(),
    "nohup": frozenset(),
}
KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!"})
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
    if not full.startswith(prefix):
        return None
    return full[len(prefix):]


def _segments(pattern: str) -> List[str]:
    segs = [s for s in pattern.split("/") if s not in ("", ".")]
    if pattern.endswith("/") and segs:
        segs.append("**")
    out = []  # type: List[str]
    for s in segs:
        if not (s == "**" and out and out[-1] == "**"):
            out.append(s)
    return out


def _segment_rx(seg: str) -> str:
    out = []
    for c in seg:
        if c == "*":
            if not out or out[-1] != "[^/]*":
                out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
    return "".join(out)


@lru_cache(maxsize=512)
def _path_rx(pattern: str) -> Optional[Pattern[str]]:
    segs = _segments(pattern)
    if not segs:
        return None
    rx = ""
    last = len(segs) - 1
    for i, seg in enumerate(segs):
        if seg == "**":
            if i < last:
                rx += "(?:[^/]*/)*"
            elif i == 0:
                rx += ".*"
            else:
                rx = rx[:-1] + "(?:/.*)?"  # drop the "/" before it: the folder itself counts
        else:
            rx += _segment_rx(seg) + ("" if i == last else "/")
    return re.compile(rx, re.DOTALL)


def match_path(pattern: str, rel: str) -> bool:
    """Whether project-relative ``rel`` (from ``rel_path``) matches path glob ``pattern``."""
    if not isinstance(pattern, str) or not isinstance(rel, str):
        return False
    while rel.startswith("./"):
        rel = rel[2:]
    if rel in ("", "."):
        return False
    rx = _path_rx(pattern)
    return bool(rx and rx.fullmatch(rel))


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
        if all(set(s) <= {"*", "?"} for s in segs):
            return "a path pattern must name a fixed folder or file, not match every file"
        return None
    if any(op in pattern for op in (";", "|", "&", "`", "$(")):
        return "a command pattern must be one command, without ; | & or substitutions"
    first = _basename(pattern.split()[0])
    if not first or "*" in first or "?" in first:
        return "a command pattern must start with a fixed command name"
    if first in WRAPPERS or first in KEYWORDS:
        return "a command pattern must start with the command itself, not a prefix such as sudo or env"
    return None


# ---------------------------------------------------------------- commands

def _basename(word: str) -> str:
    if "/" in word and not word.endswith("/"):
        return word.rsplit("/", 1)[1]
    return word


def _command_word_rx(word: str) -> str:
    return "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in word)


@lru_cache(maxsize=512)
def _command_rx(pattern: str) -> Optional[Pattern[str]]:
    words = pattern.split()
    if not words:
        return None
    words[0] = _basename(words[0])
    if not words[0] or "*" in words[0] or "?" in words[0]:
        return None
    tail = len(words) > 1 and words[-1] == "*"
    if tail:
        words = words[:-1]
    rx = " ".join(_command_word_rx(w) for w in words)
    if tail:
        rx += "(?: .*)?"
    return re.compile(rx, re.DOTALL)


def match_command(pattern: str, part: Part) -> bool:
    """Whether one parsed command matches command glob ``pattern``."""
    words = getattr(part, "words", None)
    if not isinstance(pattern, str) or not words:
        return False
    rx = _command_rx(pattern)
    return bool(rx and rx.fullmatch(" ".join(words)))


class _Fail(Exception):
    """The command can't be parsed."""


class _Cmd:
    __slots__ = ("tokens", "subs")

    def __init__(self, tokens: List[List[Any]], subs: List[Tuple[Any, int]]) -> None:
        self.tokens = tokens  # [text, kind, quote position]; kind w(ord), r(edirect), t(arget)
        self.subs = subs      # (sequence, depth) of each substitution in its words


class _Group:
    __slots__ = ("subshell", "body", "depth", "subs")

    def __init__(self, subshell: bool, body: List[Tuple[Optional[str], Any]], depth: int) -> None:
        self.subshell = subshell
        self.body = body
        self.depth = depth
        self.subs = []  # type: List[Tuple[Any, int]]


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
                if toks or group is not None or depth >= MAX_DEPTH:
                    raise _Fail
                self.i += 1
                group = _Group(True, self.seq(depth + 1, ")"), depth + 1)
            elif c == "{" and not toks and group is None and nxt in (" ", "\t", "\n"):
                if depth >= MAX_DEPTH:
                    raise _Fail
                self.i += 1
                group = _Group(False, self.seq(depth + 1, "}"), depth + 1)
            elif (c == "}" and end == "}" and not toks and group is None
                  and (nxt == "" or nxt in _BREAK)):
                self.i += 1
                return done("end")
            elif c in "<>&" and nxt != "(":
                if target:
                    raise _Fail
                target = self.redirect("", toks, depth, subs)
            else:
                if group is not None and not target:
                    raise _Fail
                text, qpos = self.word(depth, subs)
                if (not target and text.isdigit() and qpos == len(text)
                        and self.i < n and s[self.i] in "<>"
                        and s[self.i + 1:self.i + 2] != "("):
                    target = self.redirect(text, toks, depth, subs)
                    continue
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
            start = self.i
            self.substitution(depth, subs, 2)
            out.append(s[start:self.i])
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
        start = self.i
        nxt = s[self.i + 1:self.i + 2]
        if s.startswith("$((", self.i):
            level, j = 2, self.i + 3
            while level and j < n:
                level += {"(": 1, ")": -1}.get(s[j], 0)
                j += 1
            if level:
                raise _Fail
            self.i = j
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
        out.append(s[start:self.i])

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
        start, j = self.i, self.i + 1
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
        out.append(s[start:self.i])


def _is_assignment(text: str, qpos: int) -> bool:
    m = _ASSIGN.match(text)
    return bool(m) and m.end() <= qpos  # type: ignore[union-attr]


def _drop_redirects(toks: List[List[Any]]) -> List[List[Any]]:
    while toks and toks[0][1] == "r":
        toks = toks[2:] if len(toks) > 1 and toks[1][1] == "t" else toks[1:]
    return toks


def _after_wrapper(name: str, toks: List[List[Any]]) -> Optional[List[List[Any]]]:
    """The tokens after wrapper ``name`` and its options; None if it doesn't run them."""
    with_arg = _WRAPPER_ARGS[name]
    i = 0
    while i < len(toks) and toks[i][1] == "w" and toks[i][0].startswith("-"):
        opt = toks[i][0]
        if opt == "--":
            i += 1
            break
        if name == "command" and ("v" in opt or "V" in opt):
            return None
        i += 2 if opt in with_arg else 1
    return toks[i:]


def _words(tokens: List[List[Any]]) -> List[str]:
    """Words of one command, without assignments, wrappers or leading redirects."""
    toks = _drop_redirects(tokens)
    while toks:
        text, kind, qpos = toks[0]
        if kind == "w" and _is_assignment(text, qpos):
            toks = _drop_redirects(toks[1:])
            continue
        if kind == "w" and qpos == len(text) and text in KEYWORDS:
            toks = toks[1:]
            continue
        name = _basename(text)
        if name in WRAPPERS:
            rest = _after_wrapper(name, toks[1:])
            if rest is not None:
                toks = _drop_redirects(rest)
                continue
        break
    words = [t[0] for t in toks]
    if words:
        words[0] = _basename(words[0])
    return words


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
        if w in ("-o", "+o"):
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
    if not t or t == "-" or t.startswith("~") or any(c in t for c in "$`*?["):
        return None
    if t.startswith("/"):
        return posixpath.normpath(t)
    if folder is None:
        return None
    return posixpath.normpath(posixpath.join(folder, t))


def _flatten(seq: List[Tuple[Optional[str], Any]], depth: int, folder: Optional[str],
             out: List[Part], later: List[Tuple[Any, int, Optional[str]]]) -> Optional[str]:
    """Append the parts of ``seq`` to ``out``, queue nested commands, return the folder."""
    for k, (joiner, item) in enumerate(seq):
        nxt = seq[k + 1][0] if k + 1 < len(seq) else None
        if isinstance(item, _Group):
            start = len(out)
            after = _flatten(item.body, item.depth, folder, out, later)
            if len(out) > start:
                out[start] = out[start]._replace(joiner=joiner)
            later.extend((sub, d, folder) for sub, d in item.subs)
            if not item.subshell:
                folder = after
            continue
        words = _words(item.tokens)
        out.append(Part(words, joiner, folder))
        later.extend((sub, d, folder) for sub, d in item.subs)
        script = _inline_script(words)
        if script is not None:
            later.append((_Parser(script).parse(depth + 1), depth + 1, folder))
        if words and words[0] in ("cd", "pushd") and joiner != "|" and nxt != "|":
            folder = _cd(folder, words[1:])
    return folder


def command_parts(cmd: str, cwd: Optional[str]) -> Optional[List[Part]]:
    """Split a shell command into the commands it runs, or None if it can't be parsed.

    Parts of the top-level chain come first, in order; commands nested in
    substitutions, ``bash -c`` or ``eval`` follow, with joiner None for the first of each.
    ``folder`` starts as ``cwd`` and follows ``cd`` (None once unknown)."""
    if not isinstance(cmd, str) or len(cmd) > MAX_COMMAND:
        return None
    try:
        seq = _Parser(cmd).parse(0)
        out = []  # type: List[Part]
        later = []  # type: List[Tuple[Any, int, Optional[str]]]
        _flatten(seq, 0, cwd or None, out, later)
        k = 0
        while k < len(later):
            sub, depth, folder = later[k]
            k += 1
            _flatten(sub, depth, folder, out, later)
        return out
    except _Fail:
        return None
