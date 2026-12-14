"""Temporary rules: decide from git and the disk whether a rule's ``until:`` condition
holds, end the rule with its evidence, and clean up a session at its end.

Kinds of ``until:``
  merged <branch-glob> [-> <target>] [(<target> at <commit>)]
  exists <path> | missing <path> | date YYYY-MM-DD | session <id> | manual

Evidence is commit IDs and ancestry only, never commit or author dates. When it is
unclear, the rule stays. ``merged`` expires only when the latest tip of every matching
branch (current, or last seen if deleted) is in the target, and each tip's merge is
proven to come after the rule: a merge commit after the rule's recorded target commit
has the tip in a later parent's history but not in its first parent's, or an earlier
check saw the tip, or an ancestor of it, outside the target.

state.json keeps, per rule, under ``expiry.obs_by_rule``: the target's commits when the
rule was first observed, each matching branch's last tip, the last tip seen outside the
target, and the evidence hash ``nsit keep`` silenced. Each session file keeps the IDs
whose partial-evidence notice it showed. Commit IDs, branch names, IDs and hashes only.
"""
from __future__ import annotations

import os
import re
import time
from collections import namedtuple
from pathlib import Path
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:  # store and globs load only where used
    from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

Outcome = namedtuple("Outcome", "status evidence")
Outcome.__doc__ = ("status: active (the condition clearly doesn't hold), expired, or unclear. evidence: why it "
                   "expired; for unclear, the partial evidence worth a notice, or None.")
ACTIVE, EXPIRED, UNCLEAR = "active", "expired", "unclear"

SESSION_VAR = "NSIT_SESSION_ID"   # exported at SessionStart, so `nsit add` can tie a rule to its session
KEY = "expiry"
OBS = "obs_by_rule"
TIPS = "tip_commit_by_branch"
OUTSIDE = "outside_commit_by_branch"
TARGETS = "target_commits"
KEPT = "kept_hash"
NOTICED = "noticed_ids"
BY = "nsit"
MAX_BRANCHES = 50                 # matching branches looked at, and remembered, per rule
MAX_WALK = 5000                   # commits after the rule walked to find the merge
BUDGET = 3.0                      # seconds of git work one check may start, so a hook stays quick
START_BUDGET = 1500               # characters of SessionStart context (limit 8000; deliver uses 6000)
BUDGET_OTHER = 800                # in PostToolUse (limit 4000; deliver uses 3000)
GIT_MOVES = frozenset("merge pull fetch push checkout switch rebase reset commit".split())
_GIT_OPTS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})
_FULL = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_ABBREV = re.compile(r"[0-9a-f]{4,64}\Z")
_MERGED = re.compile(r"merged\s+(\S+?)(?:\s*->\s*(\S+?))?(?:\s*\(\s*(\S+)\s+at\s+([0-9a-fA-F]{4,64})\s*\))?\s*\Z",
                     re.I)
_PATH = re.compile(r"(exists|missing)\s+(.+?)\s*\Z", re.I | re.S)
_DATE = re.compile(r"date\s+(\d{4}-\d{2}-\d{2})\s*\Z", re.I)
_SESSION = re.compile(r"session(?:\s+(\S+))?\s*\Z", re.I)
_REASON = re.compile(r"[a-z_]{1,40}\Z")


# ---------------------------------------------------------------- the until line

def parse_until(text: Optional[str]) -> Optional[Tuple[str, ...]]:
    """(kind, ...) from an until line, or None if it isn't one nsit understands:
    ("merged", glob, target or None, recorded target name or None, commit or None),
    ("exists" | "missing", path), ("date", YYYY-MM-DD), ("session", id or None), ("manual",)."""
    if not isinstance(text, str):
        return None
    m = _PATH.match(text.strip())
    if m:  # a path keeps its spaces
        return (m.group(1).lower(), m.group(2).strip().strip("`'\""))
    text = " ".join(text.replace("`", " ").split())
    m = _MERGED.match(text)
    if m:
        return ("merged", m.group(1), m.group(2), m.group(3), m.group(4).lower() if m.group(4) else None)
    m = _DATE.match(text)
    if m:
        return ("date", m.group(1))
    m = _SESSION.match(text)
    if m:
        return ("session", m.group(1))
    if text.lower() == "manual":
        return ("manual",)
    return None


