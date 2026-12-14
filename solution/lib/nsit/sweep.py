"""Secret report (T11): scan the memory files for secrets a person or a git merge put
there, and never rewrite them (D6).

The sweep runs at SessionStart, UserPromptSubmit, Stop and after each Bash call
(succeeded or failed), so a secret that a `git merge` or `git pull` brings in is caught
before the next tool call. The other events scan only when a memory file's bytes or a
`.env` file's metadata changed since the last successful scan. Each run walks the project
for .env files (as every secret check does), so a .env created mid-session, in any folder
secrets reads, is caught at the next prompt, Stop, or Bash, Edit or Write call;
SessionStart always scans. PreToolUse never walks: ``split`` stats only the .env files the
last run found and any at the root, so a .env made outside Claude in a subfolder is missed
by a tool call that comes before the next run.

What Claude may see is decided by ``visible``, which fails closed: a rule is shown or
enforced only if its file still has the hash of the last successful scan and the rule
had no hit. A file changed since (a hand edit, a merge, a check that failed, state that
couldn't be saved) shows none of its rules until a scan passes. nsit's own writes check
the text they add, so ``carry`` moves a checked file's hash forward when store writes it.

A hit is reported by file, line and detector (or .env key), never by value. A failed
check is reported as failed, once per session for the same files, and records nothing.
Removal stays explicit: the user edits the file or approves `nsit end`, which keeps only
the ID in history.

State (state.json, key ``sweep``): ``checked_hash_by_path`` (file name -> hash at the
last successful scan), ``secret_ids`` (rule IDs with a hit), ``hit_count``. Session file:
``failed_hash`` (the files a failed check was reported for).
"""
from __future__ import annotations

import bisect
import hashlib
import os
from pathlib import Path
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:
    from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

KEY = "sweep"
MAX_LINES = 10
_FILE_OF_KIND = {"permanent": "permanent.md", "temporary": "temporary.md"}


def _record(state: Dict[str, Any]) -> Dict[str, Any]:
    rec = state.get(KEY)
    return rec if isinstance(rec, dict) else {}


def withheld(root: Path, state: Optional[Dict[str, Any]] = None) -> Set[str]:
    """Lower-case IDs of rules found to hold a secret at the last successful scan."""
    ids = _record(env.read_state(root) if state is None else state).get("secret_ids")
    return {i.lower() for i in ids if isinstance(i, str)} if isinstance(ids, list) else set()


HELD = "(text held back until nsit's secret check runs)"


def split(root: Path, rules: Sequence[Any], state: Optional[Dict[str, Any]] = None,
          hashes: Optional[Dict[str, str]] = None) -> Tuple[List[Any], List[Any]]:
    """(shown, held): shown are the rules Claude may see; held are rules from a memory
    file changed since its last successful scan, not known to hold a secret, whose text
    nobody has checked yet. Rules with a hit are in neither. Derived kinds are shown.
    hashes: Memory.hashes of the load the rules came from; without it the files are
    read again, which a file changed back in between could fool."""
    from . import store
    state = env.read_state(root) if state is None else state
    rec = _record(state)
    checked = rec.get("checked_hash_by_path")
    checked = checked if isinstance(checked, dict) else {}
    secret = withheld(root, state)
    current = _hashes(root, store.ACTIVE) if hashes is None else hashes
    ok = {name for name in store.ACTIVE if name in checked and checked[name] == current.get(name)}
    known = rec.get("env_paths")
    paths = [p for p in known if isinstance(p, str)] if isinstance(known, list) else []
    if ok and rec.get("env_hash") != _env_hash(root, paths):
        ok = set()  # a .env file changed since the last scan: any rule may now hold one of its values
    shown, held = [], []
    for r in rules:
        if r.id.lower() in secret:
            continue
        (shown if r.kind not in _FILE_OF_KIND or _FILE_OF_KIND[r.kind] in ok else held).append(r)
    return shown, held


