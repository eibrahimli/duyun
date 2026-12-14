"""The three memory files under .claude/project-memory/: permanent.md, temporary.md and
history.md (append-only).

Each rule is one block: a ``## R-xxxxxx: Title`` heading followed by ``- key: value``
lines. Everything else in a file is the user's and stays byte for byte as written:
only the block an operation changes is touched.

Writes follow ``.claude/rules/data-integrity.md``. Text checks (``secrets.check``) run
before the lock. Under the exclusive lock the files are re-read and compared by hash
(any change: start again), each new file is prepared in full as ``.state/nsit-tmp-*``,
the pending write is recorded in state.json, the targets are replaced in order (files
that gain text first) and the record is cleared. A killed process leaves a record that
the next outermost lock finishes, or drops with a notice when a person changed a target
in between. Readers hold the shared lock and read through a crashed write's prepared
files, so they see each rule once.
"""
from __future__ import annotations

import hashlib
import os
import random
import re
import stat
import time
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from . import env, secrets

if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple, Union

PERMANENT, TEMPORARY, HISTORY = FILES = ("permanent.md", "temporary.md", "history.md")
ACTIVE = (PERMANENT, TEMPORARY)
KIND_OF = {PERMANENT: "permanent", TEMPORARY: "temporary"}
HEADERS = {PERMANENT: "# Permanent rules", TEMPORARY: "# Temporary rules", HISTORY: "# History"}
ENFORCE = ("remind", "block", "advisory")
PENDING = "store_pending"
STOPPED = "recovery_stopped_ids"
RETRIES = 20
MEMORY_REL = "/".join(env.MEMORY_PARTS)

Scope = namedtuple("Scope", "is_global paths commands keywords", defaults=(False, (), (), ()))
Scope.__doc__ = "Where a rule applies: is_global, or tuples of path globs, command globs and keywords"
Rule = namedtuple("Rule", "id kind title why scope forbid requires enforce by date commit refs until source distinct",
                  defaults=(None, None, "", "", Scope(True), Scope(), (), "remind", None, None, None, (),
                            None, None, ()))
Rule.__doc__ = ("A rule. kind: permanent or temporary (the file; a rule with until goes to temporary). "
                "forbid is a Scope of paths and commands; requires, refs and distinct are tuples.")
Memory = namedtuple("Memory", "rules writable notices hashes", defaults=(None,))
Memory.__doc__ = ("Active rules in file order, whether writes are allowed, notices for the user, and the hash "
                  "of the bytes each active file's rules were parsed from (None: not read)")

_rng = random.SystemRandom()


class Refused(Exception):
    """``notice`` says why without quoting rule text. ``status``: secret or failed for the
    secret check, refused otherwise; nothing was written in those cases. interrupted: a
    person changed a file between two replacements, so part of the write is done and the
    rest is left to recovery (finished, or stopped with a notice, by the next run)."""

    def __init__(self, notice: str, status: str = "refused") -> None:
        super().__init__(notice)
        self.notice = notice
        self.status = status


def _checkpoint(stage: str) -> None:
    """Tests replace this to stop a write at a given step."""


# ---------------------------------------------------------------- parsing

_ID_HEAD = re.compile(r"##[ \t]+(R-[0-9A-Za-z]{1,64})(?:[ \t]*:[ \t]*(.*?))?[ \t]*\Z")
_HEAD = re.compile(r"##[ \t]+(.*?)[ \t]*\Z")
_FIELD = re.compile(r"[ \t]*[-*+][ \t]+([A-Za-z][A-Za-z_-]{0,30})[ \t]*:(.*)\Z")
_ITEM = re.compile(r"[ \t]*[-*+][ \t]")
_CONT = re.compile(r"[ \t]+\S")
_FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})")
_STOP = re.compile(r"[ \t]*(?:#{1,6}(?:[ \t]|\Z)|`{3,}|~{3,})")  # a heading or a fence ends a block
_CONFLICT = re.compile(r"(?:<{7}|>{7})(?:[ \t]|\Z)")
_ANY_ID = re.compile(r"R-[0-9A-Za-z]{1,64}\Z")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
_COMMIT = re.compile(r"commit[ \t]+([0-9a-fA-F]{4,64})\Z")
_SEGMENT = re.compile(r"(keywords?|commands?|paths?)\b[ \t]*(.*)\Z", re.I | re.S)
_PLAIN = re.compile(r"[^\s,;`]+(?: [^\s,;`]+)*\Z")
_KEY = re.compile(r"[a-z][a-z_]{0,30}\Z")
_ONE_LINE = re.compile(r"[\x00-\x1f\x7f  ]+")
KNOWN = frozenset("why scope forbid requires enforce by refs until source distinct ended".split())
_RULE_KEYS = frozenset("why scope forbid requires until".split())  # make a heading without an ID a rule
_NOT_SETTABLE = frozenset({"id", "title", "ended"})

# start/end: character offsets of the block (end after its last line's newline);
# lines: (start, end, content) for each line, heading first
_Block = namedtuple("_Block", "start end lines id derived title fields")


