"""nsit: record, list, replace and end project rules.

    nsit add [--distinct ID|FILE:LINE]...          rule on stdin
    nsit replace ID|FILE:LINE [--distinct ...]...  rule on stdin; needs the user's approval
    nsit end ID --reason TEXT                      needs the user's approval
    nsit keep ID                                   silence a temporary rule's "may be over" notice
    nsit adopt ID|FILE:LINE                        forbid or requires on stdin: give a rule a breaking action
    nsit breach ID                                 the user says the rule was broken: it blocks from now on
    nsit allow ID                                  one exception, this session; needs the user's approval
    nsit list | similar TEXT | --version

stdin holds ``key: value`` lines, one list item per repeated key (O3), or a JSON object
with the same keys. Exit 0 done, 1 refused (the message says why), 2 usage error.
Messages never repeat input text, so a secret typed by mistake is never echoed.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import time
from typing import TYPE_CHECKING

from . import __version__, enforce, env, expiry, globs, secrets, similar, store

if TYPE_CHECKING:
    from pathlib import Path
    from typing import IO, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union

MAX_STDIN = 64 * 1024
MAX_ITEMS = 20
LIMITS = {"title": 300, "why": 1000, "by": 100, "until": 300, "reason": 1000, "item": 300}
SINGLE = ("title", "why", "by", "global", "until", "enforce")
REPEATED = ("path", "command", "keyword", "forbid_path", "forbid_command", "requires", "ref")
KEYS = frozenset(SINGLE + REPEATED)
WARN_LINES = 150
USAGE = ("usage: nsit add [--distinct ID|FILE:LINE]... | replace ID|FILE:LINE [--distinct ...]... "
         "| end ID --reason TEXT | keep ID | adopt ID|FILE:LINE | breach ID | allow ID | list | similar TEXT "
         "| --version")
ADOPT_KEYS = frozenset({"forbid_path", "forbid_command", "requires", "command"})

_KEY_LINE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)[ \t]*:(.*)\Z", re.S)
_CTRL = re.compile(r"[\x00-\x1f\x7f  ]")
_EMAIL = re.compile(r"[^\s@<>]+@[^\s@<>]+")
_RULE_ID = re.compile(r"R-[0-9A-Za-z]{1,64}\Z")
_FILE_LINE = re.compile(r"(.+):([1-9][0-9]{0,8})\Z")
_UNTIL = re.compile(r"(merged|exists|missing|date|session|manual)\b[ \t]*(.*)\Z", re.I)
_TRUE, _FALSE = ("yes", "true", "1", "on"), ("no", "false", "0", "off")


class Usage(Exception):
    """Exit 2: the command or its input is malformed."""


class Refuse(Exception):
    """Exit 1: understood, but not done. The message never quotes input."""


# ---------------------------------------------------------------- output

def _write(text: str, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    data = text if text.endswith("\n") else text + "\n"
    buffer = getattr(stream, "buffer", None)
    if buffer is None:
        stream.write(data.encode("utf-8", "replace").decode("utf-8"))
        return
    stream.flush()
    buffer.write(data.encode("utf-8", "replace"))
    buffer.flush()


# ---------------------------------------------------------------- input

def _one_line(text: str) -> str:
    return " ".join(_CTRL.sub(" ", text).split())


def _parse_input(raw: bytes) -> Dict[str, Union[str, List[str]]]:
    if len(raw) > MAX_STDIN:
        raise Refuse("nsit: the input is larger than %d bytes; nothing was saved." % MAX_STDIN)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refuse("nsit: the input is not valid UTF-8; nothing was saved.")
    text = text.lstrip("﻿")
    if not text.strip():
        raise Usage("nsit: no rule on stdin. Send `key: value` lines, starting with `title:`.")
    if text.lstrip().startswith(("{", "[")):
        return _strict(_parse_json(text))
    fields = {}  # type: Dict[str, Union[str, List[str]]]
    last = None  # type: Optional[Tuple[str, int]]
    for line in text.splitlines():
        if not line.strip():
            continue
        m = None if line[:1] in (" ", "\t") else _KEY_LINE.match(line)
        if m:
            key, value = m.group(1).lower(), m.group(2).strip()
            if key not in KEYS:
                raise Usage("nsit: unknown key in the input. Keys: %s. Indent a line to continue the one "
                            "above." % ", ".join(SINGLE + REPEATED))
            if key in SINGLE:
                if key in fields:
                    raise Usage("nsit: `%s` given twice; only list keys repeat (%s)." % (key, ", ".join(REPEATED)))
                fields[key] = value
                last = (key, -1)
            else:
                items = fields.setdefault(key, [])
                items.append(value)  # type: ignore[union-attr]
                last = (key, len(items) - 1)  # type: ignore[arg-type]
            continue
        if last is None:
            raise Usage("nsit: the input must start with a `key: value` line, such as `title: ...`.")
        key, index = last
        if index < 0:
            fields[key] = "%s\n%s" % (fields[key], line.strip())
        else:
            items = fields[key]
            items[index] = "%s\n%s" % (items[index], line.strip())  # type: ignore[index]
    return fields


def _strict(fields: Dict[str, Union[str, List[str]]]) -> Dict[str, Union[str, List[str]]]:
    """Refuse lone surrogates that JSON escapes (\\udcff) can smuggle past the UTF-8 check."""
    for value in fields.values():
        for v in ([value] if isinstance(value, str) else value):
            try:
                v.encode("utf-8")
            except UnicodeEncodeError:
                raise Refuse("nsit: the input is not valid UTF-8; nothing was saved.")
    return fields


def _parse_json(text: str) -> Dict[str, Union[str, List[str]]]:
    try:
        data = json.loads(text)
    except ValueError:
        raise Usage("nsit: the input looks like JSON but doesn't parse.")
    if not isinstance(data, dict):
        raise Usage("nsit: JSON input must be one object with the same keys as `key: value` input.")
    fields = {}  # type: Dict[str, Union[str, List[str]]]
    for key, value in data.items():
        if not isinstance(key, str) or key.lower() not in KEYS:
            raise Usage("nsit: unknown JSON key. Keys: %s." % ", ".join(SINGLE + REPEATED))
        key = key.lower()
        if key == "global" and isinstance(value, bool):
            value = "yes" if value else "no"
        if key in SINGLE:
            if not isinstance(value, str):
                raise Usage("nsit: JSON `%s` must be a string." % key)
            fields[key] = value
        else:
            values = [value] if isinstance(value, str) else value
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise Usage("nsit: JSON `%s` must be a string or a list of strings." % key)
            fields[key] = list(values)
    return fields


def _text(fields: Dict[str, Union[str, List[str]]], key: str, limit: int) -> str:
    value = _one_line(str(fields.get(key, "")))
    if len(value) > limit:
        raise Refuse("nsit: `%s` is longer than %d characters; nothing was saved." % (key, limit))
    return value


def _items(fields: Dict[str, Union[str, List[str]]], key: str) -> Tuple[str, ...]:
    raw = fields.get(key, [])
    values = [_one_line(v) for v in raw]  # type: ignore[union-attr]
    values = [v for v in values if v]
    if len(values) > MAX_ITEMS:
        raise Refuse("nsit: more than %d `%s` items; nothing was saved." % (MAX_ITEMS, key))
    for v in values:
        if len(v) > LIMITS["item"]:
            raise Refuse("nsit: a `%s` item is longer than %d characters; nothing was saved."
                         % (key, LIMITS["item"]))
    out = []
    for v in values:
        if v not in out:
            out.append(v)
    return tuple(out)


def _patterns(fields: Dict[str, Union[str, List[str]]], key: str, kind: str) -> Tuple[str, ...]:
    values = _items(fields, key)
    for v in values:
        problem = globs.pattern_error(kind, v)
        if problem:
            raise Refuse("nsit: `%s`: %s; nothing was saved." % (key, problem))
    return values


def _until(text: str, root: Path) -> Optional[str]:
    """The until line as stored: `session` gets this session's ID and `merged` its
    target and the target's current commit (T08)."""
    if not text:
        return None
    m = _UNTIL.match(text)
    if not m:
        raise Refuse("nsit: `until` must start with merged, exists, missing, date, session or manual; "
                     "nothing was saved.")
    kind, rest = m.group(1).lower(), m.group(2).strip()
    if kind in ("session", "manual"):
        if rest:
            raise Refuse("nsit: `until: %s` takes nothing after it; nothing was saved." % kind)
        if kind == "session":
            sid = os.environ.get(expiry.SESSION_VAR, "")
            if not env._SESSION_ID.match(sid):
                raise Refuse("nsit: `until: session` works only inside a Claude Code session, which tells nsit "
                             "its ID; nothing was saved.")
            return "session " + sid
    elif kind == "date":
        try:
            datetime.datetime.strptime(rest, "%Y-%m-%d")
        except ValueError:
            raise Refuse("nsit: `until: date` needs a date as YYYY-MM-DD; nothing was saved.")
    elif kind in ("exists", "missing"):
        problem = globs.pattern_error("path", rest.strip("`")) if rest else "a path is missing"
        if problem or any(c in rest for c in "*?["):
            raise Refuse("nsit: `until: %s` needs one file path inside the project; nothing was saved." % kind)
    else:
        parsed = expiry.parse_until("merged " + rest) if rest and not rest.startswith("->") else None
        if parsed is None:
            raise Refuse("nsit: `until: merged` needs a branch, as `merged <branch> -> <target>`; nothing was "
                         "saved.")
        _k, glob, target, recorded_name, recorded = parsed
        if recorded or recorded_name:
            raise Refuse("nsit: write `until: merged <branch> -> <target>` without the `(... at ...)` part: nsit "
                         "records the target's commit itself. Nothing was saved.")
        if globs.pattern_error("path", glob) or (target is not None and not env._is_branch(target)):
            raise Refuse("nsit: `until: merged` needs a branch name or glob (`feature/*`, not `*`) and a target "
                         "branch name; nothing was saved.")
        return expiry.merged_until(root, glob, target)
    return "%s%s" % (kind, " " + rest if rest else "")