def applies(rule: Any, session: Optional[str]) -> bool:
    """False for a `session` rule of another session: it applies only in its own."""
    parsed = parse_until(rule.until) if rule.until else None
    return not (parsed and parsed[0] == "session" and parsed[1] and parsed[1] != session)


# ---------------------------------------------------------------- git

def _refs(root: Path) -> Optional[List[Tuple[str, str, str]]]:
    """(commit, symref target, ref name) for local and remote-tracking branches."""
    out = env.run_git(root, "for-each-ref", "--format=%(objectname)%00%(symref)%00%(refname)",
                      "refs/heads", "refs/remotes")
    if out is None:
        return None
    rows = []
    for line in out.split("\n"):
        parts = line.split("\0")
        if len(parts) == 3 and _FULL.match(parts[0]):
            rows.append((parts[0], parts[1], parts[2]))
    return rows


def _default_target(rows: Sequence[Tuple[str, str, str]]) -> Optional[str]:
    """origin/HEAD's branch, else main, else master."""
    names = {name for _c, _s, name in rows}
    for _c, sym, name in rows:
        if name == "refs/remotes/origin/HEAD" and sym.startswith("refs/remotes/origin/"):
            return sym[len("refs/remotes/origin/"):]
    for cand in ("main", "master"):
        if "refs/heads/" + cand in names or "refs/remotes/origin/" + cand in names:
            return cand
    return None


def _target_names(target: str) -> List[str]:
    """The target's local branch and its remote-tracking branch (origin)."""
    names = ["refs/heads/" + target, "refs/remotes/origin/" + target]
    if "/" in target:
        names.append("refs/remotes/" + target)
    return names


def _target_commits(rows: Sequence[Tuple[str, str, str]], target: str) -> List[str]:
    by_name = {name: commit for commit, sym, name in rows if not sym}
    out = []  # type: List[str]
    for name in _target_names(target):
        commit = by_name.get(name)
        if commit and commit not in out:
            out.append(commit)
    return out


def _branches(rows: Sequence[Tuple[str, str, str]], glob: str, target: str) -> Dict[str, str]:
    """Matching local and origin branches (not the target), as {short name: tip}."""
    from . import globs
    skip = set(_target_names(target))
    found = {}  # type: Dict[str, str]
    for commit, sym, name in rows:
        if sym or name in skip:
            continue
        if name.startswith("refs/heads/"):
            short = branch = name[len("refs/heads/"):]
        elif name.startswith("refs/remotes/origin/"):
            branch = name[len("refs/remotes/origin/"):]
            short = "origin/" + branch
        else:
            continue
        if branch == "HEAD" or not env._is_branch(short):
            continue
        if globs.match_path(glob, branch, fold=False):
            found[short] = commit
            if len(found) >= MAX_BRANCHES:
                break
    return found


def _in(root: Path, commit: str, tops: Sequence[str]) -> Optional[bool]:
    """Whether commit is one of tops or in their history; None if git can't tell."""
    out = env.run_git(root, "rev-list", "--max-count=1", commit, "--not", *tops, "--")
    return None if out is None else not out.strip()


def _exists(root: Path, commit: str) -> Optional[bool]:
    """Whether the commit object is still there (a deleted branch's tip may be pruned)."""
    if env.run_git(root, "cat-file", "-e", commit + "^{commit}") is not None:
        return True
    return False if env.run_git(root, "rev-parse", "--git-dir") is not None else None


def _resolve(root: Path, commit: Optional[str]) -> Optional[str]:
    if not commit or not _ABBREV.match(commit):
        return None
    out = env.run_git(root, "rev-parse", "-q", "--verify", commit + "^{commit}")
    full = out.strip() if out else ""
    return full if _FULL.match(full) else None