def _lines(text: str) -> List[Tuple[int, int, str]]:
    out = []
    pos = 0
    while pos < len(text):
        nl = text.find("\n", pos)
        end = len(text) if nl < 0 else nl + 1
        content = text[pos:end].rstrip("\n")
        if content.endswith("\r"):
            content = content[:-1]
        out.append((pos, end, content))
        pos = end
    return out


def _parse(text: str) -> Tuple[List[_Block], bool]:
    """Rule blocks (IDs not yet derived) and whether the text has conflict markers.

    A block is a level-2 heading and the field lines after it. Blank lines between the
    heading and the first field, or between fields, belong to it when a known field
    follows; a line that continues a field may be indented or not. A heading, a fence or
    a conflict marker ends the block."""
    lines = _lines(text)
    blocks = []
    conflict = any(_CONFLICT.match(c) for _s, _e, c in lines)
    fence = None  # type: Optional[str]
    i = 0
    while i < len(lines):
        content = lines[i][2]
        if fence is not None:
            if _closes(content, fence):
                fence = None
            i += 1
            continue
        m = _FENCE.match(content)
        if m and any(_closes(c, m.group(1)) for _s, _e, c in lines[i + 1:]):
            fence = m.group(1)
            i += 1
            continue
        head = _ID_HEAD.match(content)
        plain = None if head else _HEAD.match(content)
        if not head and not plain:
            i += 1
            continue
        last = i
        j = i + 1
        while j < len(lines):
            c = lines[j][2]
            if not c.strip():
                k = j + 1
                while k < len(lines) and not lines[k][2].strip():
                    k += 1
                f = _FIELD.match(lines[k][2]) if k < len(lines) else None
                if f and f.group(1).lower() in KNOWN:
                    j = k
                    continue
                break
            if _STOP.match(c) or _CONFLICT.match(c) or c == "=======":
                break
            if _ITEM.match(c) or _CONT.match(c) or (last == j - 1 and last > i):
                last = j
                j += 1
                continue
            break
        block_lines = lines[i:last + 1]
        fields = []  # type: List[List[str]]
        for _s, _e, line in block_lines[1:]:
            if not line.strip():
                continue
            f = _FIELD.match(line)
            if f:
                fields.append([f.group(1).lower(), f.group(2).strip()])
            elif not _ITEM.match(line) and fields:
                fields[-1][1] = (fields[-1][1] + " " + line.strip()).strip()
        if head:
            rid, title = head.group(1), (head.group(2) or "").strip()
        else:
            rid, title = None, plain.group(1)
        if rid is not None or any(k in _RULE_KEYS for k, _ in fields):
            blocks.append(_Block(lines[i][0], lines[last][1], block_lines, rid, rid is None, title,
                                 [tuple(f) for f in fields]))
            i = last + 1
        else:
            i += 1
    return blocks, conflict


def _closes(content: str, fence: str) -> bool:
    s = content.strip()
    return len(s) >= len(fence) and s.strip(fence[0]) == ""


def _code(s: str) -> str:
    longest = max((len(r) for r in re.findall(r"`+", s)), default=0)
    fence = "`" * (longest + 1)
    pad = " " if s[:1] in ("`", " ") or s[-1:] in ("`", " ") else ""
    return fence + pad + s + pad + fence


def _span_end(text: str, i: int) -> int:
    """i is at a backtick run: the index after the matching closing run, or after the
    opening run if there is none (the backticks are literal)."""
    n = len(text[i:]) - len(text[i:].lstrip("`"))
    close = re.compile(r"(?<!`)`{%d}(?!`)" % n).search(text, i + n)
    return close.end() if close else i + n


def _split(text: str, sep: str) -> List[str]:
    out = []
    start = i = 0
    while i < len(text):
        if text[i] == "`":
            i = _span_end(text, i)
            continue
        if text[i] == sep:
            out.append(text[start:i])
            start = i + 1
        i += 1
    out.append(text[start:])
    return out


def _unquote(item: str) -> str:
    item = item.strip()
    if item.startswith("`") and _span_end(item, 0) == len(item):
        n = len(item) - len(item.lstrip("`"))
        if len(item) > 2 * n:
            inner = item[n:-n]
            if len(inner) >= 2 and inner[0] == " " and inner[-1] == " " and inner.strip():
                inner = inner[1:-1]
            return inner
    return item


def _items(text: str) -> Tuple[str, ...]:
    return tuple(x for x in (_unquote(p) for p in _split(text, ",")) if x)


def _parse_scope(text: str, forbid: bool = False) -> Scope:
    found = {"keyword": (), "command": (), "path": ()}  # type: Dict[str, Tuple[str, ...]]
    is_global = False
    if text.strip().lower() in ("", "none"):
        return Scope()
    for seg in _split(text, ";"):
        seg = seg.strip()
        if seg.lower() == "global":
            is_global = not forbid
            continue
        m = _SEGMENT.match(seg)
        if m:
            kind = m.group(1).lower().rstrip("s")
            found[kind] = found[kind] + _items(m.group(2))
    return Scope(is_global, found["path"], found["command"], found["keyword"])


