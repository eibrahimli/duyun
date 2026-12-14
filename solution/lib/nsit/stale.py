"""Stale references: paths, package scripts and Make targets that memory rules and
instruction files mention but that no longer exist, with what git says happened.

- ``find_refs`` reads rule ``refs``, titles and whys, and readable instruction files
  (never private ones, O2). Paths are backticked tokens with a ``/`` or an extension;
  scripts come from ``npm run``, ``pnpm [run]``, ``yarn [run]`` and ``bun run``; Make
  targets only from code (backticks or a fenced block), so prose "make sure" is no target.
- ``check_refs`` checks scripts and targets against the nearest ``package.json`` and
  ``Makefile`` (name suggestions only, O6), and paths on disk. A missing path goes to
  git: ``status`` (staged rename, deletion), then the line's commit (the rule's, or one
  ``blame`` per file) and one ``log`` without a path filter from there to HEAD. The git
  part is cached in state by file hashes, HEAD and the index's stat, so a repeat run
  makes no git calls. Without a starting commit, or in a shallow clone, only files with
  the same name are offered.
- ``on_session_start`` tells Claude each finding once per session; on ``resume`` the
  first prompt repeats them (V4, through ``deliver``).
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import time
from collections import namedtuple
from pathlib import Path
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:
    from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

Ref = namedtuple("Ref", "source kind name commit", defaults=(None,))
Ref.__doc__ = "source: a rule ID or FILE:LINE; kind: path, script or target; commit: the rule's, if any"
Finding = namedtuple("Finding", "ref status suggestion commit note", defaults=(None,))
Finding.__doc__ = ("status: renamed, deleted or missing; suggestion: the new path, a close name or "
                   "files with the same name; commit: where git renamed or deleted it; note: staged or uncommitted")

CACHE = "stale_cache"
SESSION_KEY = "stale"
MAX_REFS = 500
MAX_STARTS = 10          # git log calls for one check, one per distinct starting commit
MAX_LOG = 5000
GIT_BUDGET = 2.0         # seconds of git log per check; refs left over get candidates only
BUDGET = 1000            # characters of context (deliver uses 6000 of SessionStart's 8000)
_GLOB = set("*?[]{}")
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|www\.|mailto:")
_PATHISH = re.compile(r"[^\s`'\"<>|;&()$]+\Z")
_EXT = re.compile(r"[^/.]\.[A-Za-z][A-Za-z0-9]{0,7}\Z")
_TICKS = re.compile(r"`+([^`\n]+)`+")
_FENCE = re.compile(r"\s*(`{3,}|~{3,})")
_NAME = r"([^\s;&|`'\"()<>]+)"
_SCRIPT = re.compile(r"(?<![\w./-])(npm|pnpm|yarn|bun)\s+(?:(run|run-script)\s+)?" + _NAME)
_MAKE = re.compile(r"(?<![\w./-])make\s+" + _NAME)
_SOURCE_LINE = re.compile(r"(.+):([1-9][0-9]*)\Z")
_HEX = re.compile(r"[0-9a-f]{4,64}\Z")
_FULL = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_TARGET_LINE = re.compile(r"([^\s:=#][^:=#]*?)\s*::?(?![=])")
_MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
# the package managers' own commands, which are not scripts (D9)
PM_COMMANDS = frozenset("""
install i ci add remove rm uninstall un update up upgrade outdated exec dlx x create init link unlink
publish pack audit why list ls info view config set cache store prune dedupe import rebuild patch
patch-commit global bin root env help login logout version whoami workspace workspaces setup fetch
licenses completion doctor node approve-builds self-update
""".split())


# ---------------------------------------------------------------- finding references

def _is_path(token: str) -> bool:
    if not _PATHISH.match(token) or _URL.match(token) or _GLOB & set(token):
        return False
    if token.startswith(("/", "~", "-", "@")) or ".." in token.split("/"):
        return False
    return "/" in token.strip("/.") or bool(_EXT.search(token))


def _norm(rel: str) -> str:
    return "/".join(p for p in rel.split("/") if p not in ("", "."))


def _commands(text: str, code: bool) -> Iterator[Tuple[str, str, bool]]:
    """(kind, name, npm_run) for the scripts and (in code) Make targets in text."""
    for m in _SCRIPT.finditer(text):
        pm, run, name = m.group(1), m.group(2), m.group(3)
        if name.startswith("-") or (run is None and (not code or pm in ("npm", "bun") or name in PM_COMMANDS)):
            continue
        if _is_path(name):
            continue
        yield "script", name, pm == "npm"
    if code:
        for m in _MAKE.finditer(text):
            name = m.group(1)
            if not name.startswith("-") and "=" not in name:
                yield "target", name, False


def _line_refs(text: str, in_fence: bool) -> Iterator[Tuple[str, str, bool]]:
    if in_fence:
        if not text.lstrip().startswith("#"):  # a shell comment, often prose
            yield from _commands(text, True)
        return
    spans = [m.group(1).strip() for m in _TICKS.finditer(text)]
    for span in spans:
        if _is_path(span):
            yield "path", _norm(span), False
        else:
            yield from _commands(span, True)
    yield from _commands(_TICKS.sub(" ", text), False)


def _nearest(root: Path, rel_dir: str, names: Sequence[str]) -> Optional[Path]:
    """The first of names found in rel_dir or a folder above it, up to root."""
    parts = [p for p in rel_dir.split("/") if p]
    while True:
        folder = root.joinpath(*parts)
        for name in names:
            path = folder / name
            if path.is_file():
                return path
        if not parts:
            return None
        parts.pop()


def _source_dir(source: str) -> str:
    m = _SOURCE_LINE.match(source)
    return m.group(1).rsplit("/", 1)[0] if m and "/" in m.group(1) else ""


def find_refs(root: Path, memory: Any) -> List[Ref]:
    """References in memory rules and readable instruction files, without duplicates."""
    from . import similar
    root = Path(root).resolve()
    found = []  # type: List[Ref]
    seen = set()  # type: Set[Tuple[str, str, str]]
    has_bin = {}  # type: Dict[str, bool]

    def add(source: str, kind: str, name: str, npm_run: bool, commit: Optional[str] = None) -> None:
        if kind == "script" and not npm_run:
            folder = _source_dir(source)
            if folder not in has_bin:
                has_bin[folder] = _bin_dir(root, folder) is not None
            if not has_bin[folder]:
                return  # without node_modules/.bin, only npm run names are checked
        key = (source, kind, name)
        if key not in seen and len(found) < MAX_REFS:
            seen.add(key)
            found.append(Ref(source, kind, name, commit))

    for rule in getattr(memory, "rules", ()):
        commit = rule.commit if isinstance(rule.commit, str) and _HEX.match(rule.commit) else None
        for ref in rule.refs:
            ref = ref.strip()
            if ref and not _GLOB & set(ref) and not _URL.match(ref) and not ref.startswith(("/", "~")):
                add(rule.id, "path", _norm(ref), False, commit)
        for text in (rule.title or "", rule.why or "") + tuple(rule.requires):
            for kind, name, npm_run in _line_refs(text, False):
                if kind != "path":  # backticked words in prose are often code, not files; refs name the files
                    add(rule.id, kind, name, npm_run, commit)
    for rel in similar.instruction_files(root):
        fence = None  # type: Optional[str]
        for n, line in enumerate(similar._read_lines(root, rel) or [], 1):
            m = _FENCE.match(line)
            if m and (fence is None or line.strip().strip(fence[0]) == ""):
                fence = m.group(1) if fence is None else None
                continue
            for kind, name, npm_run in _line_refs(line, fence is not None):
                add("%s:%d" % (rel, n), kind, name, npm_run)
    return found


# ---------------------------------------------------------------- scripts and targets

def _bin_dir(root: Path, folder: str) -> Optional[Path]:
    parts = [p for p in folder.split("/") if p]
    while True:
        path = root.joinpath(*parts, "node_modules", ".bin")
        if path.is_dir():
            return path
        if not parts:
            return None
        parts.pop()


def _scripts(path: Path) -> Optional[Set[str]]:
    raw = env.read_nofollow(path)
    try:
        data = json.loads(raw.decode("utf-8", "replace")) if raw else None
    except ValueError:
        return None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return set(scripts) if isinstance(scripts, dict) else set()


def _targets(path: Path) -> Optional[Set[str]]:
    """Targets of a Makefile, or None if it can't be judged (include, pattern rules)."""
    raw = env.read_nofollow(path)
    if raw is None:
        return None
    found = set()  # type: Set[str]
    for line in raw.decode("utf-8", "replace").splitlines():
        if re.match(r"\s*-?s?include\s", line):
            return None
        if line.startswith("\t") or line.lstrip().startswith("#"):
            continue
        m = _TARGET_LINE.match(line)
        if m:
            names = m.group(1).split()
            if any("%" in n for n in names):
                return None
            found.update(names)
    return found