def visible(root: Path, rules: Sequence[Any], state: Optional[Dict[str, Any]] = None,
            hashes: Optional[Dict[str, str]] = None) -> List[Any]:
    """The rules Claude may see: none with a hit, and none from a memory file that changed
    since its last successful scan."""
    return split(root, rules, state, hashes)[0]


def redact(rule: Any) -> Any:
    """A held rule that can still be enforced: deny and pause reasons name its ID only."""
    return rule._replace(title=HELD, why=None, until=None)


def carry(state: Dict[str, Any], steps: Sequence[Dict[str, Any]]) -> None:
    """Called by store when its write is done: a file whose hash before the write was the
    checked one gets the new hash, since store checked all the text it added."""
    checked = _record(state).get("checked_hash_by_path")
    if not isinstance(checked, dict):
        return
    for step in steps:
        name, before, after = step.get("target_path"), step.get("before_hash"), step.get("after_hash")
        if isinstance(name, str) and isinstance(after, str) and checked.get(name) == before:
            checked[name] = after


def _read(root: Path, names: Sequence[str]) -> Optional[Dict[str, bytes]]:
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
    for name in names:
        try:
            data = store._read(mdir / name, "%s/%s" % (store.MEMORY_REL, name))
        except env.Unsafe:
            continue
        if data is not None:
            raw[name] = data
    return raw


def _hashes(root: Path, names: Sequence[str]) -> Dict[str, str]:
    from . import store
    return {n: store._hash(data) for n, data in (_read(root, names) or {}).items()}


def _env_paths(root: Path) -> List[str]:
    """Every .env file secrets reads, relative to root."""
    from . import secrets
    try:
        return sorted(os.path.relpath(p, str(root)) for p in secrets._env_files(root))
    except OSError:
        return []


def _env_hash(root: Path, paths: Sequence[str]) -> str:
    """A fingerprint of the .env files, from metadata only (never values): the known
    paths and any .env file at the root, by size, mtime and inode."""
    from . import secrets
    names = set(paths)
    try:
        with os.scandir(str(root)) as entries:
            for e in entries:
                if ((e.name == ".env" or e.name.startswith(".env.")) and not e.name.endswith(secrets.ENV_SKIP_SUFFIXES)
                        and not e.is_symlink()):
                    names.add(e.name)
    except OSError:
        pass
    meta = []
    for rel in sorted(names):
        try:
            st = os.lstat(os.path.join(str(root), rel))
            meta.append((rel, st.st_size, st.st_mtime_ns, st.st_ino))
        except OSError:
            meta.append((rel, None, None, None))
    return "sha256:" + hashlib.sha256(repr(meta).encode("utf-8", "surrogateescape")).hexdigest()


def _scan(root: Path, raw: Dict[str, bytes]) -> Tuple[List[Tuple[str, int, str, Optional[str]]], Set[str]]:
    """(file, line, detector, rule ID or None) for each hit, and the duplicated IDs
    (lower case). Raises if the check fails."""
    from . import deliver, secrets, store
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
    # each rule as delivery prints it, with wrapped lines joined: a value can span them
    found = {rid for _n, _l, _r, rid in hits if rid}
    shown, where = [], []  # type: List[str], List[Tuple[int, str, int, str]]
    pos = 0
    for name in store.ACTIVE:
        for rid, b in view.blocks.get(name, []):
            if rid in found:
                continue
            line = deliver._line(store._to_rule(b, rid, name))
            where.append((pos, name, (view.text[name] or "").count("\n", 0, b.start) + 1, rid))
            shown.append(line)
            pos += len(line) + 1
    starts = [w[0] for w in where]
    for hit in secrets.find("\n".join(shown), root) if shown else []:
        _pos, name, line, rid = where[bisect.bisect_right(starts, hit.start) - 1]
        if rid not in found:
            found.add(rid)
            hits.append((name, line, hit.reason, rid))
    return hits, set(view.duplicates)