def _parse_by(text: Optional[str]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    if text is None:
        return None, None, None
    parts = [p.strip() for p in text.split("·")]
    commit = date = None
    if parts and _COMMIT.match(parts[-1]):
        commit = _COMMIT.match(parts.pop()).group(1)
    if parts and _DATE.match(parts[-1]):
        date = parts.pop()
    name = " · ".join(p for p in parts if p) or None
    return name, date, commit


def _to_rule(block: _Block, rid: str, name: str) -> Rule:
    f = {}  # type: Dict[str, str]
    for key, value in block.fields:
        f.setdefault(key, value)
    enforce = f.get("enforce", "").strip().lower()
    by, date, commit = _parse_by(f.get("by"))
    return Rule(
        id=rid, kind=KIND_OF.get(name), title=block.title, why=f.get("why", ""),
        scope=_parse_scope(f["scope"]) if "scope" in f else Scope(True),
        forbid=_parse_scope(f.get("forbid", ""), forbid=True),
        requires=_items(f.get("requires", "")), enforce=enforce if enforce in ENFORCE else "remind",
        by=by, date=date, commit=commit, refs=_items(f.get("refs", "")),
        until=f.get("until") or None, source=f.get("source") or None,
        distinct=_items(f.get("distinct", "")))


# ---------------------------------------------------------------- rendering

def _one_line(text: Any) -> str:
    return _ONE_LINE.sub(" ", str(text)).strip()


def _list(values: Iterable[str], plain_ok: bool = False) -> str:
    out = []
    for v in values:
        v = _one_line(v)
        if v:
            out.append(v if plain_ok and _PLAIN.match(v) else _code(v))
    return ", ".join(out)


def _render_scope(scope: Scope, forbid: bool = False) -> str:
    if scope.is_global and not forbid:
        return "global"
    segs = []
    for word, values, plain_ok in (("keywords", scope.keywords, True), ("commands", scope.commands, False),
                                   ("paths", scope.paths, False)):
        if forbid and word == "keywords":
            continue
        rendered = _list(values, plain_ok)
        if rendered:
            segs.append("%s %s" % (word, rendered))
    return "; ".join(segs) if segs else ("" if forbid else "none")


def _render_value(key: str, value: Any) -> str:
    if key in ("scope", "forbid"):
        if not isinstance(value, Scope):
            raise ValueError("refused: %s must be a Scope" % key)
        return _render_scope(value, forbid=key == "forbid")
    if key == "enforce":
        if value not in ENFORCE:
            raise ValueError("refused: enforce must be one of %s" % ", ".join(ENFORCE))
        return value
    if isinstance(value, (list, tuple)):
        return _list(value, plain_ok=key == "distinct")
    if not isinstance(value, str):
        raise ValueError("refused: %s must be text" % key)
    return _one_line(value)


def _render(rule: Rule, rid: str, nl: str) -> str:
    if not isinstance(rule.scope, Scope) or not isinstance(rule.forbid, Scope):
        raise ValueError("refused: scope and forbid must be Scope")
    lines = ["## %s: %s" % (rid, _one_line(rule.title))]
    if rule.why:
        lines.append("- why: " + _one_line(rule.why))
    lines.append("- scope: " + _render_scope(rule.scope))
    forbid = _render_scope(rule.forbid, forbid=True)
    if forbid:
        lines.append("- forbid: " + forbid)
    if rule.requires:
        lines.append("- requires: " + _list(rule.requires))
    lines.append("- enforce: " + _render_value("enforce", rule.enforce or "remind"))
    by = [_one_line(p) for p in (rule.by, rule.date) if p and _one_line(p)]
    if rule.commit:
        by.append("commit " + _one_line(rule.commit))
    if by:
        lines.append("- by: " + " · ".join(by))
    if rule.refs:
        lines.append("- refs: " + _list(rule.refs))
    for key in ("until", "source"):
        value = getattr(rule, key)
        if value and _one_line(value):
            lines.append("- %s: %s" % (key, _one_line(value)))
    if rule.distinct:
        lines.append("- distinct: " + _list(rule.distinct, plain_ok=True))
    return nl.join(lines) + nl


def _nl(text: Optional[str]) -> str:
    if not text:
        return "\n"
    crlf = text.count("\r\n")
    return "\r\n" if crlf and crlf * 2 >= text.count("\n") else "\n"


def _append(text: Optional[str], block: str, name: str) -> str:
    """text plus a blank line and block (written with block's own line endings)."""
    if text is None or not text.strip():
        nl = "\r\n" if block.endswith("\r\n") else "\n"
        head = text if text else HEADERS[name] + nl
        if not head.endswith("\n"):
            head += nl
        return head + nl + block
    nl = "\r\n" if block.endswith("\r\n") else "\n"
    if not text.endswith("\n"):
        text += nl
    body = text[:-2] if text.endswith("\r\n") else text[:-1]
    if body and not body.endswith("\n"):  # no blank line before the new block yet
        text += nl
    return text + block


def _remove(text: str, block: _Block) -> str:
    """text without block, and without one blank line that separated it."""
    start, end = block.start, block.end
    rest = _lines(text[end:])
    if rest and not rest[0][2].strip():
        end += rest[0][1]
    else:
        before = _lines(text[:start])
        if before and not before[-1][2].strip():
            start = before[-1][0]
    return text[:start] + text[end:]


def _block_text(text: str, block: _Block, rid: str, nl: str) -> str:
    """The block's lines in nl line endings, its heading carrying rid."""
    out = []
    for k, (_s, _e, content) in enumerate(block.lines):
        if k == 0 and block.derived:
            content = "## %s: %s" % (rid, block.title)
        out.append(content)
    return nl.join(out) + nl


# ---------------------------------------------------------------- reading files

def _hash(data: Optional[bytes]) -> Optional[str]:
    return None if data is None else "sha256:" + hashlib.sha256(data).hexdigest()


def _read(path: Path, rel: str) -> Optional[bytes]:
    """The bytes of a memory file, or None if absent. Raises env.Unsafe if it is a
    symlink, not a regular file, too large or unreadable."""
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise env.Unsafe(rel, "a symlink or not a regular file")
    if st.st_size > env.MAX_READ:
        raise env.Unsafe(rel, "larger than the %d-byte limit" % env.MAX_READ)
    raw = env.read_nofollow(path)
    if raw is None:
        raise env.Unsafe(rel, "not readable and writable")
    return raw


_UNSAFE_HASH = "unsafe"


def _hash_target(path: Path) -> Optional[str]:
    """Hash of a target as it is now; a symlink or unreadable file never matches."""
    try:
        return _hash(_read(path, ""))
    except env.Unsafe:
        return _UNSAFE_HASH


def _memory_dir(root: Path) -> Optional[Path]:
    """The memory folder if it exists; raises env.Unsafe if a part is not a real folder."""
    path = root
    for k, part in enumerate(env.MEMORY_PARTS):
        path = path / part
        try:
            mode = os.lstat(str(path)).st_mode
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(mode):
            raise env.Unsafe("/".join(env.MEMORY_PARTS[:k + 1]), "a symlink or not a folder")
    return path


class _View:
    """The three files parsed, with IDs derived and duplicates found."""

    def __init__(self, raw: Dict[str, Optional[bytes]], notices: Optional[List[str]] = None,
                 writable: bool = True) -> None:
        self.raw = raw
        self.text = {n: (None if raw.get(n) is None else raw[n].decode("utf-8", "surrogateescape"))
                     for n in FILES}  # type: Dict[str, Optional[str]]
        self.notices = list(notices or [])
        self.writable = writable
        self.blocks = {}  # type: Dict[str, List[Tuple[str, _Block]]]
        parsed = {}
        for name in FILES:
            blocks, conflict = _parse(self.text[name] or "")
            parsed[name] = blocks
            if conflict:
                self.writable = False
                self.notices.append(
                    "nsit: `%s/%s` has git conflict markers. Resolve the conflict first; until then nsit "
                    "writes no memory file." % (MEMORY_REL, name))
        taken = {b.id.lower() for name in FILES for b in parsed[name] if b.id}
        self.where = {}  # type: Dict[str, List[Tuple[str, _Block]]]
        for name in FILES:
            for b in parsed[name]:
                rid = b.id
                if rid is None:
                    digest = hashlib.sha256(" ".join(b.title.split()).casefold()
                                            .encode("utf-8", "surrogateescape")).hexdigest()
                    n = 6
                    while n < len(digest) and "r-" + digest[:n] in taken:
                        n += 1
                    rid = "R-" + digest[:n]
                    taken.add(rid.lower())
                self.where.setdefault(rid.lower(), []).append((name, b))
                self.blocks.setdefault(name, []).append((rid, b))
        self.taken = taken
        self.duplicates = set()  # type: Set[str]
        for key, places in self.where.items():
            active = [n for n, _ in places if n != HISTORY]
            if len(active) > 1 or (active and len(active) < len(places)):
                self.duplicates.add(key)
                rid = next(rid for name, blocks in self.blocks.items() for rid, b in blocks if b is places[0][1])
                self.notices.append(
                    "nsit: rule ID %s appears more than once (%s). Remove or renumber one copy; until then nsit "
                    "won't change that rule." % (rid, ", ".join(n for n, _ in places)))

    def rules(self) -> List[Rule]:
        return [_to_rule(b, rid, name) for name in ACTIVE for rid, b in self.blocks.get(name, [])]

    def find(self, rid: str) -> Tuple[str, _Block]:
        if not self.writable:
            raise Refused(" ".join(self.notices) or "nsit: the memory files can't be written now.")
        if rid.lower() in self.duplicates:
            raise Refused("nsit: rule ID %s appears more than once in the memory files. A person needs to remove "
                          "or renumber one copy first; nothing was changed." % rid)
        places = [(n, b) for n, b in self.where.get(rid.lower(), []) if n != HISTORY]
        if not places:
            if rid.lower() in self.where:
                raise Refused("nsit: rule %s has already ended; nothing was changed." % rid)
            raise Refused("nsit: there is no rule %s; nothing was changed." % rid)
        return places[0]


def _snapshot(mdir: Path) -> Dict[str, Optional[bytes]]:
    return {name: _read(mdir / name, "%s/%s" % (MEMORY_REL, name)) for name in FILES}


# ---------------------------------------------------------------- the lock and recovery

@contextmanager
def _exclusive(root: Path) -> Iterator[Path]:
    """The exclusive state lock. The outermost acquire in this process first finishes
    or drops a crashed write, then removes leftover temporary files."""
    sd = env._state_dir(root, create=True)
    outer = env._dir_key(sd) not in env._held
    with env._lock(sd, exclusive=True):
        if outer:
            _recover(root, sd)
            _cleanup(sd)
        yield sd


def _clear_pending(state: Dict[str, Any]) -> None:
    """Remove the pending record in place. Returns None, so update_state keeps the rest
    of the state (a returned value would replace it)."""
    state.pop(PENDING, None)


def _pending(sd: Path) -> Optional[Dict[str, Any]]:
    state = env._parse(env._read_state_file(sd, env.STATE_FILE))
    record = state.get(PENDING)
    return record if isinstance(record, dict) else None


_SESSION_TARGET = re.compile(r"\.state/session-[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.json\Z")
_TMP_NAME = re.compile(re.escape(env.TMP_PREFIX) + r"[0-9a-f]{1,64}\Z")


def _steps(record: Dict[str, Any], sd: Path) -> Optional[List[Tuple[Path, Optional[str], str, Path]]]:
    """(target, before hash, after hash, prepared file) for each step, or None if the
    record names anything it may not."""
    steps = record.get("steps")
    if not isinstance(steps, list) or not steps:
        return None
    out = []
    mdir = sd.parent
    for step in steps:
        if not isinstance(step, dict):
            return None
        target, before = step.get("target_path"), step.get("before_hash")
        after, prepared = step.get("after_hash"), step.get("prepared_path")
        if not isinstance(target, str) or not (target in FILES or _SESSION_TARGET.match(target)):
            return None
        if not isinstance(prepared, str) or not _TMP_NAME.match(prepared):
            return None
        if not isinstance(after, str) or not (before is None or isinstance(before, str)):
            return None
        out.append((mdir / target, before, after, sd / prepared))
    return out


def _recover(root: Path, sd: Path) -> None:
    record = _pending(sd)
    if record is None:
        return
    steps = _steps(record, sd)
    todo = []
    ok = steps is not None
    for target, before, after, prepared in steps or []:
        now = _hash_target(target)
        if now == after:
            continue
        if now == before and _hash_target(prepared) == after:
            todo.append((prepared, target, before))
        else:
            ok = False
            break
    if not ok:
        _stop(root, record, steps is not None)
        return  # _cleanup removes the prepared files
    for prepared, target, before in todo:
        if _hash_target(target) != before:  # a person changed it while recovery ran
            _stop(root, record, True)
            return
        os.replace(str(prepared), str(target))
        _checkpoint("recover_replaced")

    def done(state: Dict[str, Any]) -> None:
        from . import sweep
        _clear_pending(state)
        # each prepared file had its recorded hash, so the text added was checked (T11)
        sweep.carry(state, record.get("steps") or [])
    env.update_state(root, done)


def _stop(root: Path, record: Dict[str, Any], notify: bool) -> None:
    """Drop a pending record that can't be finished safely, keeping a notice by ID."""
    rid = record.get("rule_id")

    def drop(state: Dict[str, Any]) -> None:
        state.pop(PENDING, None)
        if notify and isinstance(rid, str) and _ANY_ID.match(rid):
            state[STOPPED] = [x for x in state.get(STOPPED, []) if x != rid] + [rid]

    env.update_state(root, drop)


def _cleanup(sd: Path) -> None:
    keep = set()
    record = _pending(sd)
    if record is not None:
        for _t, _b, _a, prepared in _steps(record, sd) or []:
            keep.add(prepared.name)
    with os.scandir(str(sd)) as entries:
        names = [e.name for e in entries if e.name.startswith(env.TMP_PREFIX) and e.name not in keep]
    for name in names:
        try:
            os.unlink(str(sd / name))
        except FileNotFoundError:
            pass


def _recover_if_needed(root: Path, sd: Optional[Path] = None) -> None:
    """Finish or drop a crashed write before reading or planning, unless this process
    already holds the lock (then the outermost holder does it)."""
    sd = sd or env._state_dir(root, create=False)
    if sd is not None and env._dir_key(sd) not in env._held and (_has_tmp(sd) or _pending_unlocked(sd)):
        with _exclusive(root):
            pass


def _pending_unlocked(sd: Path) -> bool:
    """Whether state.json holds a pending write; read without the lock, as a hint only
    (state.json is always replaced whole)."""
    try:
        return _pending(sd) is not None
    except env.Unsafe:
        return False


def _has_tmp(sd: Path) -> bool:
    try:
        with os.scandir(str(sd)) as entries:
            return any(e.name.startswith(env.TMP_PREFIX) for e in entries)
    except OSError:
        return False


# ---------------------------------------------------------------- load

def load(root: Union[str, Path]) -> Memory:
    """Active rules (permanent, then temporary) with derived IDs for hand-written ones.
    Never writes a memory file and never raises for damaged or unsafe files: those give
    notices, and writable=False where writing would be unsafe."""
    root = Path(root)
    try:
        return env._guarded(root, lambda: _load(root))
    except env.Unsafe as problem:
        return Memory([], False, [problem.notice])


def _load(root: Path) -> Memory:
    mdir = _memory_dir(root)
    if mdir is None:
        return Memory([], True, [])
    sd = env._state_dir(root, create=False)
    if sd is None:
        view = _tolerant_view(mdir, None)
        return Memory(view.rules(), view.writable, view.notices, _parsed_hashes(view))
    _recover_if_needed(root, sd)
    with env._lock(sd, exclusive=False):
        view = _tolerant_view(mdir, sd)
    return Memory(view.rules(), view.writable, view.notices, _parsed_hashes(view))


def _parsed_hashes(view: _View) -> Dict[str, str]:
    """What the secret sweep compares (T11): the bytes parsed, not a later read."""
    return {n: _hash(view.raw[n]) for n in ACTIVE if view.raw.get(n) is not None}


def _tolerant_view(mdir: Path, sd: Optional[Path]) -> _View:
    raw = {}  # type: Dict[str, Optional[bytes]]
    notices = []
    writable = True
    for name in FILES:
        try:
            raw[name] = _read(mdir / name, "%s/%s" % (MEMORY_REL, name))
        except env.Unsafe as problem:
            raw[name] = None
            notices.append(problem.notice)
            writable = False
    stopped = []  # type: List[str]
    if sd is not None:
        try:
            state = env._parse(env._read_state_file(sd, env.STATE_FILE))
        except env.Unsafe:
            state = {}
        record = state.get(PENDING)
        steps = _steps(record, sd) if isinstance(record, dict) else None
        overlay = {}
        for target, before, after, prepared in steps or []:
            now = _hash(raw[target.name]) if target.parent == mdir and target.name in FILES else _hash_target(target)
            if now == after:
                continue
            if now == before and _hash_target(prepared) == after and target.parent == mdir and writable:
                overlay[target.name] = prepared
            else:  # a person changed a target: recovery will stop, so read the files as they are
                overlay = {}
                break
        for name, prepared in overlay.items():
            raw[name] = _read(prepared, "")
        stopped = [x for x in state.get(STOPPED, []) if isinstance(x, str)]
    for rid in stopped:
        notices.append("nsit: an interrupted change to rule %s was stopped because a memory file changed "
                       "meanwhile. Check that rule: it may now appear twice." % rid)
    return _View(raw, notices, writable)


# ---------------------------------------------------------------- writes

_Plan = namedtuple("_Plan", "rule_id new_id changes result")  # changes: [(name, new text)] in replace order


def _state_ids(root: Path) -> Set[str]:
    found = set()  # type: Set[str]

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                walk(k)
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str) and _ANY_ID.match(value):
            found.add(value.lower())

    walk(env.read_state(root))
    return found