def _close(name: str, names: Iterable[str]) -> Optional[str]:
    match = difflib.get_close_matches(name, sorted(names), n=3, cutoff=0.5)
    return ", ".join(match) or None


def _check_names(root: Path, refs: Sequence[Ref]) -> List[Finding]:
    out = []  # type: List[Finding]
    known = {}  # type: Dict[Tuple[str, str], Any]
    for ref in refs:
        folder = _source_dir(ref.source)
        if (ref.kind, folder) not in known:
            if ref.kind == "script":
                pkg = _nearest(root, folder, ("package.json",))
                bins = _bin_dir(root, folder)
                names = _scripts(pkg) if pkg else None
                tools = set(os.listdir(str(bins))) if bins else set()
                known[(ref.kind, folder)] = (names, tools, pkg)
            else:
                mk = _nearest(root, folder, _MAKEFILES)
                known[(ref.kind, folder)] = (_targets(mk) if mk else None, set(), mk)
        names, tools, _ = known[(ref.kind, folder)]
        if names is None or ref.name in names or ref.name in tools:
            continue
        if ref.kind == "target" and os.path.lexists(str(root / folder / ref.name)):
            continue  # make can build a file that exists
        out.append(Finding(ref, "missing", _close(ref.name, names), None))
    return out


# ---------------------------------------------------------------- paths and git