def _merging(root: Path) -> bool:
    out = env.run_git(root, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    return bool(out and out.strip())


def _walk(root: Path, tops: Sequence[str], bottoms: Sequence[str]) -> Optional[List[Tuple[str, List[str]]]]:
    """Commits in tops' history but not bottoms', children before parents, with their
    parents; None if git fails or there are too many."""
    out = env.run_git(root, "rev-list", "--topo-order", "--parents", "--max-count=%d" % (MAX_WALK + 1),
                      *tops, "--not", *bottoms, "--")
    if out is None:
        return None
    rows = []
    for line in out.split("\n"):
        ids = line.split()
        if ids and all(_FULL.match(i) for i in ids):
            rows.append((ids[0], ids[1:]))
    return rows if len(rows) <= MAX_WALK else None


def _merge_for(walk: Sequence[Tuple[str, List[str]]], tip: str) -> Optional[str]:
    """The oldest merge in walk that has tip in a later parent's history but not in its
    first parent's. Parents outside walk are in the bottoms' history, so without tip."""
    reach = set()  # type: Set[str]
    found = None
    for commit, parents in reversed(walk):  # parents first
        if commit == tip or any(p in reach for p in parents):
            reach.add(commit)
        if found is None and len(parents) > 1 and parents[0] not in reach \
                and any(p in reach for p in parents[1:]):
            found = commit
    return found


class _Git:
    """What one check reads from git once for all its rules, and its time budget: past
    the deadline, a rule is unclear (kept) and the next check tries again."""

    def __init__(self, root: Path, deadline: Optional[float] = None) -> None:
        self.root = root
        self.deadline = deadline
        self._rows = None  # type: Optional[List[Tuple[str, str, str]]]
        self._read = False
        self._merge = None  # type: Optional[bool]
        self._merged = {}  # type: Dict[str, Optional[Set[str]]]
        self._in = {}  # type: Dict[Tuple[str, Tuple[str, ...]], Optional[bool]]
        self._resolved = {}  # type: Dict[str, Optional[str]]
        self._walks = {}  # type: Dict[Tuple[Tuple[str, ...], Tuple[str, ...]], Any]

    def late(self) -> bool:
        return self.deadline is not None and time.monotonic() > self.deadline

    def rows(self) -> Optional[List[Tuple[str, str, str]]]:
        if not self._read:
            self._rows, self._read = _refs(self.root), True
        return self._rows

    def merging(self) -> bool:
        if self._merge is None:
            self._merge = _merging(self.root)
        return self._merge

    def _merged_into(self, top: str) -> Optional[Set[str]]:
        """Tips of every branch reachable from top: one for-each-ref per target commit
        answers "is this branch in the target?" for all branches of all rules."""
        if top not in self._merged:
            out = env.run_git(self.root, "for-each-ref", "--merged=" + top, "--format=%(objectname)",
                              "refs/heads", "refs/remotes")
            self._merged[top] = None if out is None else {c for c in out.split() if _FULL.match(c)}
        return self._merged[top]

    def contains(self, commit: str, tops: Sequence[str], is_tip: bool) -> Optional[bool]:
        """Whether commit is in tops' history. is_tip: commit is a current branch tip,
        so the for-each-ref lists answer it; else (and if they fail) one rev-list."""
        if is_tip:
            sets = [self._merged_into(t) for t in tops]
            if all(x is not None for x in sets):
                return any(commit in x for x in sets)  # type: ignore[operator]
        key = (commit, tuple(tops))
        if key not in self._in:
            self._in[key] = _in(self.root, commit, tops)
        return self._in[key]

    def resolve(self, commit: str) -> Optional[str]:
        if commit not in self._resolved:
            self._resolved[commit] = _resolve(self.root, commit)
        return self._resolved[commit]

    def walk(self, tops: Sequence[str], bottoms: Sequence[str]) -> Optional[List[Tuple[str, List[str]]]]:
        key = (tuple(tops), tuple(bottoms))
        if key not in self._walks:
            self._walks[key] = _walk(self.root, tops, bottoms)
        return self._walks[key]


# ---------------------------------------------------------------- observations

def _obs(state: Dict[str, Any], rid: str) -> Dict[str, Any]:
    """This rule's observation record inside state (created, and repaired, in place)."""
    rec = state.get(KEY)
    if not isinstance(rec, dict):
        rec = state[KEY] = {}
    by = rec.get(OBS)
    if not isinstance(by, dict):
        by = rec[OBS] = {}
    obs = by.get(rid)
    if not isinstance(obs, dict):
        obs = by[rid] = {}
    return obs


def _obs_of(state: Any, rid: str) -> Dict[str, Any]:
    """This rule's observation record, read only: {} if missing or damaged."""
    rec = state.get(KEY) if isinstance(state, dict) else None
    by = rec.get(OBS) if isinstance(rec, dict) else None
    obs = by.get(rid) if isinstance(by, dict) else None
    return obs if isinstance(obs, dict) else {}


def _commit_map(value: Any) -> Dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and env._is_branch(k)
            and isinstance(v, str) and _FULL.match(v)}