def _by(fields: Dict[str, Union[str, List[str]]], root: Path) -> str:
    """Who decided: the input's `by`, else git's user.name, else "user" (D5)."""
    given = _text(fields, "by", LIMITS["by"])
    if given:
        if _EMAIL.search(given):
            raise Refuse("nsit: `by` holds an email address; give the person's name only. Nothing was saved.")
        if "·" in given:
            raise Refuse("nsit: `by` can't contain `·`; nothing was saved.")
        return given
    return _git_name(root)


def _git_name(root: Path) -> str:
    name = _one_line(env.run_git(root, "config", "--get", "user.name") or "")
    if not name or len(name) > LIMITS["by"] or _EMAIL.search(name) or "·" in name or "@" in name:
        return "user"
    return name


def _build(fields: Dict[str, Union[str, List[str]]], root: Path) -> store.Rule:
    """A checked rule from the input. Raises Usage or Refuse; checks secrets last."""
    title = _text(fields, "title", LIMITS["title"])
    if not title:
        raise Usage("nsit: `title` is required: one imperative sentence.")
    why = _text(fields, "why", LIMITS["why"])
    flag = _text(fields, "global", 10).lower()
    if flag and flag not in _TRUE + _FALSE:
        raise Refuse("nsit: `global` must be yes or no; nothing was saved.")
    is_global = flag in _TRUE
    paths = _patterns(fields, "path", "path")
    commands = _patterns(fields, "command", "command")
    keywords = _items(fields, "keyword")
    if is_global and (paths or commands or keywords):
        raise Refuse("nsit: a rule is either `global: yes` or scoped by path, command or keyword, not both; "
                     "nothing was saved.")
    if not is_global and not (paths or commands or keywords):
        raise Refuse("nsit: give the narrowest scope: `path:`, `command:` or `keyword:` lines, or `global: yes`. "
                     "Nothing was saved.")
    forbid = store.Scope(False, _patterns(fields, "forbid_path", "path"),
                         _patterns(fields, "forbid_command", "command"))
    requires = _patterns(fields, "requires", "command")
    if requires and not commands:
        raise Refuse("nsit: `requires` needs the commands it must come before, as `command:` lines; "
                     "nothing was saved.")
    refs = _patterns(fields, "ref", "path")
    raw_until = fields.get("until")
    if isinstance(raw_until, str) and re.match(r"\s*(exists|missing)\s", raw_until, re.I) \
            and re.search(r"[\x00-\x1f\x7f]|\s\s", raw_until.strip()[7:].strip()):
        raise Refuse("nsit: `until: exists/missing` can't hold a path with repeated spaces or control characters: "
                     "nsit would store a different path. Nothing was saved.")
    until = _until(_text(fields, "until", LIMITS["until"]), root)
    enforce = _text(fields, "enforce", 20).lower()
    if enforce and enforce != "advisory":
        raise Refuse("nsit: `enforce` can only be `advisory` (for lessons); enforcement starts from a confirmed "
                     "violation. Nothing was saved.")
    by = _by(fields, root)
    texts = [title, why, by, until or ""] + list(paths + commands + keywords + forbid.paths + forbid.commands
                                                 + requires + refs)
    _check_secrets(texts, root)
    head = env.repo_info(root).head
    return store.Rule(title=title, why=why, scope=store.Scope(is_global, paths, commands, keywords),
                      forbid=forbid, requires=requires, enforce=enforce or "remind", by=by,
                      date=time.strftime("%Y-%m-%d", time.gmtime()), commit=head[:12] if head else None,
                      refs=refs, until=until)