def _git_dir(root: Path) -> Optional[Path]:
    """The repository's git folder, found without running git, or None."""
    for folder in [root] + list(root.parents):
        dot = folder / ".git"
        if dot.is_dir():
            return dot
        if dot.is_file():
            raw = env.read_nofollow(dot, 4096) or b""
            m = re.match(rb"gitdir:\s*(.+?)\s*\Z", raw)
            return (folder / m.group(1).decode("utf-8", "surrogateescape")).resolve() if m else None
    return None


def _stat(path: Path) -> List[Any]:
    try:
        st = os.stat(str(path))
    except OSError:
        return []
    return [st.st_mtime_ns, st.st_size, st.st_ino]


def _git_key(gd: Path) -> List[Any]:
    """HEAD (its text and the ref file it names) and the stat of the index."""
    head = (env.read_nofollow(gd / "HEAD", 4096) or b"").decode("utf-8", "replace").strip()
    common = gd
    raw = env.read_nofollow(gd / "commondir", 4096)
    if raw:
        common = (gd / raw.decode("utf-8", "surrogateescape").strip()).resolve()
    key = [head, _stat(gd / "index"), _stat(common / "packed-refs")]  # type: List[Any]
    if head.startswith("ref: "):
        ref = head[5:]
        key.append((env.read_nofollow(common / ref, 4096) or b"").decode("utf-8", "replace"))
        key.append((env.read_nofollow(gd / ref, 4096) or b"").decode("utf-8", "replace"))
    return key