def _commits(value: Any) -> List[str]:
    return [v for v in value if isinstance(v, str) and _FULL.match(v)] if isinstance(value, list) else []


def _short(commit: str) -> str:
    return commit[:12]


def _names(names: Sequence[str]) -> str:
    """Branch names for text: bytes that aren't UTF-8 show as U+FFFD."""
    return ", ".join("`%s`" % n.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
                     for n in sorted(names))


def _base(name: str) -> str:
    return name[len("origin/"):] if name.startswith("origin/") else name


def _merged(git: _Git, rid: str, glob: str, target: Optional[str], recorded_name: Optional[str],
            recorded: Optional[str], state: Dict[str, Any]) -> Outcome:
    root = git.root
    if git.late():
        return Outcome(UNCLEAR, None)
    rows = git.rows()
    if rows is None or git.late() or git.merging():
        return Outcome(UNCLEAR, None)
    target = target or _default_target(rows)
    tops = _target_commits(rows, target) if target else []
    if not tops:
        return Outcome(UNCLEAR, None)
    old = _obs_of(state, rid)
    seen = _commit_map(old.get(TIPS))
    outside = _commit_map(old.get(OUTSIDE))
    bottoms = _commits(old.get(TARGETS))
    current = _branches(rows, glob, target)
    tips = dict(seen)
    tips.update(current)
    deleted = sorted(n for n in seen if n not in current)
    inside = {}  # type: Dict[str, bool]
    pruned = set()  # type: Set[str]
    for tip in sorted(set(tips.values())):
        if git.late():
            return Outcome(UNCLEAR, None)
        result = git.contains(tip, tops, is_tip=any(tips[n] == tip for n in current))
        if result is None and not any(tips[n] == tip for n in current) and _exists(root, tip) is False:
            # a deleted branch's tip that may be pruned, or git failing: not merged as far as
            # this check can tell, but never recorded as seen outside, which would prove a merge
            result = False
            pruned.add(tip)
        if result is None:
            return Outcome(UNCLEAR, None)
        inside[tip] = result
    # record what this check saw
    obs = _obs(state, rid)
    if not bottoms:
        obs[TARGETS] = list(tops)
    if tips:
        keep = sorted(tips, key=lambda n: (n not in current, n))[:MAX_BRANCHES]
        obs[TIPS] = {n: tips[n] for n in keep}
        new_outside = dict(outside)
        new_outside.update({n: tips[n] for n in keep if not inside[tips[n]] and tips[n] not in pruned})
        obs[OUTSIDE] = {n: c for n, c in new_outside.items() if n in obs[TIPS]}
    if not tips:
        return Outcome(UNCLEAR, None)
    out_now = sorted(n for n, c in tips.items() if not inside[c])
    if out_now:
        gone = [n for n in out_now if n in deleted]
        if gone:
            return Outcome(UNCLEAR, "branch %s was deleted, and its last tip %s is not in `%s` (a squash merge, "
                                    "or abandoned work)" % (_names(gone), _short(tips[gone[0]]), target))
        return Outcome(ACTIVE, None)
    # every tip is in the target: prove each branch's merge came after the rule
    recorded_full = git.resolve(recorded) if recorded and recorded_name == target else None
    bottoms = list(dict.fromkeys(([recorded_full] if recorded_full else []) + bottoms))
    if git.late():
        return Outcome(UNCLEAR, None)
    walk = git.walk(tops, bottoms) if bottoms else None
    merges = {}  # type: Dict[str, Optional[str]]
    proofs = []
    unproven = []
    for name in sorted(tips):
        tip = tips[name]
        if tip not in merges:
            merges[tip] = _merge_for(walk, tip) if walk else None
        if merges[tip]:
            proofs.append("%s at %s is in `%s` through merge %s" % (_names([name]), _short(tip), target,
                                                                      _short(merges[tip])))
            continue
        own = sorted({c for n, c in outside.items() if _base(n) == _base(name)})
        if own and git.late():
            return Outcome(UNCLEAR, None)  # out of time: no notice that may be wrong
        seen_out = next((c for c in own if git.contains(c, [tip], is_tip=False)), None)
        if seen_out:
            proofs.append("%s at %s is in `%s`, and was seen outside it at %s" % (
                _names([name]), _short(tip), target, _short(seen_out)))
            continue
        unproven.append(name)
    if not unproven:
        return Outcome(EXPIRED, "; ".join(proofs))
    name = unproven[0]
    return Outcome(UNCLEAR, "%s%s at %s is in `%s`, but nothing proves it was merged after the rule (a "
                            "fast-forward nsit never saw, or a branch with no commits of its own)" % (
                                _names([name]), " (deleted)" if name in deleted else "", _short(tips[name]),
                                target))