def _check_secrets(texts: Sequence[str], root: Path) -> None:
    verdict = secrets.check(list(texts), root)
    if verdict.status == secrets.CLEAN:
        return
    if verdict.status == secrets.SECRET:
        raise Refuse("nsit: not saved, because the rule contains a secret (%s). Name the `.env` key or describe "
                     "it instead; nothing was written." % ", ".join(verdict.reasons))
    raise Refuse("nsit: the secret check failed, so nothing was saved and every file is unchanged.")


# ---------------------------------------------------------------- arguments

def _options(args: Sequence[str], allowed: Sequence[str]) -> Tuple[List[str], Dict[str, List[str]]]:
    """Positional arguments and --option values (each option takes one value)."""
    pos = []  # type: List[str]
    opts = {}  # type: Dict[str, List[str]]
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--"):
            name, eq, value = a[2:].partition("=")
            if name not in allowed:
                raise Usage(USAGE)
            if not eq:
                if i + 1 >= len(args):
                    raise Usage("nsit: --%s needs a value." % name)
                i += 1
                value = args[i]
            opts.setdefault(name, []).append(value)
        else:
            pos.append(a)
        i += 1
    return pos, opts


def _distinct(root: Path, values: Sequence[str], memory: store.Memory) -> Tuple[str, ...]:
    """--distinct values as stored: rule IDs, and FILE:LINE #hash for instruction lines."""
    ids = {r.id.lower(): r.id for r in memory.rules}
    out = []  # type: List[str]
    for v in values:
        if _RULE_ID.match(v):
            if v.lower() not in ids:
                raise Refuse("nsit: --distinct names no active rule; check `nsit list`. Nothing was saved.")
            item = ids[v.lower()]
        else:
            m = _FILE_LINE.match(v)
            if not m:
                raise Usage("nsit: --distinct takes a rule ID or FILE:LINE.")
            rel = similar.normalize_rel(m.group(1))
            line = similar.instruction_line(root, rel, int(m.group(2))) if rel else None
            if line is None:
                raise Refuse("nsit: --distinct names no readable instruction line; nothing was saved.")
            item = "%s:%s #%s" % (rel, m.group(2), similar.line_hash(line))
        if item not in out:
            out.append(item)
    return tuple(out)