def _cache_key(root: Path, refs: Sequence[Ref], gd: Path) -> str:
    files = {}  # type: Dict[str, str]
    for ref in refs:
        m = _SOURCE_LINE.match(ref.source)
        if m and m.group(1) not in files:
            raw = env.read_nofollow(root / m.group(1)) or b""
            files[m.group(1)] = hashlib.sha256(raw).hexdigest()
    data = [[list(r) for r in refs], sorted(files.items()), _git_key(gd)]
    text = json.dumps(data, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def _status(root: Path) -> Tuple[Dict[str, str], Dict[str, str]]:
    """(renamed old -> new, deleted path -> staged|uncommitted), repo-relative."""
    out = env.run_git(root, "status", "--porcelain=v1", "-z", "--untracked-files=no") or ""
    renamed, deleted = {}, {}  # type: Dict[str, str], Dict[str, str]
    items = out.split("\0")
    i = 0
    while i < len(items):
        entry = items[i]
        i += 1
        if len(entry) < 4:
            continue
        x, y, path = entry[0], entry[1], entry[3:]
        if x in "RC" or y in "RC":
            old = items[i] if i < len(items) else ""
            i += 1
            if x == "R":
                renamed[old] = path
            elif y == "R":
                deleted[old] = "uncommitted"
        elif x == "D":
            deleted[path] = "staged"
        elif y == "D":
            deleted[path] = "uncommitted"
    return renamed, deleted


def _blame(root: Path, rel: str, lines: Sequence[int]) -> Dict[int, str]:
    """Line -> commit for the given lines of one file; uncommitted lines are left out."""
    args = ["blame", "-w", "-M", "--porcelain"]
    for n in sorted(set(lines)):
        args += ["-L", "%d,%d" % (n, n)]
    out = env.run_git(root, *args, "--", rel) or ""
    found = {}  # type: Dict[int, str]
    for line in out.split("\n"):
        m = re.match(r"([0-9a-f]{40}|[0-9a-f]{64}) \d+ (\d+)", line)
        if m and m.group(1).strip("0"):
            found[int(m.group(2))] = m.group(1)
    return found


def _log(root: Path, start: str) -> List[Tuple[str, List[Tuple[str, str, Optional[str]]]]]:
    """Commits after start, oldest first, with their (D|R, old, new) changes."""
    out = env.run_git(root, "log", "-M", "--diff-filter=DR", "--name-status", "-z", "--format=%H",
                      "--max-count=%d" % MAX_LOG, "--end-of-options", start + "..HEAD", timeout=5.0)
    commits = []  # type: List[Tuple[str, List[Tuple[str, str, Optional[str]]]]]
    items = [t.lstrip("\n") for t in (out or "").split("\0")]
    i = 0
    while i < len(items):
        tok = items[i]
        i += 1
        if _FULL.match(tok) and (i >= len(items) or re.match(r"[DR]\d*\Z", items[i])):
            commits.append((tok, []))
        elif commits and tok[:1] == "D" and i < len(items):
            commits[-1][1].append(("D", items[i], None))
            i += 1
        elif commits and tok[:1] == "R" and i + 1 < len(items):
            commits[-1][1].append(("R", items[i], items[i + 1]))
            i += 2
    commits.reverse()
    return commits


def _follow(path: str, commits: Sequence[Tuple[str, List[Tuple[str, str, Optional[str]]]]]
            ) -> Optional[Tuple[str, Optional[str], str]]:
    """(renamed|deleted, new path, commit) for path through commits, or None."""
    cur, result = path, None
    for sha, changes in commits:
        for kind, old, new in changes:
            if old != cur:
                continue
            if kind == "D":
                return "deleted", None, sha
            cur, result = new, ("renamed", new, sha)
    return result


def _same_name(root: Path, name: str, files: List[str]) -> List[str]:
    if not files:
        out = env.run_git(root, "ls-files", "-z") or ""
        files.extend(f for f in out.split("\0") if f)
        files.append("")  # marks the list as loaded
    base = name.rsplit("/", 1)[-1]
    return sorted(f for f in files if f and f.rsplit("/", 1)[-1] == base)[:3]


def _git_paths(root: Path, refs: Sequence[Ref]) -> List[Optional[Tuple[str, Optional[str], Optional[str],
                                                                        Optional[str]]]]:
    """For each missing path: (status, suggestion, commit, note), or None for no finding."""
    head = env.run_git(root, "rev-parse", "--is-shallow-repository", "--show-prefix", "HEAD")
    lines = head.split("\n") if head else []
    if len(lines) < 3 or not _FULL.match(lines[2]):
        return [("missing", None, None, None) if _SOURCE_LINE.match(r.source) is None else None for r in refs]
    shallow, prefix = lines[0] == "true", lines[1]
    renamed, deleted = _status(root)
    starts = {}  # type: Dict[int, str]
    if not shallow:
        blame = {}  # type: Dict[str, List[Tuple[int, int]]]
        for i, ref in enumerate(refs):
            m = _SOURCE_LINE.match(ref.source)
            if ref.commit:
                starts[i] = ref.commit
            elif m:
                blame.setdefault(m.group(1), []).append((i, int(m.group(2))))
        for rel, wanted in blame.items():
            got = _blame(root, rel, [n for _, n in wanted])
            starts.update({i: got[n] for i, n in wanted if n in got})
    logs = {}  # type: Dict[str, Any]
    files = []  # type: List[str]
    out = []  # type: List[Optional[Tuple[str, Optional[str], Optional[str], Optional[str]]]]

    def local(path: Optional[str]) -> Optional[str]:
        return path[len(prefix):] if path and prefix and path.startswith(prefix) else path

    deadline = time.monotonic() + GIT_BUDGET
    for i, ref in enumerate(refs):
        folder = _source_dir(ref.source)
        forms = [prefix + ref.name] + ([prefix + folder + "/" + ref.name] if folder else [])
        start = starts.get(i)
        if start and start not in logs and len(logs) < MAX_STARTS and time.monotonic() < deadline:
            logs[start] = _log(root, start)
        out.append(_path_result(root, ref, forms, renamed, deleted, logs.get(start) if start else None,
                                local, files))
    return out


def _path_result(root: Path, ref: Ref, forms: Sequence[str], renamed: Dict[str, str], deleted: Dict[str, str],
                 log: Any, local: Any, files: List[str]) -> Optional[Tuple[str, Optional[str], Optional[str],
                                                                       Optional[str]]]:
    for full in forms:
        if full in renamed:
            return "renamed", local(renamed[full]), None, "staged"
        if full in deleted:
            return "deleted", None, None, deleted[full]
    for full in forms if log else ():
        hit = _follow(full, log)
        if hit and (hit[0] == "deleted" or os.path.lexists(str(root / (local(hit[1]) or "")))):
            return hit[0], local(hit[1]), hit[2], None
    same = _same_name(root, ref.name, files)  # ls-files names are already project-relative
    if same:
        return "missing", ", ".join(same), None, None
    return ("missing", None, None, None) if _SOURCE_LINE.match(ref.source) is None else None


def _load_cache(root: Path, key: str, n: int) -> Optional[List[Any]]:
    cache = env.read_state(root).get(CACHE)
    if not isinstance(cache, dict) or cache.get("key_hash") != key:
        return None
    out = [None] * n  # type: List[Any]
    for item in cache.get("findings") or []:
        i = item.get("index") if isinstance(item, dict) else None
        if not isinstance(i, int) or not 0 <= i < n:
            return None
        status = "renamed" if item.get("renamed") else "deleted" if item.get("deleted") else "missing"
        note = "staged" if item.get("staged") else "uncommitted" if item.get("uncommitted") else None
        out[i] = (status, item.get("suggest_path"), item.get("commit"), note)
    return out


def _save_cache(root: Path, key: str, results: Sequence[Any], refs: Sequence[Ref]) -> None:
    from . import secrets
    texts = [r.name for r in refs] + [x[1] for x in results if x and x[1]]
    if secrets.check(texts, root).status != "clean":
        return  # nothing kept between sessions may hold a secret
    items = []
    for i, x in enumerate(results):
        if x is None:
            continue
        item = {"index": i, "renamed": x[0] == "renamed", "deleted": x[0] == "deleted",
                "staged": x[3] == "staged", "uncommitted": x[3] == "uncommitted"}  # type: Dict[str, Any]
        if x[1]:
            item["suggest_path"] = x[1]
        if x[2]:
            item["commit"] = x[2]
        items.append(item)

    def fn(state: Dict[str, Any]) -> None:
        state[CACHE] = {"key_hash": key, "findings": items}
    try:
        env.update_state(root, fn)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        pass


def _check_paths(root: Path, refs: Sequence[Ref]) -> List[Finding]:
    missing = []  # type: List[Ref]
    for ref in refs:
        folder = _source_dir(ref.source)
        if os.path.lexists(str(root / ref.name)) or (folder and os.path.lexists(str(root / folder / ref.name))):
            continue
        missing.append(ref)
    if not missing:
        return []
    gd = _git_dir(root)
    if gd is None:  # no repo: only a rule's explicit refs are reported
        return [Finding(r, "missing", None, None) for r in missing if _SOURCE_LINE.match(r.source) is None]
    key = _cache_key(root, missing, gd)
    results = _load_cache(root, key, len(missing))
    if results is None:
        results = _git_paths(root, missing)
        _save_cache(root, key, results, missing)
    return [Finding(ref, *x) for ref, x in zip(missing, results) if x is not None]


def check_refs(root: Path, refs: Sequence[Ref]) -> List[Finding]:
    """Findings for references that no longer resolve, in the order of refs."""
    root = Path(root).resolve()
    names = [r for r in refs if r.kind in ("script", "target")]
    found = _check_names(root, names) + _check_paths(root, [r for r in refs if r.kind == "path"])
    order = {id(r): i for i, r in enumerate(refs)}
    return sorted(found, key=lambda f: order.get(id(f.ref), 0))


# ---------------------------------------------------------------- notices

def _short(commit: Optional[str]) -> str:
    return commit[:7] if commit else ""


def notice(f: Finding) -> str:
    """One line for Claude, ending with what to propose."""
    ref = f.ref
    where = "`%s`" % ref.source if _SOURCE_LINE.match(ref.source) else "Rule %s" % ref.source
    if ref.kind == "path":
        what = "`%s`" % ref.name
        if f.status == "renamed":
            what += ", renamed to `%s` %s" % (f.suggestion, "(staged)" if f.note else "in " + _short(f.commit))
        elif f.status == "deleted":
            what += ", deleted (%s)" % f.note if f.note else ", deleted in " + _short(f.commit)
        else:
            what += ", which no longer exists" + (
                "; files with that name: %s" % ", ".join("`%s`" % s for s in f.suggestion.split(", "))
                if f.suggestion else "")
    else:
        label = "script" if ref.kind == "script" else "Make target"
        home = "package.json" if ref.kind == "script" else "Makefile"
        what = "%s `%s`, not found in the nearest %s" % (label, ref.name, home)
        if f.suggestion:
            what += "; close: %s" % ", ".join("`%s`" % s for s in f.suggestion.split(", "))
    if _SOURCE_LINE.match(ref.source):
        action = "propose replacing the line"
    else:
        action = "propose `nsit replace %s` with the corrected reference" % ref.source
    return "%s references %s: %s." % (where, what, action)


def _digest(f: Finding) -> str:
    text = "\0".join([f.ref.source, f.ref.kind, f.ref.name, f.status, f.suggestion or "", f.commit or "",
                      f.note or ""])
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _block(lines: Sequence[str], budget: int = BUDGET) -> Optional[str]:
    if not lines:
        return None
    head = ("[nsit] Stale references. For each, propose fixing the reference in place "
            "(edit that line, or `nsit replace` the rule); don't add a new rule beside it:")
    shown, used = [], len(head)
    for i, line in enumerate(lines):
        if used + len(line) + 3 > budget:
            shown.append("- %d more not shown." % (len(lines) - i))
            break
        shown.append("- " + line)
        used += len(line) + 3
    return "\n".join([head] + shown)


def findings(root: Path) -> List[Finding]:
    from . import store, sweep
    memory = store.load(root)
    # a rule that may hold a secret gives no references: a notice would quote them (T11)
    return check_refs(root, find_refs(root, memory._replace(rules=sweep.visible(root, memory.rules, hashes=memory.hashes))))


def on_session_start(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    session = payload.get("session_id")
    found = findings(root)
    if not found:
        return None
    by_hash = {_digest(f): f for f in found}
    if not isinstance(session, str):
        return {"context": _block([notice(f) for f in found])}
    box = []  # type: List[List[str]]
    resume = payload.get("source") == "resume"

    def fn(state: Dict[str, Any]) -> None:
        rec = state.get(SESSION_KEY)
        rec = rec if isinstance(rec, dict) else {}
        seen = rec.get("shown_hashes") if isinstance(rec.get("shown_hashes"), list) else []
        new = [h for h in by_hash if h not in seen]
        box.append(new)
        rec["shown_hashes"] = list(seen) + new
        if resume:
            rec["resume_hashes"] = new
        state[SESSION_KEY] = rec
    try:
        env.update_state(root, fn, session=session)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        return None  # can't record it as shown: say nothing rather than repeat it every time
    text = _block([notice(by_hash[h]) for h in box[0]]) if box else None
    return {"context": text} if text else None


def resume_notice(root: Path, session: str, budget: int = BUDGET) -> Optional[str]:
    """What SessionStart told Claude on resume, once more (V4), within budget; cached, so
    no git calls unless the repo changed since. Too little budget leaves it for the next prompt."""
    if budget < 300:
        return None
    rec = env.read_state(root, session).get(SESSION_KEY)
    wanted = rec.get("resume_hashes") if isinstance(rec, dict) else None
    if not isinstance(wanted, list) or not wanted:
        return None
    by_hash = {_digest(f): f for f in findings(root)}

    def fn(state: Dict[str, Any]) -> None:
        if isinstance(state.get(SESSION_KEY), dict):
            state[SESSION_KEY]["resume_hashes"] = []
    try:
        env.update_state(root, fn, session=session)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        return None
    return _block([notice(by_hash[h]) for h in wanted if h in by_hash], budget)
