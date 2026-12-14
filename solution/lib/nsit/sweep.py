"""Secret report (T11): scan the memory files for secrets a person or a git merge put
there, at SessionStart and Stop, and never rewrite them (D6).

A file is scanned when its bytes differ from the last successful scan. A hit is
reported by file, line and detector (or .env key), never by value; the rule it sits in
is withheld: deliver and enforce skip it, so its text reaches neither context nor deny
reasons. A failed check is reported as failed, and nothing is recorded, so the next
run scans again. Removal stays explicit: the user edits the file or approves
`nsit end`, which keeps only the ID in history.

State (state.json, key ``sweep``): ``checked_hash_by_path`` (file name -> hash at the
last successful scan), ``secret_ids`` (withheld rule IDs), ``hit_count``.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:
    from typing import Any, Dict, List, Optional, Set, Tuple

KEY = "sweep"
MAX_LINES = 10


def withheld(root: Path, state: Optional[Dict[str, Any]] = None) -> Set[str]:
    """Lower-case IDs of rules found to hold a secret at the last successful scan."""
    if state is None:
        state = env.read_state(root)
    rec = state.get(KEY)
    ids = rec.get("secret_ids") if isinstance(rec, dict) else None
    return {i.lower() for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()


def _read(root: Path) -> Optional[Dict[str, bytes]]:
    """The memory files that exist and are safe to read, by name; None without a memory
    folder. A symlinked or unreadable file is skipped, as store.load skips it (and
    reports it), so the others are still scanned."""
    from . import store
    try:
        mdir = store._memory_dir(root)
    except env.Unsafe:
        return None
    if mdir is None:
        return None
    raw = {}  # type: Dict[str, bytes]
    for name in store.FILES:
        try:
            data = store._read(mdir / name, "%s/%s" % (store.MEMORY_REL, name))
        except env.Unsafe:
            continue
        if data is not None:
            raw[name] = data
    return raw


def _scan(root: Path, raw: Dict[str, bytes]) -> List[Tuple[str, int, str, Optional[str]]]:
    """(file, line, detector, rule ID or None) for each hit. Raises if the check fails."""
    from . import secrets, store
    view = store._View({n: raw.get(n) for n in store.FILES})
    hits = []
    for name in store.FILES:
        text = view.text[name]
        if not text:
            continue
        blocks = view.blocks.get(name, [])
        for hit in secrets.find(text, root):
            rid = next((r for r, b in blocks if b.start <= hit.start < b.end), None)
            hits.append((name, text.count("\n", 0, hit.start) + 1, hit.reason,
                         rid if name in store.ACTIVE else None))
    return hits


def _report(hits: List[Tuple[str, int, str, Optional[str]]], saved: bool) -> str:
    from . import store
    lines = []
    for name, line, reason, rid in hits[:MAX_LINES]:
        where = "`%s/%s:%d`: %s" % (store.MEMORY_REL, name, line, reason)
        lines.append("- " + where + (" (rule %s)" % rid if rid else ""))
    if len(hits) > MAX_LINES:
        lines.append("- %d more" % (len(hits) - MAX_LINES))
    ids = sorted({rid for _n, _l, _r, rid in hits if rid})
    text = ("nsit: the project memory files hold what looks like a secret:\n%s\n" % "\n".join(lines))
    if ids and saved:
        text += "nsit no longer shows or enforces %s. " % ", ".join(ids)
    elif ids:
        text += "nsit could not save this, so it may still show %s: don't quote it. " % ", ".join(ids)
    end = (" or approve `nsit end %s` (history then keeps only the ID)" % ids[0]) if len(ids) == 1 else \
        (" or approve `nsit end` for each rule (history then keeps only the ID)" if ids else "")
    return text + ("nsit never rewrites these files: remove the secret by editing the file%s, and rotate it "
                   "if it is real. Don't repeat the value." % end)


FAILED = ("nsit: the secret check of the project memory files failed, so they are not marked as checked; "
          "it runs again at the next session start or stop.")


def _run(payload: Dict[str, Any], root: Path, start: bool) -> Optional[Dict[str, Any]]:
    from . import store
    raw = _read(root)
    if raw is None:
        return None
    hashes = {n: store._hash(data)[len("sha256:"):] for n, data in raw.items()}
    rec = env.read_state(root).get(KEY)
    rec = rec if isinstance(rec, dict) else {}
    if rec.get("checked_hash_by_path") == hashes and not (start and rec.get("hit_count")):
        return None
    try:
        hits = _scan(root, raw)
    except Exception:  # noqa: BLE001 - a failed check is reported, never taken as clean
        return {"notice": FAILED, "context": FAILED}
    ids = sorted({rid for _n, _l, _r, rid in hits if rid})

    def change(state: Dict[str, Any]) -> Dict[str, Any]:
        state[KEY] = {"checked_hash_by_path": hashes, "secret_ids": ids, "hit_count": len(hits)}
        return state
    try:
        env.update_state(root, change)
        saved = True
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        saved = False  # nothing saved: the next run scans again
    if not hits:
        return None
    text = _report(hits, saved)
    return {"notice": text, "context": text}


def on_session_start(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    return _run(payload, root, start=True)


def on_stop(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    return _run(payload, root, start=False)