def _rel(text: str) -> Optional[str]:
    path = text.strip().strip("`'\"")
    while path.startswith("./"):
        path = path[2:]
    path = path.rstrip("/")
    if not path or path.startswith(("/", "~")) or any(s == ".." for s in path.split("/")) \
            or re.search(r"[\x00-\x1f\x7f]", path):
        return None
    return path


def _in_some_repo(root: Path) -> bool:
    """A .git in root or above: git's answer is needed, so a failed git call is unclear."""
    for folder in (root, *root.parents):
        if os.path.lexists(str(folder / ".git")):
            return True
    return False


def _path(root: Path, kind: str, text: str) -> Outcome:
    rel = _rel(text)
    if rel is None:
        return Outcome(UNCLEAR, None)
    on_disk = os.path.lexists(os.path.join(str(root), rel))
    top = env.run_git(root, "rev-parse", "--is-inside-work-tree")
    in_repo = top is not None and top.strip() == "true"
    if not in_repo and (top is not None or _in_some_repo(root)):
        return Outcome(UNCLEAR, None)  # git failed, or root is inside .git
    if in_repo:
        out = env.run_git(root, "ls-files", "-z", "--cached", "--", ":(literal)" + rel)
        if out is None:
            return Outcome(UNCLEAR, None)
        indexed = bool(out)
        where = "on disk and in git's index"
    else:
        indexed = on_disk
        where = "on disk"
    if on_disk != indexed:
        return Outcome(UNCLEAR, None)  # untracked, or deleted but not staged
    if kind == "exists":
        return Outcome(EXPIRED, "`%s` exists %s" % (rel, where)) if on_disk else Outcome(ACTIVE, None)
    return Outcome(EXPIRED, "`%s` is gone from %s" % (rel, "disk and git's index" if in_repo else "disk")) \
        if not on_disk else Outcome(ACTIVE, None)


def _session_ended(root: Path, sid: str) -> Optional[bool]:
    try:
        sd = env._state_dir(root, create=False)
    except env.Unsafe:
        return None
    if sd is None:
        return None
    return not os.path.lexists(str(sd / env._state_name(sid)))


def evaluate(root: Path, rule: Any, state: Dict[str, Any], now: Optional[float] = None,
             session: Optional[str] = None, git: Optional[_Git] = None) -> Outcome:
    """Whether rule's until condition holds. Records what a merged check saw in state
    (in place, under ``expiry.obs_by_rule``); the caller saves it. session: the current
    session's ID; now: the time, for dates; git: shared by one check's rules."""
    parsed = parse_until(rule.until)
    if parsed is None:
        return Outcome(UNCLEAR, None)
    kind = parsed[0]
    if kind == "manual":
        return Outcome(ACTIVE, None)
    if kind == "date":
        try:
            time.strptime(parsed[1], "%Y-%m-%d")
        except ValueError:
            return Outcome(UNCLEAR, None)
        today = time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))
        if today > parsed[1]:
            return Outcome(EXPIRED, "the date %s has passed (today is %s)" % (parsed[1], today))
        return Outcome(ACTIVE, None)
    if kind == "session":
        sid = parsed[1]
        if not sid or not env._SESSION_ID.match(sid):
            return Outcome(UNCLEAR, None)
        if sid == session:
            return Outcome(ACTIVE, None)
        ended = _session_ended(Path(root), sid)
        if ended:
            return Outcome(EXPIRED, "session %s has ended" % sid)
        return Outcome(ACTIVE if ended is False else UNCLEAR, None)
    if kind in ("exists", "missing"):
        if git is not None and git.late():
            return Outcome(UNCLEAR, None)
        return _path(Path(root), kind, parsed[1])
    _k, glob, target, recorded_name, recorded = parsed
    return _merged(git or _Git(Path(root)), rule.id, glob, target, recorded_name, recorded, state)