def _stdin(stdin: Optional[IO[bytes]]) -> bytes:
    stream = stdin if stdin is not None else sys.stdin.buffer
    return stream.read(MAX_STDIN + 1)


# ---------------------------------------------------------------- commands

def _withhold(root: Path, texts: List[str], shown: Optional[List[str]] = None) -> List[str]:
    """What to print for each text: shown[i] (default texts[i]), or a note naming the
    detector if texts[i] as written or shown[i] as printed (whitespace squeezed, file
    names included) holds a secret or can't be checked. Memory and instruction files,
    and their names, may hold a secret a person wrote; it is never printed."""
    shown = list(texts) if shown is None else shown
    if not texts or secrets.check(list(texts) + list(shown), root).status == secrets.CLEAN:
        return shown
    out = []
    for text, show in zip(texts, shown):
        verdict = secrets.check([text, show], root)
        out.append(show if verdict.status == secrets.CLEAN else
                   "[text withheld: %s]" % ", ".join(verdict.reasons))
    return out


def _screen(root: Path, rule: store.Rule, memory: store.Memory, ignore: Sequence[str],
            dup_ignore: Sequence[str] = ()) -> None:
    """Refuse an exact duplicate, and any similar rule not marked distinct."""
    dup = similar.duplicate_of(root, rule, ignore=dup_ignore)
    if dup:
        msg = ("nsit: not saved: %s is an exact duplicate of this rule. Use it as it is, or ask the user before "
               "`nsit replace %s`." % (dup, dup))
        raise Refuse(_withhold(root, [dup], [msg])[0])
    found = similar.find(root, rule.title, rule.scope, ignore=ignore)
    if found:
        lines = ["nsit: not saved. Similar instructions already exist:"]
        lines += ["  %s (%s): %s" % (src, ", ".join(c.labels), text) for c, src, text in _safe(root, found)]
        lines.append("If the new rule means something else, run the same command again with --distinct <ID or "
                     "FILE:LINE> for each. If it supersedes one, ask the user, then use "
                     "`nsit replace <ID or FILE:LINE>`.")
        raise Refuse("\n".join(lines))


def _safe(root: Path, found: List[similar.Candidate]) -> List[Tuple[similar.Candidate, str, str]]:
    """Each candidate with its source and text as they may be printed: a file name or
    text holding a secret is replaced by a note."""
    sources = _withhold(root, [c.source for c in found])
    texts = _withhold(root, [c.text for c in found], [_one_line(c.text) for c in found])
    return list(zip(found, sources, texts))


def _recheck(rule: store.Rule, ignore: Sequence[str] = ()) -> Callable[[List[store.Rule]], None]:
    """A store check: refuse if another nsit run saved the same rule meanwhile. The store
    runs it on the files each write attempt replaces, without holding the lock."""
    skip = {i.lower() for i in ignore}

    def check(rules: List[store.Rule]) -> None:
        for other in rules:
            if other.id.lower() not in skip and similar.is_duplicate(rule, other):
                raise Refuse("nsit: not saved: %s, saved just now, is an exact duplicate of this rule." % other.id)

    return check


def _cmd_add(root: Path, args: Sequence[str], stdin: Optional[IO[bytes]]) -> int:
    pos, opts = _options(args, ("distinct",))
    if pos:
        raise Usage(USAGE)
    fields = _parse_input(_stdin(stdin))
    rule = _build(fields, root)
    memory = store.load(root)
    distinct = _distinct(root, opts.get("distinct", []), memory)
    hidden = _hidden(memory)
    _screen(root, rule, memory, distinct + hidden, dup_ignore=hidden)
    stored = store.add(root, rule._replace(distinct=distinct), check=_recheck(rule, hidden))
    _hold_session(root, stored)
    name = store.TEMPORARY if stored.kind == "temporary" else store.PERMANENT
    _write("nsit: saved %s in %s/%s." % (stored.id, store.MEMORY_REL, name))
    _observe(root, stored)
    _warn_size(root, name)
    return 0