def _draw(taken: Set[str]) -> str:
    for _ in range(1000):
        rid = "R-%06x" % _rng.getrandbits(24)
        if rid.lower() not in taken:
            return rid
    raise Refused("nsit: no free rule ID was found; nothing was saved.")


def _check(texts: List[str], root: Path) -> secrets.Verdict:
    verdict = secrets.check(texts, root)
    if verdict.status == secrets.FAILED:
        raise Refused("nsit: the secret check failed, so nothing was saved and every file is unchanged.",
                      status="failed")
    return verdict


def _valid_id(rule_id: Any) -> None:
    if not isinstance(rule_id, str) or not _ANY_ID.match(rule_id):
        raise ValueError("refused: not a rule ID")


def _write(root: Union[str, Path], planner: Callable[[_View, Path], _Plan]) -> Any:
    root = Path(root)
    try:
        _recover_if_needed(root)
        for _ in range(RETRIES):
            mdir = _memory_dir(root)
            raw = _snapshot(mdir) if mdir is not None else {n: None for n in FILES}
            view = _View(raw)
            if not view.writable:
                raise Refused(" ".join(view.notices))
            plan = planner(view, root)
            _checkpoint("planned")
            if env._guarded(root, lambda: _apply(root, raw, plan)):
                return plan.result
            time.sleep(_rng.random() * 0.02)  # another writer got there first: let it finish
    except env.Unsafe as problem:
        raise Refused(problem.notice)
    raise Refused("nsit: the memory files kept changing while saving, so nothing was saved. Try again.")