def _report(hits: List[Tuple[str, int, str, Optional[str]]], saved: bool, duplicates: Set[str]) -> str:
    from . import store
    lines = []
    for name, line, reason, rid in hits[:MAX_LINES]:
        where = "`%s/%s:%d`: %s" % (store.MEMORY_REL, name, line, reason)
        lines.append("- " + where + (" (rule %s)" % rid if rid else ""))
    if len(hits) > MAX_LINES:
        lines.append("- %d more" % (len(hits) - MAX_LINES))
    ids = sorted({rid for _n, _l, _r, rid in hits if rid})
    text = ("nsit: the project memory files hold what looks like a secret:\n%s\n" % "\n".join(lines))
    if not saved:
        text += "nsit could not save this check, so it shows no rule from these files until one is saved. "
    elif ids:
        text += "nsit no longer shows or enforces %s. " % ", ".join(ids)
    can_end = [i for i in ids if i.lower() not in duplicates]  # store refuses to end a duplicated ID
    end = (" or approve `nsit end %s` (history then keeps only the ID)" % can_end[0]) if len(can_end) == 1 else \
        (" or approve `nsit end` for %s (history then keeps only the ID)" % ", ".join(can_end) if can_end else "")
    return text + ("nsit never rewrites these files: remove the secret by editing the file%s, and rotate it "
                   "if it is real. Don't repeat the value." % end)


FAILED = ("nsit: the secret check of the project memory files failed (is a `.env` file unreadable?). Until it "
          "passes, nsit shows and enforces no rule from a memory file changed since the last check; it tries "
          "again after each command and at each prompt.")


def _failed(root: Path, session: Optional[str], hashes: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """The failure notice, once per session for the same files."""
    digest = hashlib.sha256(repr(sorted(hashes.items())).encode("utf-8")).hexdigest()
    if session is not None:
        box = []  # type: List[bool]

        def fn(state: Dict[str, Any]) -> None:
            rec = _record(state)
            box.append(rec.get("failed_hash") != digest)
            rec["failed_hash"] = digest
            state[KEY] = rec
        try:
            env.update_state(root, fn, session=session)
        except (env.Unsafe, ValueError, OSError, RuntimeError):
            box = [True]
        if not box[0]:
            return None
    return {"notice": FAILED, "context": FAILED}


def _run(payload: Dict[str, Any], root: Path, start: bool) -> Optional[Dict[str, Any]]:
    from . import store
    raw = _read(root, store.FILES)
    if raw is None:
        return None
    hashes = {n: store._hash(data) for n, data in raw.items()}
    rec = _record(env.read_state(root))
    paths = _env_paths(root)
    env_hash = _env_hash(root, paths)
    if not start and rec.get("checked_hash_by_path") == hashes and rec.get("env_hash") == env_hash:
        return None  # nothing changed: neither the memory files nor the .env files
    try:
        hits, duplicates = _scan(root, raw)
    except Exception:  # noqa: BLE001 - a failed check is reported, never taken as clean
        sid = payload.get("session_id")
        return _failed(root, sid if isinstance(sid, str) and env._SESSION_ID.match(sid) else None, hashes)
    ids = sorted({rid for _n, _l, _r, rid in hits if rid})

    def change(state: Dict[str, Any]) -> Dict[str, Any]:
        state[KEY] = {"checked_hash_by_path": hashes, "secret_ids": ids, "hit_count": len(hits),
                      "env_hash": env_hash, "env_paths": paths}
        return state
    try:
        env.update_state(root, change)
        saved = True
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        saved = False  # nothing saved: visible() shows none of these rules, and the next run scans again
    if not hits:
        return None
    text = _report(hits, saved, duplicates)
    return {"notice": text, "context": text}


def on_session_start(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    return _run(payload, root, start=True)


def on_prompt(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    return _run(payload, root, start=False)


def on_post_tool(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    return _run(payload, root, start=False)  # Bash, or an Edit or Write that may touch .env


def on_failure(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    return _run(payload, root, start=False)


def on_stop(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    return _run(payload, root, start=False)