def _evidence_hash(evidence: str) -> str:
    import hashlib
    return hashlib.sha256(evidence.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _save(root: Path, ours: Dict[str, Dict[str, Any]], ended: Sequence[str] = ()) -> None:
    """Merge this check's observations into state.json, and forget ended rules. A branch
    name that holds a secret, or can't be checked, is not kept."""
    if not ours and not ended:
        return
    ours = _without_secret_branches(root, ours)

    def fn(state: Dict[str, Any]) -> Dict[str, Any]:
        rec = state.get(KEY) if isinstance(state.get(KEY), dict) else {}
        by = rec.get(OBS) if isinstance(rec.get(OBS), dict) else {}
        for rid, mine in ours.items():
            theirs = by.get(rid) if isinstance(by.get(rid), dict) else {}
            merged = dict(theirs)
            for key in (TIPS, OUTSIDE):
                values = _commit_map(theirs.get(key))
                values.update(_commit_map(mine.get(key)))
                if values:
                    merged[key] = dict(sorted(values.items())[:MAX_BRANCHES])
            if not _commits(theirs.get(TARGETS)) and _commits(mine.get(TARGETS)):
                merged[TARGETS] = _commits(mine.get(TARGETS))
            if isinstance(mine.get(KEPT), str):
                merged[KEPT] = mine[KEPT]
            if merged:
                by[rid] = merged
        for rid in ended:
            by.pop(rid, None)
        if by:
            rec[OBS] = by
        else:
            rec.pop(OBS, None)
        if rec:
            state[KEY] = rec
        else:
            state.pop(KEY, None)
        return state
    try:
        env.update_state(root, fn)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        pass  # observations are best effort: the next check looks again


def _without_secret_branches(root: Path, ours: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    from . import secrets
    names = sorted({n for mine in ours.values() for key in (TIPS, OUTSIDE) for n in _commit_map(mine.get(key))})
    if not names or secrets.check(names, root).status == secrets.CLEAN:
        return ours
    bad = {n for n in names if secrets.check([n], root).status != secrets.CLEAN}
    out = {}  # type: Dict[str, Dict[str, Any]]
    for rid, mine in ours.items():
        mine = dict(mine)
        for key in (TIPS, OUTSIDE):
            if isinstance(mine.get(key), dict):
                mine[key] = {n: c for n, c in mine[key].items() if n not in bad}
        out[rid] = mine
    return out


def _kept(state: Dict[str, Any], rid: str, evidence: str) -> bool:
    return _obs_of(state, rid).get(KEPT) == _evidence_hash(evidence)


def _end(root: Path, rule: Any, evidence: str) -> bool:
    from . import store
    try:
        store.end(root, rule.id, "expired: its until condition is met", BY, evidence=evidence)
    except store.Refused:  # already ended elsewhere, or the secret check failed: the next check tries again
        return False
    return True


def check(root: Path, session: Optional[str] = None, now: Optional[float] = None,
          ids: Optional[Sequence[str]] = None,
          budget: float = BUDGET) -> Tuple[List[Tuple[Any, str]], List[Tuple[Any, str]]]:
    """Check every rule with an until line (or only ids), end those whose condition
    holds, and save the observations. Returns (ended, partial): (rule, evidence) pairs;
    partial leaves out notices `nsit keep` silenced. Git work stops after budget seconds;
    the rules left are kept for the next check."""
    from . import store
    root = Path(root)
    wanted = {i.lower() for i in ids} if ids is not None else None
    rules = [r for r in store.load(root).rules if r.until and (wanted is None or r.id.lower() in wanted)]
    if not rules:
        return [], []
    state = env.read_state(root)
    git = _Git(root, time.monotonic() + budget)
    ended, partial = [], []
    for rule in rules:
        outcome = evaluate(root, rule, state, now=now, session=session, git=git)
        if outcome.status == EXPIRED and _end(root, rule, outcome.evidence):
            ended.append((rule, outcome.evidence))
        elif outcome.status == UNCLEAR and outcome.evidence and not _kept(state, rule.id, outcome.evidence):
            partial.append((rule, outcome.evidence))
    done = {r.id for r, _ in ended}
    ours = {r.id: _obs_of(state, r.id) for r in rules if r.id not in done and _obs_of(state, r.id)}
    _save(root, ours, sorted(done))
    return ended, partial


def observe(root: Path, rule: Any) -> None:
    """Record what the rule's condition looks like now (at `nsit add`)."""
    if parse_until(rule.until) is None:
        return
    state = {}  # type: Dict[str, Any]
    evaluate(Path(root), rule, state)
    obs = _obs_of(state, rule.id)
    if obs:
        _save(Path(root), {rule.id: obs})


def keep(root: Path, rule: Any) -> bool:
    """Silence the rule's partial-evidence notice until the evidence changes. False if
    there is no such notice now."""
    root = Path(root)
    state = env.read_state(root)
    outcome = evaluate(root, rule, state)
    obs = dict(_obs_of(state, rule.id))
    if outcome.status != UNCLEAR or not outcome.evidence:
        if obs:
            _save(root, {rule.id: obs})
        return False
    obs[KEPT] = _evidence_hash(outcome.evidence)
    _save(root, {rule.id: obs})
    return True


def forget(root: Path, rule_id: str) -> None:
    """Drop an ended rule's observations."""
    _save(Path(root), {}, [rule_id])


def merged_until(root: Path, glob: str, target: Optional[str]) -> str:
    """The until line `nsit add` stores: the target filled in (origin/HEAD, else main or
    master) and its current commit recorded, when git knows them. Of the local and the
    remote-tracking target, the one that contains the other is recorded, so no merge
    already in either counts as coming after the rule; if they diverged, none is."""
    root = Path(root)
    rows = _refs(root) or []
    target = target or _default_target(rows)
    if not target:
        return "merged %s" % glob
    tops = _target_commits(rows, target)
    newest = next((c for c in tops if all(o == c or _in(root, o, [c]) for o in tops)), None)
    if newest is None:
        return "merged %s -> %s" % (glob, target)
    return "merged %s -> %s (%s at %s)" % (glob, target, target, _short(newest))


# ---------------------------------------------------------------- hooks

def _session(payload: Dict[str, Any]) -> Optional[str]:
    sid = payload.get("session_id")
    return sid if isinstance(sid, str) and env._SESSION_ID.match(sid) else None


def moves_refs(command: str, cwd: Optional[str]) -> bool:
    """Whether a shell command runs a git subcommand that can move refs or the index."""
    from . import globs
    parts = globs.command_parts(command, cwd)
    for part in parts or ():
        words = part.words
        if not words or words[0] != "git":
            continue
        i = 1
        while i < len(words) and words[i].startswith("-"):
            i += 2 if words[i] in _GIT_OPTS_WITH_VALUE else 1
        if i < len(words) and words[i] in GIT_MOVES:
            return True
    return False


def _until_text(rule: Any) -> str:
    return " ".join(rule.until.split())


def _quotable(root: Path, pairs: Sequence[Tuple[Any, str]]) -> Set[str]:
    """IDs whose until text and evidence may be quoted: not known to hold a secret
    (the sweep's last result) and passing the secret check now (T11)."""
    from . import secrets, sweep
    known = sweep.withheld(root)
    pairs = [(r, ev) for r, ev in pairs if r.id.lower() not in known]

    def texts(r: Any, ev: str) -> List[str]:
        return [r.until or "", ev or ""]
    if secrets.check([t for r, ev in pairs for t in texts(r, ev)], root).status == secrets.CLEAN:
        return {r.id for r, _ in pairs}
    return {r.id for r, ev in pairs if secrets.check(texts(r, ev), root).status == secrets.CLEAN}


def _report(root: Path, session: Optional[str], ended: Sequence[Tuple[Any, str]],
            partial: Sequence[Tuple[Any, str]], budget: int) -> Optional[Dict[str, Any]]:
    """Context for Claude within budget characters, and a notice for the user. Each
    partial-evidence notice comes once per session: only those shown are marked, so one
    cut for space comes at a later check."""
    context = []  # type: List[str]
    used = 0
    # a rule that may hold a secret is named by ID only (T11)
    shown = _quotable(root, list(ended) + list(partial))

    def _until_text(rule: Any) -> str:
        return " ".join(rule.until.split()) if rule.id in shown else "withheld"

    # the evidence comes from the until text (paths, branch names): withheld with it
    ended = [(r, ev if r.id in shown else "evidence withheld") for r, ev in ended]
    partial = [(r, ev if r.id in shown else "evidence withheld") for r, ev in partial]

    def fits(text: str, reserve: int) -> bool:
        return used + len(text) + 2 + reserve <= budget

    more_ended = 0
    for k, (rule, evidence) in enumerate(ended):
        text = "[nsit] Rule %s ended automatically (until: %s): %s. It is in history.md and no longer applies." % (
            rule.id, _until_text(rule), evidence)
        if more_ended or not fits(text, 120 if k + 1 < len(ended) else 0):
            more_ended += 1
            continue
        context.append(text)
        used += len(text) + 2
    if more_ended:
        text = "[nsit] %d more rule%s ended automatically; see history.md." % (more_ended, "" if more_ended == 1
                                                                                else "s")
        context.append(text)
        used += len(text) + 2
    if partial and session is not None:
        box = []  # type: List[List[str]]

        def fn(state: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal used
            rec = state.get(KEY) if isinstance(state.get(KEY), dict) else {}
            have = [x for x in rec.get(NOTICED, []) if isinstance(x, str)] if isinstance(rec.get(NOTICED), list) else []
            due = [(r, ev) for r, ev in partial if r.id not in have]
            texts = []
            held = 0
            for k, (rule, evidence) in enumerate(due):
                text = ("[nsit] Rule %s (until: %s) may be over: %s. If the user confirms, end it with their OK "
                        "(`nsit end %s --reason \"...\"`); `nsit keep %s` silences this until the evidence "
                        "changes." % (rule.id, _until_text(rule), evidence, rule.id, rule.id))
                if held or not fits(text, 130 if k + 1 < len(due) else 0):
                    held += 1
                    continue
                texts.append(text)
                used += len(text) + 2
                have.append(rule.id)
            if held:
                texts.append("[nsit] %d more temporary rule%s may be over; `nsit list` shows them, and nsit "
                             "mentions them again later." % (held, "" if held == 1 else "s"))
            rec[NOTICED] = have
            state[KEY] = rec
            box.append(texts)
            return state
        try:
            env.update_state(root, fn, session=session)
        except (env.Unsafe, ValueError, OSError, RuntimeError):
            box = []
        if box:
            context += box[0]
    if not context:
        return None
    out = {"context": context}  # type: Dict[str, Any]
    if ended:
        ids = [r.id for r, _ in ended]
        out["notice"] = "nsit: %s ended automatically (until condition met); see history.md." % (
            ", ".join(ids[:10]) + (" and %d more" % (len(ids) - 10) if len(ids) > 10 else ""))
    return out


def on_session_start(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    session = _session(payload)
    if session is not None:
        env.export_var(SESSION_VAR, session)
    ended, partial = check(root, session=session)
    return _report(root, session, ended, partial, START_BUDGET)


def on_post_tool(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    if payload.get("tool_name") != "Bash":
        return None
    ti = payload.get("tool_input")
    command = ti.get("command") if isinstance(ti, dict) else None
    cwd = payload.get("cwd")
    if not isinstance(command, str) or not moves_refs(command, cwd if isinstance(cwd, str) else None):
        return None
    session = _session(payload)
    ended, partial = check(root, session=session)
    return _report(root, session, ended, partial, BUDGET_OTHER)


def on_session_end(payload: Dict[str, Any], root: Path) -> None:
    """End this session's `session` rules, then delete its session file (also on /clear)."""
    from . import store
    session = _session(payload)
    if session is None:
        return None
    reason = payload.get("reason")
    reason = reason if isinstance(reason, str) and _REASON.match(reason) else "unknown"
    for rule in store.load(root).rules:
        parsed = parse_until(rule.until) if rule.until else None
        if parsed and parsed[0] == "session" and parsed[1] == session:
            try:
                store.end(root, rule.id, "expired: its session ended", BY,
                          evidence="session %s ended (%s)" % (session, reason))
            except store.Refused:
                pass  # the next SessionStart ends it, once this session's file is gone
    _remove_session_file(root, session)
    return None


def _remove_session_file(root: Path, session: str) -> None:
    """Delete .state/session-<id>.json under the state lock; a symlink goes as a link."""
    name = env._state_name(session)

    def op() -> None:
        sd = env._state_dir(Path(root), create=False)
        if sd is None:
            return
        with env._lock(sd, exclusive=True):
            try:
                os.unlink(str(sd / name))
            except FileNotFoundError:
                pass
    env._guarded(Path(root), op)
