"""Enforcement (T09): block a rule's breaking action after one confirmed violation (D4),
turn clear written prohibitions into rules (R3), and guard approvals, memory files and
the instruction-file secret gate.

- SessionStart: derive clear written rules from instruction files and from memory rules
  written without ``forbid``; note adopted rules whose source line changed.
- PreToolUse: ``ask`` for ``nsit replace|end|allow`` (O1); deny Claude's writes to memory
  files (D8); deny a secret in the new text of an instruction-file edit, failing closed
  (R1); use up an approved exception (D10); deny a breaking action of a blocking rule
  that is still active and relevant, else remind; watch the breaking actions of rules
  already shown.
- PostToolUse: a watched action that succeeded is a confirmed violation, and its rule
  becomes ``enforce: block``. Nothing blocks directly (O5).

state.json ``enforce.written_by_hash`` holds the derived records, keyed by a hash of the
file and the line hash: rule ID, ``FILE:LINE #hash``, the forbid globs and flags, never
the line's text. ``enforce.unlinked_ids`` lists adopted rules whose line changed, and
``enforce.scope_globs_by_id`` the path globs each adopted line's file applies to now (its
folder and frontmatter ``paths:`` at the last SessionStart; [] for the whole project), so
an adopted rule follows its file without permanent.md being rewritten. The
session file's ``enforce`` holds approved exceptions and the watched tool calls.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:  # store, globs, deliver and the rest load only where used
    from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

KEY = "enforce"
WRITTEN = "written_by_hash"
UNLINKED = "unlinked_ids"
SCOPES = "scope_globs_by_id"
ALLOWED = "allowed_ids"
WATCH = "watch_by_id"
MAX_WATCH = 20          # tool calls watched per session (a paused call never reaches PostToolUse)
MAX_WRITTEN = 200       # derived records kept
BUDGET = 900            # characters of context this module adds outside a deny (deliver uses 3000)
_EDITS = frozenset({"Edit", "Write", "NotebookEdit"})
_SHELL_WRITERS = frozenset({"tee", "cp", "mv", "rm", "truncate", "ln"})
_IN_PLACE = frozenset({"sed", "perl"})
_PATH_VERBS = frozenset({"edit", "change", "touch", "delete"})
_EMPH = r"(?:\*\*|__|\*|_)?"
_CLEAR = re.compile(_EMPH + r"(?:never|don't|don’t|do\s+not|must\s+not)" + _EMPH + r"\s+"
                    r"(?:(?P<verb>run|use|edit|change|touch|delete)\s+)?`(?P<token>[^`\n]+)`(?P<rest>[^\n]*)\Z",
                    re.I)
_CONDITION = re.compile(r"\b(?:unless|except|without|only|when|if|before|after)\b", re.I)
_SOURCE = re.compile(r"(.+):([1-9][0-9]{0,8}) #([0-9a-f]{6,64})\Z")
_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?\Z")
_UNPARSED_NSIT = re.compile(r"(?:\bnsit\b|\bcli\.py\b)[^\n]*\b(end|replace|allow)\b")
_ASK = {
    "end": "ends a project rule (it moves to history)",
    "replace": "replaces a project rule",
    "allow": "lets one action through that a project rule would block or pause",
}
MEMORY_DENY = ("[nsit] Project memory files (.claude/project-memory/) change only through the nsit CLI, so the "
               "user sees each change: use `nsit add`, or ask the user before `nsit replace` or `nsit end`. "
               "Reading them is fine.")


# ---------------------------------------------------------------- small helpers

def _strs(value: Any) -> List[str]:
    return [x for x in value if isinstance(x, str) and x] if isinstance(value, list) else []


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _has_breaking(rule: Any) -> bool:
    return bool(rule.forbid.paths or rule.forbid.commands or rule.requires)


def _same(a: str, b: str) -> bool:
    return a.lower() == b.lower()


# ---------------------------------------------------------------- clear written rules (R3)

def clear_token(text: str) -> Optional[Tuple[str, str]]:
    """("command" | "path", token) when text is a clear prohibition, else None: it starts
    (after emphasis) with never, don't, do not or must not, then optionally run or use and
    a backticked command whose program is on PATH, or edit, change, touch or delete and a
    backticked path, and no condition word follows."""
    from . import globs
    m = _CLEAR.match(text.strip())
    if not m or _CONDITION.search(m.group("rest")):
        return None
    token = m.group("token").strip()
    verb = (m.group("verb") or "").lower()
    if verb in _PATH_VERBS:
        return ("path", token) if token and globs.pattern_error("path", token) is None else None
    if not token or globs.pattern_error("command", token) is not None:
        return None
    program = token.split()[0]
    if "/" in program or any(c in program for c in "*?[]{}$`\\'\"="):
        return None
    import shutil
    return ("command", token) if shutil.which(program) else None


def _forbid_globs(hit: Tuple[str, str]) -> List[str]:
    """The globs a clear prohibition forbids. "Never run `npm publish`" also means the
    command with arguments (`npm publish --dry-run`), so a command written without glob
    characters gets `<command> *` too; a glob is kept as written."""
    kind, token = hit
    if kind == "command" and not any(c in token for c in "*?[]"):
        return [token, token + " *"]
    return [token]


def _scan(root: Path) -> Dict[str, Dict[str, Any]]:
    """Derived records by key: clear lines of readable instruction files (code blocks and
    frontmatter skipped), then memory rules written without forbid. A record whose globs
    hold a secret is left out; if the check fails, the scan raises."""
    from . import similar, store
    found = {}  # type: Dict[str, Dict[str, Any]]
    for entry in similar._instruction_entries(root):
        hit = clear_token(entry.text)
        if hit is None:
            continue
        key = _hash("line", entry.file, entry.digest)
        if key in found:
            continue
        rec = {"rule_id": "R-w" + key[:8], "source": "%s #%s" % (entry.source, entry.digest),
               ("command_globs" if hit[0] == "command" else "path_globs"): _forbid_globs(hit)}  # type: Dict[str, Any]
        if not entry.scope.is_global and entry.scope.paths:
            rec["scope_globs"] = list(entry.scope.paths)
        found[key] = rec
        if len(found) >= MAX_WRITTEN:
            return _without_secrets(root, found)
    for rule in store.load(root).rules:
        if rule.forbid.paths or rule.forbid.commands or rule.source or rule.enforce == "advisory":
            continue
        hit = clear_token(similar.rule_text(rule.title))
        if hit is not None:
            found[_hash("rule", rule.id.lower(), rule.title)] = {
                "rule_id": rule.id, ("command_globs" if hit[0] == "command" else "path_globs"): _forbid_globs(hit)}
        if len(found) >= MAX_WRITTEN:
            break
    return _without_secrets(root, found)


def _globs_of(rec: Dict[str, Any]) -> List[str]:
    return _strs(rec.get("command_globs")) + _strs(rec.get("path_globs")) + _strs(rec.get("scope_globs"))


def _without_secrets(root: Path, found: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """found without the records whose globs hold a secret. Raises when the check fails,
    so the scan counts as failed and the records found before are kept."""
    from . import secrets
    texts = [g for rec in found.values() for g in _globs_of(rec)]
    verdict = secrets.check(texts, root) if texts else None
    if verdict is None or verdict.status == secrets.CLEAN:
        return found
    if verdict.status == secrets.FAILED:
        raise RuntimeError("the secret check failed")
    out = {}
    for k, rec in found.items():
        status = secrets.check(_globs_of(rec), root).status
        if status == secrets.FAILED:
            raise RuntimeError("the secret check failed")
        if status == secrets.CLEAN:
            out[k] = rec
    return out


def _to_rules(records: Dict[str, Any], rules: Sequence[Any]) -> List[Any]:
    """Rules from derived records: instruction lines as rules of kind "written", and
    memory rules (from rules) given their derived forbid."""
    from . import store
    by_id = {r.id.lower(): r for r in rules}
    out = []
    for _key, rec in sorted(records.items()):
        rec = _dict(rec)
        rid = rec.get("rule_id")
        forbid = store.Scope(False, tuple(_strs(rec.get("path_globs"))), tuple(_strs(rec.get("command_globs"))))
        if not isinstance(rid, str) or not (forbid.paths or forbid.commands):
            continue
        source = rec.get("source")
        if isinstance(source, str):
            if rec.get("ended") is True or rec.get("stale") is True:
                continue
            scope_paths = tuple(_strs(rec.get("scope_globs")))
            out.append(store.Rule(id=rid, kind="written", title="Enforces " + source.split(" #", 1)[0],
                                  scope=store.Scope(False, scope_paths) if scope_paths else store.Scope(True),
                                  forbid=forbid, enforce="block" if rec.get("block") is True else "remind",
                                  source=source))
            continue
        base = by_id.get(rid.lower())
        if base is not None and not (base.forbid.paths or base.forbid.commands) and base.enforce != "advisory":
            out.append(base._replace(forbid=forbid))
    return out


def derive_written(root: Path) -> List[Any]:
    """Clear written prohibitions as rules (source FILE:LINE #hash, no copied text), and
    memory rules written without forbid given the forbid their title states."""
    from . import store
    return _to_rules(_scan(Path(root)), store.load(root).rules)


def _records(state: Dict[str, Any]) -> Dict[str, Any]:
    return _dict(_dict(state.get(KEY)).get(WRITTEN))


def with_written(root: Path, rules: Sequence[Any], state: Optional[Dict[str, Any]] = None) -> List[Any]:
    """rules (the active ones, as delivery loads them) with what enforcement adds: the
    derived forbid of memory rules written without one, the derived instruction-line
    rules, and without adopted rules whose source line changed. Never raises."""
    try:
        state = env.read_state(root) if state is None else state
        unlinked = {x.lower() for x in _strs(_dict(state.get(KEY)).get(UNLINKED))}
        rules = rescope(root, rules, state)
        derived = _to_rules(_records(state), rules)
    except Exception:  # noqa: BLE001 - delivery goes on with the memory rules
        return list(rules)
    swap = {r.id.lower(): r for r in derived if r.kind != "written"}
    out = [swap.get(r.id.lower(), r) for r in rules if r.id.lower() not in unlinked]
    have = {r.id.lower() for r in out}
    return out + [r for r in derived if r.kind == "written" and r.id.lower() not in have]


def rescope(root: Path, rules: Sequence[Any], state: Optional[Dict[str, Any]] = None) -> List[Any]:
    """rules with each adopted instruction line scoped to the paths its file applies to
    now, as SessionStart last read them, plus the commands given at adopt. A rule adopted
    since then keeps the scope saved with it. Never raises."""
    try:
        state = env.read_state(root) if state is None else state
        scopes = _dict(_dict(state.get(KEY)).get(SCOPES))
    except Exception:  # noqa: BLE001 - the saved scopes still apply
        return list(rules)
    out = []
    for r in rules:
        found = next((v for k, v in scopes.items() if _same(k, r.id)), None) if r.source else None
        if isinstance(found, list):
            paths = tuple(_strs(found))
            r = r._replace(scope=r.scope._replace(is_global=False, paths=paths)
                           if paths or r.scope.commands or r.scope.keywords else type(r.scope)(True))
        out.append(r)
    return out


def _file_globs(root: Path, adopted: Sequence[Any], unlinked: Sequence[str]) -> Optional[Dict[str, List[str]]]:
    """Rule ID -> the path globs its adopted line's file applies to now ([] for the whole
    project), for the rules still linked whose file can be read. Rules whose globs hold a
    secret or are too long for state are left out (they keep the scope read before); None
    if the secret check fails."""
    from . import secrets, similar
    gone = {x.lower() for x in unlinked}
    out = {}  # type: Dict[str, List[str]]
    for rule in adopted:
        m = _SOURCE.match(rule.source.strip())
        rel = similar.normalize_rel(m.group(1)) if m else None
        if rule.id.lower() in gone or rel is None:
            continue
        lines = similar._read_lines(Path(root).resolve(), rel)
        paths = list(similar._file_scope(rel, lines).paths) if lines is not None else None
        if paths is not None and all(env.KINDS["glob"](p) for p in paths):
            out[rule.id] = paths
    texts = [g for v in out.values() for g in v]
    if not texts:
        return out
    verdict = secrets.check(texts, root)
    if verdict.status == secrets.FAILED:
        return None
    if verdict.status == secrets.CLEAN:
        return out
    kept = {}
    for rid, v in out.items():
        status = secrets.check(v, root).status if v else secrets.CLEAN
        if status == secrets.FAILED:
            return None
        if status == secrets.CLEAN:
            kept[rid] = v
    return kept


def written_record(root: Path, rule_id: str) -> Optional[Tuple[str, Dict[str, Any]]]:
    """(key, record) of the derived instruction-line rule rule_id, ended or not."""
    for key, rec in _records(env.read_state(root)).items():
        if isinstance(rec, dict) and isinstance(rec.get("source"), str) and _same(str(rec.get("rule_id")), rule_id):
            return key, rec
    return None


def _set_written(root: Path, rule_id: str, flag: str) -> bool:
    done = []

    def fn(state: Dict[str, Any]) -> Dict[str, Any]:
        for rec in _records(state).values():
            if isinstance(rec, dict) and isinstance(rec.get("source"), str) and _same(str(rec.get("rule_id")), rule_id):
                rec[flag] = True
                done.append(rule_id)
        return state
    env.update_state(root, fn)
    return bool(done)


def end_written(root: Path, rule_id: str) -> bool:
    """`nsit end` on a derived rule: it stops enforcing; its instruction line is unchanged."""
    return _set_written(root, rule_id, "ended")


# ---------------------------------------------------------------- source lines

def _private_name(root: Path, rel: str) -> bool:
    """CLAUDE.local.md by name or after resolving symlinks, or a path leaving the project.
    No git: usable in PreToolUse."""
    from . import similar
    if rel.rsplit("/", 1)[-1].casefold() == similar.PRIVATE_NAME:
        return True
    real = os.path.realpath(str(root / rel))
    base = os.path.realpath(str(root))
    return os.path.basename(real).casefold() == similar.PRIVATE_NAME or not real.startswith(base.rstrip("/") + "/")


def line_present(root: Path, source: str) -> bool:
    """Whether the instruction line a source (FILE:LINE #hash) names is still in its file,
    at any line. Checks private names without git; SessionStart also needs the file in
    git's list of instruction files (O2)."""
    from . import similar
    m = _SOURCE.match(source.strip()) if isinstance(source, str) else None
    rel = similar.normalize_rel(m.group(1)) if m else None
    root = Path(root).resolve()
    if rel is None or not similar.is_instruction(rel) or _private_name(root, rel):
        return False
    lines = similar._read_lines(root, rel)
    return lines is not None and any(similar.line_hash(line) == m.group(3) for line in lines)


# ---------------------------------------------------------------- SessionStart

def _unlinked(root: Path, adopted: Sequence[Any]) -> Tuple[List[str], bool]:
    """IDs of adopted rules whose source line is gone, and whether that list is complete.
    A file git no longer lists (deleted, or ignored and so private) unlinks its rules. If
    git fails to list files, only rules whose file is gone from disk count, and the others
    keep their earlier state."""
    from . import similar
    if not adopted:
        return [], True
    listed = set(similar.instruction_files(root))
    complete = bool(listed) or not env.repo_info(root).is_repo or _git_lists(root)
    out = []
    for rule in adopted:
        m = _SOURCE.match(rule.source.strip())
        rel = similar.normalize_rel(m.group(1)) if m else None
        if complete:
            if rel not in listed or not line_present(root, rule.source):
                out.append(rule.id)
        elif rel is None or not os.path.lexists(os.path.join(str(root), rel)):
            out.append(rule.id)
    return out, complete


def _git_lists(root: Path) -> bool:
    """Whether git can list the repository's files: an empty instruction-file list is then
    real, not a failure (similar.instruction_files returns [] for both)."""
    return env.run_git(Path(root).resolve(), "ls-files", "-co", "--exclude-standard", "-z") is not None


def on_session_start(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    from . import store
    try:
        records = _scan(Path(root))  # type: Optional[Dict[str, Dict[str, Any]]]
    except Exception:  # noqa: BLE001 - keep the records found before
        records = None
    adopted = [r for r in store.load(root).rules if r.source]
    unlinked, complete = _unlinked(root, adopted)
    try:
        scopes = _file_globs(root, adopted, unlinked) if complete else None
    except Exception:  # noqa: BLE001 - keep the scopes read before
        scopes = None
    newly = []  # type: List[str]

    def fn(state: Dict[str, Any]) -> Dict[str, Any]:
        rec = _dict(state.get(KEY))
        if records is not None:
            old = _dict(rec.get(WRITTEN))
            new = {}
            for key, r in records.items():
                prev = _dict(old.get(key))
                for flag in ("block", "ended"):
                    if prev.get(flag) is True:
                        r[flag] = True
                new[key] = r
            # a record this scan missed keeps its flags, unenforced, until its line is found again
            for key, r in old.items():
                r = _dict(r)
                if key not in new and (r.get("block") is True or r.get("ended") is True) and len(new) < MAX_WRITTEN:
                    new[key] = {k: r[k] for k in ("rule_id", "source", "block", "ended") if k in r}
                    new[key]["stale"] = True
            rec[WRITTEN] = new
        before = _strs(rec.get(UNLINKED))
        known = {x.lower() for x in before}
        now = list(unlinked)
        if not complete:  # keep what an earlier, complete check found
            ids = {r.id.lower() for r in adopted}
            now += [x for x in before if x.lower() in ids and x not in now]
        newly.extend(x for x in now if x.lower() not in known)
        rec[UNLINKED] = now
        if scopes is not None:  # a rule not read again keeps the scope read before
            ids = {r.id.lower() for r in adopted} - {x.lower() for x in now}
            kept = {k: v for k, v in _dict(rec.get(SCOPES)).items() if k.lower() in ids}
            kept.update(scopes)
            rec[SCOPES] = kept
        for k in (WRITTEN, UNLINKED, SCOPES):
            if not rec.get(k):
                rec.pop(k, None)
        if rec:
            state[KEY] = rec
        else:
            state.pop(KEY, None)
        return state
    try:
        env.update_state(root, fn)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        return None
    if not newly:
        return None
    by_id = {r.id: r for r in adopted}
    lines = ["nsit: rule %s enforced %s, but that line changed or is gone, so it no longer pauses or blocks "
             "anything. If the line still states a rule, run `nsit adopt FILE:LINE` for its new place, then ask "
             "the user before `nsit end %s`." % (rid, by_id[rid].source.split(" #", 1)[0], rid) for rid in newly]
    text = "\n".join(lines)
    return {"context": text, "notice": text}


# ---------------------------------------------------------------- PreToolUse gates

def _is_instruction_path(root: Path, path: str) -> bool:
    """An instruction file, private ones included, by name or after resolving symlinks,
    inside or outside the project. Never opens the file."""
    full = path if os.path.isabs(path) else os.path.join(str(root), path)
    for p in {os.path.abspath(full), os.path.realpath(full)}:
        name = os.path.basename(p).casefold()
        norm = p.replace(os.sep, "/")
        if name in ("claude.md", "claude.local.md"):
            return True
        if "/.claude/rules/" in norm.casefold() and name.endswith(".md"):
            return True
    return False


def _new_texts(tool_input: Dict[str, Any]) -> List[str]:
    texts = [tool_input.get(k) for k in ("content", "new_string", "new_source")]
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        texts += [e.get("new_string") for e in edits if isinstance(e, dict)]
    return [t for t in texts if isinstance(t, str) and t]


def _secret_gate(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    """Deny an Edit, Write or NotebookEdit that would put a secret into an instruction
    file. Checks only the new text in the tool call (R1). Fails closed."""
    try:
        from . import secrets
        tool_input = payload.get("tool_input")
        if not isinstance(tool_input, dict):
            return None
        path = tool_input.get("file_path") or tool_input.get("notebook_path")
        if not isinstance(path, str) or not path or not _is_instruction_path(root, path):
            return None
        texts = _new_texts(tool_input)
        if not texts:
            return None
        verdict = secrets.check(texts, root)
        if verdict.status == secrets.CLEAN:
            return None
        if verdict.status == secrets.SECRET:
            return {"decision": "deny", "reason": (
                "[nsit] Not written: the new text for this instruction file contains a secret (%s). Claude reads "
                "these files and teams share them, so never put the value there: name the `.env` key that holds "
                "it instead." % ", ".join(verdict.reasons))}
    except Exception:  # noqa: BLE001 - the secret gate fails closed
        pass
    return {"decision": "deny", "reason": (
        "[nsit] Not written: the secret check on the new text for this instruction file failed, so the edit is "
        "stopped to be safe. Try again; if it keeps failing, tell the user.")}


def _in_memory(rel: str) -> bool:
    from . import globs, store
    fold = (lambda s: s.casefold()) if globs.FOLD_CASE else (lambda s: s)
    return fold(rel) == fold(store.MEMORY_REL) or fold(rel).startswith(fold(store.MEMORY_REL) + "/")


def _names_memory(root: Path, word: str, folder: Optional[str], above: bool = False) -> bool:
    """Whether word, as a path, is in the memory folder (above: or a folder holding it)."""
    from . import globs, store
    if not word or globs.SUBSTITUTED in word:
        return False
    if os.path.isabs(word):
        full = word
    elif folder is not None:
        full = os.path.join(folder, word)
    else:  # the folder is unknown after a `cd` nsit can't follow
        return store.MEMORY_REL.casefold() in word.casefold()
    rel = globs.rel_path(root, full)
    if rel is None:
        return False
    if _in_memory(rel):
        return True
    if not above:
        return False
    fold = (lambda s: s.casefold()) if globs.FOLD_CASE else (lambda s: s)
    return rel == "." or fold(store.MEMORY_REL).startswith(fold(rel).rstrip("/") + "/")


def _sed_in_place(words: Sequence[str]) -> bool:
    return any(w == "--in-place" or w.startswith("--in-place=")
               or (w.startswith("-") and not w.startswith("--") and "i" in w[1:]) for w in words[1:])


def _removed(name: str, words: Sequence[str], args: Sequence[str]) -> Set[str]:
    """The arguments rm or mv takes away: every rm argument, and mv's sources (all but
    the destination, which is the last argument unless -t names it)."""
    if name == "rm":
        return set(args)
    if name != "mv":
        return set()
    if any(w == "-t" or w.startswith(("-t", "--target-directory")) for w in words[1:]):
        return set(args)  # the destination is an option value; when unsure, all of them
    return set(args[:-1])


def _shell_writes_memory(root: Path, parts: Sequence[Any]) -> bool:
    """A write redirect (any fd) into the memory folder; tee, cp, mv, rm, truncate, ln,
    sed -i or perl -i naming a path there; dd of= into it; or rm or mv of a folder that
    holds it (D8)."""
    for part in parts:
        if any(">" in op and _names_memory(root, t, part.folder) for op, t in part.redirects):
            return True
        words = part.words
        if not words:
            continue
        name = os.path.basename(words[0])
        args = [w for w in words[1:] if not w.startswith("-")]
        if name in _SHELL_WRITERS or (name in _IN_PLACE and _sed_in_place(words)):
            removed = _removed(name, words, args)
            if any(_names_memory(root, w, part.folder, above=w in removed) for w in args):
                return True
        if name == "dd" and any(w.startswith("of=") and _names_memory(root, w[3:], part.folder) for w in args):
            return True
    return False


def nsit_subcommand(words: Sequence[str]) -> Optional[str]:
    """The nsit subcommand a parsed command runs, however nsit is called: bare, by path,
    or as `python3 … cli.py`, `python3 … bin/nsit` or `python3 -m nsit.cli`. Wrappers
    (timeout, nice, xargs, …) are already gone from a part's words (globs.WRAPPERS)."""
    if not words:
        return None
    name = os.path.basename(words[0])
    rest = list(words[1:])
    if name != "nsit":
        if not _PYTHON.match(name):
            return None
        i = 0
        while i < len(rest) and rest[i].startswith("-") and rest[i] != "-m":
            i += 2 if rest[i] in ("-W", "-X", "-c") else 1
        if i < len(rest) and rest[i] == "-m":
            if i + 1 >= len(rest) or rest[i + 1] not in ("nsit.cli", "nsit"):
                return None
            rest = rest[i + 2:]
        elif i < len(rest) and os.path.basename(rest[i]) in ("cli.py", "nsit"):
            rest = rest[i + 1:]
        else:
            return None
    return next((w for w in rest if not w.startswith("-")), None)


def _ask_reason(subs: Iterable[str]) -> Optional[str]:
    found = [s for s in dict.fromkeys(subs) if s in _ASK]
    if not found:
        return None
    return "[nsit] %s, so it needs the user's approval. Approve only if the user asked for it." % "; ".join(
        "`nsit %s` %s" % (s, _ASK[s]) for s in found)


# ---------------------------------------------------------------- breaking actions

def _breaks(root: Path, rule: Any, tool: str, target: Optional[str], parts: Sequence[Any],
            paths: Sequence[List[str]], track: Dict[str, Any]) -> List[int]:
    """Indices of the parts that break rule (0 for an edit); [] if nothing does. As
    deliver's pause decides it: forbid, or a command in scope whose requires hasn't
    succeeded since the last edit, both within the rule's paths."""
    from . import deliver, globs
    if tool in _EDITS:
        if target is None or not rule.forbid.paths:
            return []
        if rule.scope.paths and not deliver._path_hit(rule, [target]):
            return []
        return [0] if any(globs.match_path(p, target) for p in rule.forbid.paths) else []
    out = []
    for i, part in enumerate(parts):
        if rule.scope.paths and not deliver._path_hit(rule, paths[i]):
            continue
        if any(globs.match_command(c, part) for c in rule.forbid.commands):
            out.append(i)
        elif rule.requires and any(globs.match_command(c, part) for c in rule.scope.commands) and any(
                not globs.match_command(q, part) and not deliver._requires_met(root, q, i, parts, track)
                for q in rule.requires):
            out.append(i)
    return out


def _ref_exists(root: Path, ref: str) -> bool:
    if any(c in ref for c in "*?[{"):
        return True  # a glob: nothing to look for
    return os.path.lexists(os.path.join(str(root), ref))


def _recheck(root: Path, rule: Any, session: str) -> Optional[Tuple[str, str]]:
    """Live expiry recheck (git allowed). An expired rule is ended. Unclear evidence keeps
    the rule active (T08), so it may block; only a recheck that failed (git missing or
    failing, out of time, an error) reminds instead."""
    import time
    from . import expiry
    try:
        state = env.read_state(root)
        git = expiry._Git(Path(root), time.monotonic() + expiry.BUDGET)
        outcome = expiry.evaluate(root, rule, state, session=session, git=git)
        if outcome.status == expiry.EXPIRED:
            evidence = outcome.evidence or "its until condition is met"
            if expiry._end(root, rule, evidence):
                expiry._save(root, {}, [rule.id])
                return ("expired", evidence)
            failed = "it has expired, but nsit couldn't move it to history yet"  # type: Optional[str]
        elif outcome.status == expiry.UNCLEAR and outcome.evidence is None and _git_failed(rule, git):
            failed = "its end condition couldn't be rechecked"
        else:
            failed = None
        mine = expiry._obs_of(state, rule.id)
        expiry._save(root, {rule.id: mine} if mine else {})
    except Exception:  # noqa: BLE001 - the recheck failed: remind
        return ("remind", "its end condition couldn't be rechecked")
    return ("remind", failed) if failed else None


def _git_failed(rule: Any, git: Any) -> bool:
    """Whether a recheck that came back unclear did so because git failed or ran out of
    time, rather than on unclear evidence."""
    from . import expiry
    parsed = expiry.parse_until(rule.until)
    if not parsed or parsed[0] not in ("merged", "exists", "missing"):
        return False
    return git.late() or (parsed[0] == "merged" and git.rows() is None)


def _still_applies(root: Path, rule: Any, session: str) -> Optional[Tuple[str, str]]:
    """None when a block may go ahead; else ("expired", evidence) or ("remind", why not)."""
    if rule.until:
        why_not = _recheck(root, rule, session)
        if why_not is not None:
            return why_not
    if rule.source and not line_present(root, rule.source):
        return ("remind", "its line %s changed or is gone; `nsit adopt` the new line if it still holds"
                % rule.source.split(" #", 1)[0])
    if any(not _ref_exists(root, ref) for ref in rule.refs):
        return ("remind", "a file it refers to is gone")
    return None


def _block_reason(root: Path, found: Sequence[Tuple[Any, List[str]]]) -> str:
    from . import deliver
    head = ("[nsit] Blocked by never-say-it-twice: this action breaks %s that was already broken once in this "
            "project, so it is now enforced." % ("a project rule" if len(found) == 1 else "project rules"))
    lines = [deliver._line(r, todo) for r, todo in found]
    ids = ", ".join(r.id for r, _ in found)
    tail = ("Do what the rule asks instead. If the user wants an exception, ask them to approve `nsit allow %s`: "
            "it lets one such action through, in this session only." % ids)
    return "\n".join([head] + lines + [tail])


def _pre(payload: Dict[str, Any], root: Path, tool: str) -> Optional[Dict[str, Any]]:
    from . import deliver, globs
    target = None  # type: Optional[str]
    parts = []  # type: List[Any]
    ask = None  # type: Optional[str]
    if tool in _EDITS:
        target = deliver._target(payload, root)
        if target is None:
            return None
        if _in_memory(target):
            return {"decision": "deny", "reason": MEMORY_DENY}
    else:
        command = deliver._command(payload)
        if not command:
            return None
        parsed = globs.command_parts(command, deliver._cwd(payload))
        if parsed is None:  # never block on a command that can't be read; still ask before nsit writes
            m = _UNPARSED_NSIT.search(command)
            return {"decision": "ask", "reason": _ask_reason([m.group(1)])} if m else None
        parts = parsed
        ask = _ask_reason(s for s in (nsit_subcommand(p.words) for p in parts) if s)
        if _shell_writes_memory(root, parts):
            return {"decision": "deny", "reason": MEMORY_DENY}
    result = _enforce(payload, root, tool, target, parts)
    if result is not None and result.get("decision") == "deny":
        return result
    if ask:
        result = dict(result or {}, decision="ask", reason=ask)
    return result


def _active(root: Path, session: Optional[str], state: Optional[Dict[str, Any]] = None) -> List[Any]:
    from . import expiry, store, sweep
    # a rule that may hold a secret is never quoted in a deny or a pause (T11); one not yet
    # checked is still enforced, named by ID only
    memory = store.load(root)
    shown, held = sweep.split(root, memory.rules, hashes=memory.hashes)
    # which session a rule belongs to is decided before redact drops its until line
    rules = [r for r in shown if expiry.applies(r, session)] + [
        sweep.redact(h) for h in held if expiry.applies(h, session)]
    return with_written(root, rules, state)


def _enforce(payload: Dict[str, Any], root: Path, tool: str, target: Optional[str],
             parts: Sequence[Any]) -> Optional[Dict[str, Any]]:
    from . import deliver, store
    session = deliver._session(payload)
    if session is None:
        return None
    breakable = [r for r in _active(root, session) if _has_breaking(r)]
    if not any(r.enforce != "advisory" for r in breakable):
        return None
    if any(r.scope.paths for r in breakable):
        paths = [deliver._part_paths(root, p) for p in parts]
    else:
        paths = [[] for _ in parts]
    current = env.read_state(root, session)
    track = _dict(current.get("deliver"))
    every = []  # type: List[Tuple[Any, List[int]]]
    for rule in breakable:
        idx = _breaks(root, rule, tool, target, parts, paths, track)
        if idx:
            every.append((rule, idx))
    hits = [(r, idx) for r, idx in every if r.enforce != "advisory"]
    if not hits:
        return None
    agent = deliver._agent(payload)
    ready, notes = [], []  # type: List[Tuple[Any, List[str]]], List[str]
    gone = set()  # type: Set[str]
    for rule, _idx in hits:
        if rule.enforce != "block":
            continue
        why_not = _still_applies(root, rule, session)  # git allowed here, before the lock
        if why_not is None:
            ready.append((rule, deliver._breaking(root, rule, tool, target, parts, paths, track)))
        elif why_not[0] == "expired":
            gone.add(rule.id)
            notes.append("[nsit] %s has ended: %s. It no longer applies." % (deliver._cite(rule), why_not[1]))
        else:
            gone.add(rule.id)
            notes.append("[nsit] Reminder, not blocked because %s: %s" % (why_not[1], deliver._line(rule)[2:]))
    tool_use = payload.get("tool_use_id")
    tool_use = tool_use if isinstance(tool_use, str) and env.KINDS["id"](tool_use) else None
    box = {}  # type: Dict[str, Any]

    def change(state: Dict[str, Any]) -> Dict[str, Any]:
        """Decide under the lock, on the state as it is now: an exception is used up by
        one call only, and only by a call that neither a block nor a pause denies."""
        rec = _dict(state.get(KEY))
        left = _strs(rec.get(ALLOWED))
        seen = deliver.shown(state, agent)
        excused = [r for r, _ in hits if r.id not in gone and any(_same(x, r.id) for x in left)]
        # one exception covers one action: a command breaking the rule twice is denied whole
        split = [r.id for r, idx in hits if r in excused and len(idx) > 1]
        blocked = [(r, todo) for r, todo in ready if r not in excused]
        pausing = [r for r, _ in every if r.id not in seen and r not in excused]
        used = [] if blocked or pausing or split else [r.id for r in excused]
        # an excused rule whose exception waits for the retry is still denied now, so the
        # call never runs on a pause that delivery might not get to save
        held = [r.id for r in excused if r.id not in used and any(r is x for x, _ in ready)]
        left = [x for x in left if not any(_same(x, u) for u in used)]
        if left:
            rec[ALLOWED] = left
        else:
            rec.pop(ALLOWED, None)
        watch = [(r, idx) for r, idx in hits
                 if r.enforce != "block" and r.id not in gone and r.id not in used and r.id in seen]
        if watch and tool_use and not blocked and not split:
            watched = _dict(rec.get(WATCH))
            seq = (rec.get("seq") if isinstance(rec.get("seq"), int) else 0) + 1
            rec["seq"] = seq
            watched[tool_use] = {"rule_ids": [r.id for r, _ in watch], "parts": [idx for _, idx in watch],
                                 "seq": seq}
            if len(watched) > MAX_WATCH:
                order = sorted(watched, key=lambda k: _dict(watched[k]).get("seq") or 0)
                for k in order[:len(watched) - MAX_WATCH]:
                    watched.pop(k)
            rec[WATCH] = watched
        if rec:
            state[KEY] = rec
        # a blocked or excused rule counts as shown, so delivery doesn't pause for it too
        deliver._mark(deliver._track(state), agent, [r.id for r, _ in blocked] + used)
        box.update(blocked=blocked, used=used, held=held, split=split)
        return state
    try:
        env.update_state(root, change, session=session)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        box = {"blocked": ready, "used": []}  # nothing saved: no exception is used, and blocks stand
    blocked, used, held = box.get("blocked") or [], box.get("used") or [], box.get("held") or []
    split = box.get("split") or []
    for rid in used:  # used up in the session file first, then recorded (data-integrity.md)
        try:
            store.note(root, rid, "one exception approved by the user was used")
        except (store.Refused, ValueError):
            pass
        notes.append("[nsit] The exception the user approved for %s was used for this action; the next one is "
                     "enforced again." % rid)
    if blocked:
        return {"decision": "deny", "reason": _block_reason(root, blocked), "context": notes or None}
    if split:
        return {"decision": "deny", "context": notes or None, "reason": (
            "[nsit] Not run: the exception the user approved for %s covers one action, and this command does that "
            "action more than once. Run one per command: the exception lets the first through, and the others are "
            "enforced again, so ask the user before repeating it." % ", ".join(split))}
    if held:
        return {"decision": "deny", "context": notes or None, "reason": (
            "[nsit] Not run yet: the exception the user approved for %s is kept for the retry, once the other "
            "project rule paused here has been read." % ", ".join(held))}
    if not notes:
        return None
    return {"context": _fit(notes)}


def _fit(notes: Sequence[str]) -> str:
    out, total = [], 0
    for n in notes:
        if total + len(n) + 1 > BUDGET:
            out.append("[nsit] %d more notes not shown." % (len(notes) - len(out)))
            break
        out.append(n)
        total += len(n) + 1
    return "\n".join(out)


def on_pre_tool(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    tool = payload.get("tool_name")
    if tool in _EDITS:
        gate = _secret_gate(payload, root)
        if gate is not None:
            return gate
    elif tool != "Bash":
        return None
    try:
        return _pre(payload, root, tool)  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - only the secret gate fails closed
        return None


# ---------------------------------------------------------------- violations

def confirm(root: Path, rule_id: str) -> bool:
    """Record a confirmed violation: the rule becomes enforce: block. False when nothing
    changed (an advisory or already blocking rule, or no such rule)."""
    from . import store
    found = written_record(root, rule_id)
    if found is not None:
        return found[1].get("block") is not True and not found[1].get("ended") and _set_written(root, rule_id, "block")
    rule = next((r for r in store.load(root).rules if _same(r.id, rule_id)), None)
    if rule is None or rule.enforce in ("advisory", "block"):
        return False
    store.set_field(root, rule.id, "enforce", "block")
    return True


def allow(root: Path, session: str, rule_id: str) -> None:
    """Store one approved exception for rule_id in this session's file (D10)."""
    def fn(state: Dict[str, Any]) -> Dict[str, Any]:
        rec = _dict(state.get(KEY))
        have = _strs(rec.get(ALLOWED))
        if not any(_same(x, rule_id) for x in have):
            rec[ALLOWED] = have + [rule_id]
        state[KEY] = rec
        return state
    env.update_state(root, fn, session=session)


def on_post_tool(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    from . import deliver, globs
    session = deliver._session(payload)
    tool_use = payload.get("tool_use_id")
    if session is None or not isinstance(tool_use, str) or not env.KINDS["id"](tool_use):
        return None
    entry = _dict(_dict(_dict(env.read_state(root, session).get(KEY)).get(WATCH)).get(tool_use))
    if not entry:
        return None
    ids = _strs(entry.get("rule_ids"))
    idx = entry.get("parts") if isinstance(entry.get("parts"), list) else []
    tool = payload.get("tool_name")
    violated = []  # type: List[str]
    if tool in _EDITS:
        violated = ids
    elif tool == "Bash":
        command = deliver._command(payload)
        found = globs.succeeded(command, deliver._cwd(payload)) if command else None
        ok = found[1] if found is not None and not deliver._unfinished(payload) else frozenset()
        violated = [rid for rid, i in zip(ids, idx) if isinstance(i, list) and any(n in ok for n in i)]

    def drop(state: Dict[str, Any]) -> Dict[str, Any]:
        rec = _dict(state.get(KEY))
        watched = _dict(rec.get(WATCH))
        watched.pop(tool_use, None)
        if watched:
            rec[WATCH] = watched
        else:
            rec.pop(WATCH, None)
        return state
    try:
        env.update_state(root, drop, session=session)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        return None
    done = []
    for rid in violated:
        try:
            if confirm(root, rid):
                done.append(rid)
        except Exception:  # noqa: BLE001 - one rule failing doesn't stop the others
            continue
    if not done:
        return None
    return {"context": _fit(["[nsit] Rule %s was broken: this action succeeded after the rule was shown. From now "
                             "on nsit blocks its breaking actions. Tell the user; only they can approve one "
                             "exception (`nsit allow %s`)." % (rid, rid) for rid in done])}