def _apply(root: Path, raw: Dict[str, Optional[bytes]], plan: _Plan) -> bool:
    """Write plan under the exclusive lock. False: something changed, start again."""
    with _exclusive(root) as sd:
        mdir = sd.parent
        if _snapshot(mdir) != raw:
            return False
        if _pending(sd) is not None:  # only when an outer holder skipped recovery
            raise Refused("nsit: an earlier save was interrupted and is not finished yet; nothing was saved. "
                          "Try again once the current nsit run is done.")
        if plan.new_id and plan.new_id.lower() in _state_ids(root):
            return False
        steps = []
        prepared = []
        for name, text in plan.changes:
            data = text.encode("utf-8", "surrogateescape")
            tmp = sd / (env.TMP_PREFIX + os.urandom(8).hex())
            prepared.append(tmp)
            _write_new(tmp, data, mdir / name)
            _checkpoint("prepared_file")
            steps.append({"target_path": name, "before_hash": _hash(raw[name]), "after_hash": _hash(data),
                          "prepared_path": tmp.name})
        _checkpoint("prepared")
        env.update_state(root, lambda state: state.__setitem__(
            PENDING, {"rule_id": plan.rule_id, "steps": steps}))
        _checkpoint("recorded")
        for k, step in enumerate(steps):
            target = mdir / step["target_path"]
            if _hash_target(target) != step["before_hash"]:
                if k == 0:  # nothing replaced yet: forget this attempt and start again
                    env.update_state(root, _clear_pending)
                    for tmp in prepared:
                        try:
                            os.unlink(str(tmp))
                        except FileNotFoundError:
                            pass
                    return False
                raise Refused("nsit: a memory file changed while saving. The save stays recorded and is finished, "
                              "or stopped with a notice, by the next nsit run.", status="interrupted")
            os.replace(str(sd / step["prepared_path"]), str(target))
            _checkpoint("replaced")
        _checkpoint("before_clear")

        def done(state: Dict[str, Any]) -> None:
            from . import sweep
            _clear_pending(state)
            sweep.carry(state, steps)  # the text added was checked: a checked file stays checked (T11)
        env.update_state(root, done)
        return True