def _hidden(memory: store.Memory) -> Tuple[str, ...]:
    """IDs of other sessions' `until: session` rules: they don't apply here, so a rule
    like one of them is no duplicate."""
    session = os.environ.get(expiry.SESSION_VAR)
    return tuple(r.id for r in memory.rules if not expiry.applies(r, session))


def _others(memory: store.Memory) -> Set[str]:
    """IDs `list` and `similar` leave out: inside a Claude Code session, other sessions'
    `until: session` rules (T12). The user's own terminal, with no session ID, sees all."""
    return {r.id.lower() for r in memory.rules} & {i.lower() for i in _hidden(memory)} \
        if os.environ.get(expiry.SESSION_VAR) else set()


def _hold_session(root: Path, rule: store.Rule) -> None:
    """Make sure the session file of a new `session` rule exists: a rule whose session
    file is gone counts as ended (T08). SessionStart creates it; this covers a session
    whose SessionStart couldn't. Runs after the save, so a refused save changes nothing."""
    parsed = expiry.parse_until(rule.until) if rule.until else None
    if parsed and parsed[0] == "session" and parsed[1]:
        try:
            env.update_state(root, lambda state: None, session=parsed[1])
        except (env.Unsafe, ValueError, OSError, RuntimeError):
            pass


def _observe(root: Path, rule: store.Rule) -> None:
    """Record the branches a new `until: merged` rule watches; best effort, since the
    rule is saved already and its until line holds the target's commit."""
    if not rule.until:
        return
    try:
        expiry.observe(root, rule)
    except Exception:  # noqa: BLE001 - the next check observes again
        pass


def _warn_size(root: Path, name: str) -> None:
    raw = env.read_nofollow(root.joinpath(*env.MEMORY_PARTS, name))
    if raw is None:
        return
    n = raw.count(b"\n") + (0 if raw.endswith(b"\n") or not raw else 1)
    if n > WARN_LINES:
        _write("nsit: %s has %d lines, more than %d. Suggest ending rules that no longer apply (`nsit list`)."
               % (name, n, WARN_LINES))


def _cmd_replace(root: Path, args: Sequence[str], stdin: Optional[IO[bytes]]) -> int:
    pos, opts = _options(args, ("distinct",))
    if len(pos) != 1:
        raise Usage(USAGE)
    target = pos[0]
    if _RULE_ID.match(target):
        fields = _parse_input(_stdin(stdin))
        rule = _build(fields, root)
        memory = store.load(root)
        old = next((r for r in memory.rules if r.id.lower() == target.lower()), None)
        if old is None:
            raise Refuse("nsit: there is no active rule %s (check `nsit list`); nothing was changed." % target)
        linked = tuple(r.id for r in memory.rules if old.id.lower() in {d.lower() for d in r.distinct})
        # the new rule gets a new ID: carry the old one's pairs, both directions, so they stay distinct
        distinct = tuple(dict.fromkeys(old.distinct + linked + _distinct(root, opts.get("distinct", []), memory)))
        hidden = _hidden(memory)
        _screen(root, rule, memory, (old.id,) + distinct + hidden, dup_ignore=(old.id,) + hidden)
        stored = store.replace(root, old.id, rule._replace(distinct=distinct),
                               check=_recheck(rule, (old.id,) + hidden))
        _hold_session(root, stored)
        _observe(root, stored)
        expiry.forget(root, old.id)
        _write("nsit: replaced %s with %s; the old rule is in %s/%s." % (old.id, stored.id, store.MEMORY_REL,
                                                                          store.HISTORY))
        return 0
    m = _FILE_LINE.match(target)
    if not m:
        raise Usage("nsit: replace takes a rule ID or FILE:LINE.")
    fields = _parse_input(_stdin(stdin))
    rule = _build(fields, root)
    rel, lineno = similar.normalize_rel(m.group(1)), int(m.group(2))
    if rel is None or not similar.is_instruction(rel) or similar.is_private(root, rel):
        raise Refuse("nsit: that file is not an instruction file nsit may change (private instruction files, such "
                     "as CLAUDE.local.md, are never read or edited). Nothing was changed.")
    line = similar.instruction_line(root, rel, lineno)
    if line is None:
        raise Refuse("nsit: that line doesn't exist; nothing was changed.")
    lead = re.match(r"\s*(?:[-*+]|\d+[.)])?\s*", line).group(0)
    new = lead + rule.title
    squeezed = _one_line(line)
    checked = _withhold(root, [line], [squeezed])[0]  # the raw line and how it reads once spaces collapse
    line = line if checked == squeezed else checked
    msg = ("nsit: %s:%d is an instruction line, so nsit records nothing. Propose this exact edit to the user, and "
           "make it only with their OK:\n  file: %s, line %d\n  old: %s\n  new: %s" % (rel, lineno, rel, lineno,
                                                                                    line, new))
    withheld = _withhold(root, [rel], [msg])[0]
    if withheld != msg:
        raise Refuse("nsit: the file name holds a secret %s, so nsit won't print it; ask the user to rename the "
                     "file. Nothing was changed." % withheld)
    _write(msg)
    return 0


