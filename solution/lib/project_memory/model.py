"""Memory entries: the data model, ids, times and the one rule renderer (design §4)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

KINDS = ("decision", "lesson", "guard", "event")
LIFETIMES = ("permanent", "temporary")
MODES = ("remind", "block")

ID_PREFIXES = ("d", "t", "l", "g", "e")
ID_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
_ID_ATTEMPTS = 1000


@dataclass
class Entry:
    id: str
    title: str
    kind: str
    lifetime: str
    why: str
    by: str
    at: str
    commit: str = "none"
    applies: str = "project"
    requires: str = ""
    until: str = ""
    guard: str = ""
    mode: str = "remind"
    violations: int = 0
    source: str = ""
    verified: str = ""
    ended: str = ""
    replaced_by: str = ""
    extra: dict[str, str] = field(default_factory=dict)


def new_id(prefix: str, taken: set[str]) -> str:
    """A random id such as `d-7kq2` that is not in `taken`.

    Prefixes: `d` permanent decision, `t` temporary entry, `l` lesson, `g` guard, `e` event.
    """
    if prefix not in ID_PREFIXES:
        raise ValueError("unknown id prefix: %r" % prefix)
    for _ in range(_ID_ATTEMPTS):
        token = "".join(ID_ALPHABET[b % len(ID_ALPHABET)] for b in os.urandom(4))
        candidate = prefix + "-" + token
        if candidate not in taken:
            return candidate
    raise RuntimeError("no free id left for prefix %r" % prefix)


def now_iso(now: Optional[datetime] = None) -> str:
    """Local time with offset, to the minute: `2026-12-08T20:20+01:00`."""
    moment = now if now is not None else datetime.now()
    if moment.tzinfo is None:
        moment = moment.astimezone()
    offset = moment.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "-" if minutes < 0 else "+"
    hours, mins = divmod(abs(minutes), 60)
    return "%s%s%02d:%02d" % (moment.strftime("%Y-%m-%dT%H:%M"), sign, hours, mins)


def format_rule(e: Entry) -> str:
    """The one rendering of a rule for Claude: `- <title> — <why> (<by>, <date>) [<id>]`."""
    return "- %s — %s (%s, %s) [%s]" % (e.title, e.why, e.by, e.at[:10], e.id)