def _write_new(tmp: Path, data: bytes, target: Path) -> None:
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    try:
        st = os.lstat(str(target))
    except FileNotFoundError:
        return
    if stat.S_ISREG(st.st_mode):
        os.chmod(str(tmp), stat.S_IMODE(st.st_mode))


def _file_for(rule: Rule) -> str:
    return TEMPORARY if rule.until and _one_line(rule.until) else PERMANENT


def _new_block(view: _View, rule: Rule, root: Path, name: str) -> Tuple[str, str, Rule]:
    rid = _draw(view.taken | _state_ids(root))
    block = _render(rule, rid, _nl(view.text[name]))
    verdict = _check([block], root)
    if verdict.status != secrets.CLEAN:
        raise Refused("nsit: not saved, because the rule contains a secret (%s). Name the `.env` key or describe "
                      "it instead; nothing was written." % ", ".join(verdict.reasons), status="secret")
    parsed, _ = _parse(block)
    return rid, block, _to_rule(parsed[0], rid, name)


def _loads_once(text: str, rid: str) -> str:
    """text, if the new rule rid loads back from it exactly once; else Refused."""
    found = [b for b in _parse(text)[0] if (b.id or "").lower() == rid.lower()]
    if len(found) != 1:
        raise Refused("nsit: the new rule would not load back from the memory file as written, so nothing was "
                      "saved. Check the file for an unusual Markdown construct around its end.")
    return text