def _cmd_end(root: Path, args: Sequence[str]) -> int:
    pos, opts = _options(args, ("reason",))
    if len(pos) != 1 or not _RULE_ID.match(pos[0]) or len(opts.get("reason", [])) != 1:
        raise Usage("usage: nsit end ID --reason TEXT")
    reason = _one_line(opts["reason"][0])
    if not reason:
        raise Usage("nsit: --reason must say why the rule ends.")
    if len(reason) > LIMITS["reason"]:
        raise Refuse("nsit: the reason is longer than %d characters; nothing was changed." % LIMITS["reason"])
    found = enforce.written_record(root, pos[0])
    if found is not None:
        if found[1].get("ended") is True or not enforce.end_written(root, pos[0]):
            raise Refuse("nsit: %s has already ended; nothing was changed." % pos[0])
        source = _withhold(root, [found[1]["source"].split(" #", 1)[0]])[0]
        _write("nsit: %s no longer enforces %s; the instruction line itself is unchanged." % (pos[0], source))
        return 0
    store.end(root, pos[0], reason, _git_name(root))
    expiry.forget(root, pos[0])
    _write("nsit: ended %s; it is in %s/%s." % (pos[0], store.MEMORY_REL, store.HISTORY))
    return 0


def _cmd_keep(root: Path, args: Sequence[str]) -> int:
    if len(args) != 1 or not _RULE_ID.match(args[0]):
        raise Usage("usage: nsit keep ID")
    rule = next((r for r in store.load(root).rules if r.id.lower() == args[0].lower()), None)
    if rule is None:
        raise Refuse("nsit: there is no active rule %s (check `nsit list`); nothing was changed." % args[0])
    if not rule.until or not expiry.keep(root, rule):
        raise Refuse("nsit: rule %s has no \"may be over\" notice to silence now; nothing was changed." % rule.id)
    _write("nsit: the notice for %s is silenced until its evidence changes." % rule.id)
    return 0


def _session_rule(root: Path, rule_id: str) -> Optional[store.Rule]:
    """The active rule rule_id as enforcement sees it in this session: memory rules
    (with a forbid derived from their title) and derived instruction-line rules."""
    session = os.environ.get(expiry.SESSION_VAR)
    rules = [r for r in store.load(root).rules if expiry.applies(r, session)]
    return next((r for r in enforce.with_written(root, rules) if r.id.lower() == rule_id.lower()), None)


def _enforceable(root: Path, args: Sequence[str], usage: str) -> store.Rule:
    if len(args) != 1 or not _RULE_ID.match(args[0]):
        raise Usage(usage)
    rule = _session_rule(root, args[0])
    if rule is None:
        raise Refuse("nsit: there is no active rule %s (check `nsit list`); nothing was changed." % args[0])
    if rule.enforce == "advisory":
        raise Refuse("nsit: %s is a lesson: it reminds and never blocks. Nothing was changed." % rule.id)
    if not (rule.forbid.paths or rule.forbid.commands or rule.requires):
        raise Refuse("nsit: %s has no action nsit can check. First `nsit adopt %s` with `forbid_command:`, "
                     "`forbid_path:` or `requires:` lines on stdin. Nothing was changed." % (rule.id, rule.id))
    return rule


def _cmd_breach(root: Path, args: Sequence[str]) -> int:
    rule = _enforceable(root, args, "usage: nsit breach ID")
    if rule.enforce == "block":
        _write("nsit: %s already blocks its breaking actions; nothing was changed." % rule.id)
        return 0
    if not enforce.confirm(root, rule.id):
        raise Refuse("nsit: the violation of %s could not be recorded; nothing was changed." % rule.id)
    _write("nsit: recorded the violation of %s: from now on nsit blocks its breaking actions. Only the user can "
           "approve one exception (`nsit allow %s`)." % (rule.id, rule.id))
    return 0


def _cmd_allow(root: Path, args: Sequence[str]) -> int:
    rule = _enforceable(root, args, "usage: nsit allow ID")
    session = os.environ.get(expiry.SESSION_VAR, "")
    if not env._SESSION_ID.match(session):
        raise Refuse("nsit: `nsit allow` works only inside a Claude Code session, which tells nsit its ID; "
                     "nothing was changed.")
    enforce.allow(root, session, rule.id)
    _write("nsit: one exception approved for %s: the next action it would block or pause goes through, in this "
           "session only, when run alone (one per command). History records it when it is used." % rule.id)
    return 0


def _cmd_adopt(root: Path, args: Sequence[str], stdin: Optional[IO[bytes]]) -> int:
    if len(args) != 1:
        raise Usage("usage: nsit adopt ID|FILE:LINE  (stdin: forbid_command, forbid_path, requires, command)")
    target = args[0]
    if not _RULE_ID.match(target) and not _FILE_LINE.match(target):
        raise Usage("nsit: adopt takes a rule ID or FILE:LINE.")
    fields = _parse_input(_stdin(stdin))
    if set(fields) - ADOPT_KEYS:
        raise Usage("nsit: adopt takes only %s lines." % ", ".join(sorted(ADOPT_KEYS)))
    forbid = store.Scope(False, _patterns(fields, "forbid_path", "path"),
                         _patterns(fields, "forbid_command", "command"))
    requires = _patterns(fields, "requires", "command")
    commands = _patterns(fields, "command", "command")
    if not (forbid.paths or forbid.commands or requires):
        raise Usage("nsit: adopt needs `forbid_command:`, `forbid_path:` or `requires:` lines on stdin.")
    if _RULE_ID.match(target):
        return _adopt_rule(root, target, forbid, requires, commands)
    return _adopt_line(root, target, forbid, requires, commands)


def _merged(a: Sequence[str], b: Sequence[str]) -> Tuple[str, ...]:
    return tuple(dict.fromkeys(tuple(a) + tuple(b)))


def _adopt_rule(root: Path, rule_id: str, forbid: store.Scope, requires: Tuple[str, ...],
                commands: Tuple[str, ...]) -> int:
    if enforce.written_record(root, rule_id) is not None:
        raise Refuse("nsit: %s is a written rule nsit already enforces; nothing was changed." % rule_id)
    session = os.environ.get(expiry.SESSION_VAR)
    rule = next((r for r in store.load(root).rules if r.id.lower() == rule_id.lower() and expiry.applies(r, session)),
                None)
    if rule is None:
        raise Refuse("nsit: there is no active rule %s (check `nsit list`); nothing was changed." % rule_id)
    if rule.enforce == "advisory":
        raise Refuse("nsit: %s is a lesson: it reminds and never blocks. Nothing was changed." % rule.id)
    if commands:
        raise Refuse("nsit: `command:` lines are for FILE:LINE. To change a rule's scope, ask the user before "
                     "`nsit replace %s`. Nothing was changed." % rule.id)
    if requires and not rule.scope.commands:
        raise Refuse("nsit: `requires` needs the commands it must come before, and %s has no `commands` scope. "
                     "Ask the user before `nsit replace %s`. Nothing was changed." % (rule.id, rule.id))
    _check_secrets(list(forbid.paths + forbid.commands + requires), root)
    values = {}  # type: Dict[str, object]
    if forbid.paths or forbid.commands:
        values["forbid"] = store.Scope(False, _merged(rule.forbid.paths, forbid.paths),
                                       _merged(rule.forbid.commands, forbid.commands))
    if requires:
        values["requires"] = _merged(rule.requires, requires)
    store.set_fields(root, rule.id, values)  # one write: both are saved, or neither
    _write("nsit: %s now has a breaking action nsit can check. If it was just broken, run `nsit breach %s`." %
           (rule.id, rule.id))
    return 0


def _adopt_line(root: Path, target: str, forbid: store.Scope, requires: Tuple[str, ...],
                commands: Tuple[str, ...]) -> int:
    m = _FILE_LINE.match(target)
    rel, lineno = similar.normalize_rel(m.group(1)), int(m.group(2))  # type: ignore[union-attr]
    if rel is None or not similar.is_instruction(rel) or similar.is_private(root, rel):
        raise Refuse("nsit: that file is not an instruction file nsit may enforce (private instruction files, "
                     "such as CLAUDE.local.md, are never read or enforced). Nothing was changed.")
    line = similar.instruction_line(root, rel, lineno)
    if line is None:
        raise Refuse("nsit: that line doesn't exist; nothing was changed.")
    digest = similar.line_hash(line)
    for r in store.load(root).rules:
        m2 = re.match(r"(.+):\d+ #([0-9a-f]+)\Z", r.source or "")
        if m2 and similar.normalize_rel(m2.group(1)) == rel and m2.group(2) == digest:
            raise Refuse("nsit: %s already enforces that line; nothing was changed." % r.id)
    for rec in enforce._records(env.read_state(root)).values():
        source = rec.get("source") if isinstance(rec, dict) else None
        if isinstance(source, str) and source.startswith("%s:" % rel) and source.endswith(" #" + digest) \
                and rec.get("ended") is not True and rec.get("stale") is not True:
            raise Refuse("nsit: that line is a clear written rule nsit already enforces as %s; nothing was "
                         "changed." % rec.get("rule_id"))
    if requires and not commands:
        raise Refuse("nsit: `requires` needs the commands it must come before, as `command:` lines; nothing was "
                     "changed.")
    lines = similar._read_lines(root.resolve(), rel) or []
    file_scope = similar._file_scope(rel, lines)
    scope = store.Scope(False, file_scope.paths, commands) if commands else file_scope
    title = "Enforces %s:%d" % (rel, lineno)
    _check_secrets([title] + list(forbid.paths + forbid.commands + requires + commands + scope.paths), root)
    head = env.repo_info(root).head
    stored = store.add(root, store.Rule(title=title, scope=scope, forbid=forbid, requires=requires,
                                        by=_git_name(root), date=time.strftime("%Y-%m-%d", time.gmtime()),
                                        commit=head[:12] if head else None,
                                        source="%s:%d #%s" % (rel, lineno, digest)))
    _write("nsit: saved %s, which enforces %s:%d without copying its text. If it was just broken, run "
           "`nsit breach %s`." % (stored.id, rel, lineno, stored.id))
    return 0