def _date(now: Optional[float]) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() if now is None else now))


def _history_entry(view: _View, root: Path, name: str, block: _Block, rid: str, reason: str, by: str,
                   evidence: Optional[str], keep_text: bool, now: Optional[float]) -> str:
    nl = _nl(view.text[HISTORY])
    date = _date(now)
    ended = "- ended: %s · by %s · reason: %s" % (date, _one_line(by) or "user", _one_line(reason))
    if evidence and _one_line(evidence):
        ended += " · evidence: " + _one_line(evidence)
    body = _block_text(view.text[name] or "", block, rid, nl) if keep_text else "## %s%s" % (rid, nl)
    verdict = _check([body, ended] if keep_text else [ended], root)
    if verdict.status == secrets.SECRET:
        return "## %s%s- ended: %s · text withheld: the secret check found %s%s" % (
            rid, nl, date, ", ".join(verdict.reasons), nl)
    return body + ended + nl


def add(root: Union[str, Path], rule: Rule, check: Optional[Callable[[List[Rule]], None]] = None) -> Rule:
    """Store a new rule under a fresh ID, in temporary.md if it has until, else in
    permanent.md. Returns it as stored. Raises Refused (nothing written).

    check(active rules) runs on each attempt, before the lock, and may raise to refuse.
    An attempt whose files changed before the write is planned again, so check always
    sees what the write will replace (a concurrent add of the same rule, say)."""
    def planner(view: _View, root: Path) -> _Plan:
        if check is not None:
            check(view.rules())
        name = _file_for(rule)
        rid, block, stored = _new_block(view, rule, root, name)
        return _Plan(rid, rid, [(name, _loads_once(_append(view.text[name], block, name), rid))], stored)

    return _write(root, planner)


def replace(root: Union[str, Path], old_id: str, rule: Rule, now: Optional[float] = None,
            check: Optional[Callable[[List[Rule]], None]] = None) -> Rule:
    """Put a new rule where old_id was (in its file if both belong to the same one) and
    move the old block to history. Returns the new rule. Raises Refused. check: as in add."""
    _valid_id(old_id)
    def planner(view: _View, root: Path) -> _Plan:
        name, block = view.find(old_id)
        if check is not None:
            check(view.rules())
        new_name = _file_for(rule)
        rid, new_block, stored = _new_block(view, rule, root, new_name)
        entry = _history_entry(view, root, name, block, old_id, "replaced by " + rid, rule.by or "user",
                               None, True, now)
        changes = [(HISTORY, _append(view.text[HISTORY], entry, HISTORY))]
        text = view.text[name] or ""
        if new_name == name:
            if not new_block.endswith("\n"):
                new_block += _nl(text)
            changes.append((name, _loads_once(text[:block.start] + new_block + text[block.end:], rid)))
        else:
            changes.append((new_name, _loads_once(_append(view.text[new_name], new_block, new_name), rid)))
            changes.append((name, _remove(text, block)))
        return _Plan(old_id, rid, changes, stored)

    return _write(root, planner)