def _scope_text(scope: store.Scope) -> str:
    if scope.is_global:
        return "global"
    parts = []
    for word, values in (("keywords", scope.keywords), ("commands", scope.commands), ("paths", scope.paths)):
        if values:
            parts.append("%s %s" % (word, ", ".join(values)))
    return "; ".join(parts) or "none"


def _cmd_list(root: Path, args: Sequence[str]) -> int:
    if args:
        raise Usage("usage: nsit list")
    memory = store.load(root)
    for notice in memory.notices:
        _write(notice)
    others = _others(memory)
    memory = memory._replace(rules=enforce.rescope(root, [r for r in memory.rules if r.id.lower() not in others]))
    written = [r for r in enforce.with_written(root, memory.rules) if r.kind == "written"]
    if not memory.rules and not written:
        _write("nsit: no rules yet.")
        return 0
    if written:
        sources = _withhold(root, [r.source.split(" #", 1)[0] for r in written])
        for r, source in zip(written, sources):
            _write("%s  written rule at %s · enforce %s · forbid %s" % (r.id, source, r.enforce,
                                                                         _scope_text(r.forbid)))
    raw = ["\n".join([r.title, r.why or "", r.by or "", r.until or "", r.source or ""]
                      + list(r.scope.paths + r.scope.commands + r.scope.keywords + r.forbid.paths
                             + r.forbid.commands + r.requires)) for r in memory.rules]
    blocks = [_list_block(r) for r in memory.rules]
    for r, block in zip(memory.rules, _withhold(root, raw, blocks)):
        _write(block if block.startswith(r.id + "  ") else "%s  %s" % (r.id, block))
    return 0


def _list_block(r: store.Rule) -> str:
    meta = [r.kind or "rule", "enforce " + r.enforce, "scope " + _scope_text(r.scope)]
    forbid = _scope_text(r.forbid) if (r.forbid.paths or r.forbid.commands) else ""
    if forbid:
        meta.append("forbid " + forbid)
    if r.requires:
        meta.append("requires " + ", ".join(r.requires))
    if r.until:
        meta.append("until: " + r.until)
    if r.source:
        meta.append("source " + r.source)
    lines = ["%s  %s" % (r.id, _one_line(r.title))]
    if r.why:
        lines.append("    why: " + _one_line(r.why))
    who = [p for p in (r.by, r.date) if p]
    if who:
        lines.append("    by " + " · ".join(who))
    lines.append("    " + " · ".join(meta))
    return "\n".join(lines)


def _cmd_similar(root: Path, args: Sequence[str]) -> int:
    text = _one_line(" ".join(args))
    if not text:
        raise Usage("usage: nsit similar TEXT")
    others = _others(store.load(root))
    found = [c for c in similar.find(root, text, store.Scope(True)) if c.source.lower() not in others]
    if not found:
        _write("nsit: nothing similar found.")
        return 0
    for c, src, text in _safe(root, found):
        _write("%s  %.2f  %s: %s" % (src, c.score, ", ".join(c.labels), text))
    return 0


def main(argv: List[str], stdin: Optional[IO[bytes]] = None) -> int:
    """Run one subcommand. Never raises: an unexpected error prints only its type."""
    try:
        if not argv:
            raise Usage(USAGE)
        for arg in argv:
            try:
                arg.encode("utf-8")
            except UnicodeEncodeError:  # argv bytes that aren't UTF-8 arrive as surrogates
                raise Refuse("nsit: an argument is not valid UTF-8; nothing was changed.")
        cmd, args = argv[0], argv[1:]
        if cmd == "--version" and not args:
            _write("nsit %s" % __version__)
            return 0
        if cmd not in ("add", "replace", "end", "keep", "adopt", "breach", "allow", "list", "similar"):
            raise Usage(USAGE)
        root = env.project_root()
        if cmd == "add":
            return _cmd_add(root, args, stdin)
        if cmd == "replace":
            return _cmd_replace(root, args, stdin)
        if cmd == "end":
            return _cmd_end(root, args)
        if cmd == "keep":
            return _cmd_keep(root, args)
        if cmd == "adopt":
            return _cmd_adopt(root, args, stdin)
        if cmd == "breach":
            return _cmd_breach(root, args)
        if cmd == "allow":
            return _cmd_allow(root, args)
        if cmd == "list":
            return _cmd_list(root, args)
        return _cmd_similar(root, args)
    except Usage as e:
        _write(str(e), err=True)
        return 2
    except Refuse as e:
        _write(str(e), err=True)
        return 1
    except store.Refused as e:
        _write(e.notice, err=True)
        return 1
    except env.Unsafe as e:
        _write(e.notice, err=True)
        return 1
    except Exception as e:  # noqa: BLE001 - the text may hold input; name the type only
        _write("nsit: stopped by an internal error (%s)." % type(e).__name__, err=True)
        return 1