def end(root: Union[str, Path], rule_id: str, reason: str, by: str, evidence: Optional[str] = None,
        keep_text: bool = True, now: Optional[float] = None) -> None:
    """Move a rule to history with a line giving the date, who, the reason and the
    evidence. If that text holds a secret, history gets only the ID and a line saying
    the text was withheld. keep_text=False keeps only the ID and the reason line.
    Raises Refused (nothing written), also when the secret check fails."""
    _valid_id(rule_id)
    def planner(view: _View, root: Path) -> _Plan:
        name, block = view.find(rule_id)
        entry = _history_entry(view, root, name, block, rule_id, reason, by, evidence, keep_text, now)
        return _Plan(rule_id, None, [(HISTORY, _append(view.text[HISTORY], entry, HISTORY)),
                                     (name, _remove(view.text[name] or "", block))], None)

    _write(root, planner)


def note(root: Union[str, Path], rule_id: str, text: str, now: Optional[float] = None) -> None:
    """Append a dated note about rule_id to history (an exception used, D10), changing
    nothing else. Its heading names the rule after other words, so it never reads as
    the rule's own block. Raises Refused (nothing written)."""
    _valid_id(rule_id)

    def planner(view: _View, root: Path) -> _Plan:
        nl = _nl(view.text[HISTORY])
        entry = "## Exception for %s%s- used: %s · %s%s" % (rule_id, nl, _date(now), _one_line(text), nl)
        verdict = _check([entry], root)
        if verdict.status != secrets.CLEAN:
            raise Refused("nsit: the history note was not saved, because it contains a secret (%s)."
                          % ", ".join(verdict.reasons), status="secret")
        return _Plan(rule_id, None, [(HISTORY, _append(view.text[HISTORY], entry, HISTORY))], None)

    _write(root, planner)


def set_field(root: Union[str, Path], rule_id: str, key: str, value: Any) -> Rule:
    """Set one `- key: value` line of a rule, keeping every other line as written.
    value is text, a list (requires, refs, distinct), or a Scope (scope, forbid).
    A hand-written rule keeps its heading (and so its derived ID). Returns the rule."""
    return set_fields(root, rule_id, {key: value})


def set_fields(root: Union[str, Path], rule_id: str, values: Dict[str, Any]) -> Rule:
    """set_field for several keys, in one write: all are saved, or none."""
    _valid_id(rule_id)
    if not values:
        raise ValueError("refused: no field to set")
    rendered = {}  # type: Dict[str, str]
    for key, value in values.items():
        if not isinstance(key, str) or not _KEY.match(key) or key in _NOT_SETTABLE:
            raise ValueError("refused: field %r can't be set" % (key if isinstance(key, str) else type(key).__name__))
        rendered[key] = _render_value(key, value)

    def planner(view: _View, root: Path) -> _Plan:
        name, block = view.find(rule_id)
        text = view.text[name] or ""
        nl = _nl(text)
        verdict = _check(["- %s: %s" % kv for kv in rendered.items()], root)
        if verdict.status != secrets.CLEAN:
            raise Refused("nsit: not saved, because the value contains a secret (%s); nothing was written."
                          % ", ".join(verdict.reasons), status="secret")
        new_block = text[block.start:block.end]
        for key, value in rendered.items():
            parsed = _parse(new_block)[0]
            new_block = _set_line(new_block, parsed[0], key, value, nl)
        new_text = text[:block.start] + new_block + text[block.end:]
        parsed = [b for b in _parse(new_block)[0]]
        stored = _to_rule(parsed[0], rule_id, name) if parsed else None
        return _Plan(rule_id, None, [(name, new_text)], stored)

    return _write(root, planner)


def _set_line(text: str, block: _Block, key: str, rendered: str, nl: str) -> str:
    """text (one block) with its `- key:` line set to rendered, or the line added."""
    new_line = "- %s: %s" % (key, rendered)
    out = []
    replaced = False
    skipping = False
    for k, (_s, e, content) in enumerate(block.lines):
        ending = text[_s:e][len(content):] or nl
        if k == 0:
            out.append(content + ending)
            continue
        f = _FIELD.match(content)
        if skipping and content.strip() and not f and not _ITEM.match(content):
            continue  # a continuation of the line being replaced
        skipping = False
        if f and f.group(1).lower() == key and not replaced:
            prefix = content[:len(content) - len(content.lstrip())] + content.lstrip()[:1] + " "
            out.append(prefix + "%s: %s" % (key, rendered) + ending)
            replaced = skipping = True
            continue
        out.append(content + ending)
    if not replaced:
        if not out[-1].endswith("\n"):
            out[-1] += nl
        out.append(new_line + nl)
    new_block = "".join(out)
    if not text[block.start:block.end].endswith("\n") and replaced:
        new_block = new_block[:-len(nl)] if new_block.endswith(nl) else new_block
    return new_block + text[block.end:]
