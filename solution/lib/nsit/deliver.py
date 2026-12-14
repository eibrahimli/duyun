"""Delivery: bring each rule back where it applies, once per agent and session, and pause
(deny once, D3) an action that would break a rule the agent hasn't been shown yet.

- SessionStart: global rules (temporary first), pending notices and a one-line status;
  on ``resume`` the same is queued for the first prompt (V4).
- UserPromptSubmit: rules whose keywords the prompt uses.
- PreToolUse: Read gets rules by path, before any edit; Edit, Write, NotebookEdit and
  Bash get scope-only matches with their result, and a pause for an unseen breaking
  action: a ``forbid`` match, or a command in a rule's ``commands`` scope while one of
  its ``requires`` commands hasn't succeeded since the last edit (O4).
- PostToolUse(Failure): track the last edit (Edit, Write, NotebookEdit, ``git add``) and
  the required commands that certainly succeeded.

A rule with ``paths`` applies only together with a path match. Rules that enforce an
instruction line (``source``) are never injected, since their file is already loaded,
and a pause cites them as FILE:LINE. The session file's ``deliver`` record holds IDs,
globs, counters and booleans only: no rule text, commands or prompts.
"""
from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:  # globs and store load only where used
    from pathlib import Path
    from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

MAIN = "main"            # shown-rules key of the main agent (subagents: "a-" + hash)
START_BUDGET = 6000      # characters of SessionStart context this module uses (limit 8000)
BUDGET = 3000            # in other hooks (limit 4000)
PROMPT_ROOM = 3600       # all of this module's prompt context, stale notices on resume included (limit 4000)
MAX_PROMPT = 20000       # characters of a prompt looked at
MAX_PROMPT_PATHS = 100   # path-like words of a prompt resolved
MAX_ARGS = 50            # path arguments of one command resolved
TITLE = 1000             # characters of a title, why or until shown (the CLI allows 300 and 1000)
_EDITS = frozenset({"Edit", "Write", "NotebookEdit"})
_TOOLS = _EDITS | {"Bash"}
_SPACE = re.compile(r"[\x00-\x1f\x7f\s]+")
_PATHISH = re.compile(r"/|\.[A-Za-z0-9]{1,8}\Z")
_STRIP = "`'\"()[]{}<>,;:!?*"
MAX_EDITED = 200        # files Claude edited, kept per session (as hashes) to judge git add
_GIT_OPTS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


# ---------------------------------------------------------------- text

def _one(text: Any, limit: int = TITLE) -> str:
    text = _SPACE.sub(" ", str(text or "")).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _stop(text: str) -> str:
    """The full stop text needs before another sentence follows it."""
    return "" if text.endswith((".", "!", "?", "…")) else "."


def _code(pattern: str) -> str:
    return "`%s`" % _one(pattern).replace("`", "'")


def _cite(rule: Any) -> str:
    """FILE:LINE for a rule that enforces an instruction line, else its ID."""
    if rule.source:
        return "%s (%s)" % (_one(rule.source.split(" #", 1)[0]), rule.id)
    return rule.id


def _satisfy(rule: Any) -> List[str]:
    out = []
    if rule.requires:
        out.append("run %s after the last edit, first, not piped" % ", ".join(_code(r) for r in rule.requires))
    if rule.forbid.commands:
        out.append("don't run %s" % ", ".join(_code(c) for c in rule.forbid.commands))
    if rule.forbid.paths:
        out.append("don't edit %s" % ", ".join(_code(p) for p in rule.forbid.paths))
    return out


def _line(rule: Any, satisfy: Optional[Sequence[str]] = None) -> str:
    """One rule in its shortest useful form: title, why and what satisfies it."""
    from . import sweep
    if rule.title == sweep.HELD:  # not yet checked for secrets (T11): its ID, nothing it says
        return "- %s: %s." % (rule.id, sweep.HELD)
    if rule.source:  # cited, never quoted
        text = "- %s." % _cite(rule)
    else:
        title = _one(rule.title)
        text = "- %s: %s%s" % (rule.id, title, _stop(title))
        if rule.why:
            why = _one(rule.why)
            text += " Why: %s%s" % (why, _stop(why))
        if rule.until:
            text += " Until: %s." % _one(rule.until)
    todo = list(satisfy) if satisfy is not None else _satisfy(rule)
    if todo:
        text += " To keep it: %s." % "; ".join(todo)
    return text


def _more(n: int, what: str = "rule") -> str:
    return "- %d more %s%s not shown; run `nsit list` to see them." % (n, what, "" if n == 1 else "s")


_CUT = " … (cut short here; `nsit list` shows it in full)"


def _fit(header: str, lines: Sequence[Tuple[str, str]], budget: int,
         more: Callable[[int], str] = _more) -> Tuple[str, List[str]]:
    """header plus the (id, line) items that fit in budget; the rest become a count. Returns
    the text and the IDs shown."""
    out, shown = [header], []
    total = len(header)
    for k, (rid, line) in enumerate(lines):
        rest = len(lines) - k - 1
        reserve = len(more(rest)) + 1 if rest else 0
        if total + 1 + len(line) + reserve > budget:
            if k == 0:  # one item too long for any budget: cut it, or it would never be shown
                room = budget - total - 1 - reserve - len(_CUT)
                if room > 40:
                    out.append(line[:room].rstrip() + _CUT)
                    shown.append(rid)
            break
        out.append(line)
        shown.append(rid)
        total += 1 + len(line)
    if len(shown) < len(lines):
        out.append(more(len(lines) - len(shown)))
    return "\n".join(out), shown


# ---------------------------------------------------------------- payload

def _session(payload: Dict[str, Any]) -> Optional[str]:
    sid = payload.get("session_id")
    return sid if isinstance(sid, str) and env._SESSION_ID.match(sid) else None


def _agent(payload: Dict[str, Any]) -> str:
    aid = payload.get("agent_id")
    if aid is None or aid == "":
        return MAIN
    text = aid if isinstance(aid, str) else repr(aid)
    return "a-" + hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _tool_input(payload: Dict[str, Any]) -> Dict[str, Any]:
    value = payload.get("tool_input")
    return value if isinstance(value, dict) else {}


def _target(payload: Dict[str, Any], root: Path) -> Optional[str]:
    from . import globs
    ti = _tool_input(payload)
    path = ti.get("file_path") or ti.get("notebook_path")
    if not isinstance(path, str) or not path:
        return None
    rel = globs.rel_path(root, path)
    return rel if rel not in (None, ".") else None


def _cwd(payload: Dict[str, Any]) -> Optional[str]:
    cwd = payload.get("cwd")
    return cwd if isinstance(cwd, str) and cwd else None


def _command(payload: Dict[str, Any]) -> Optional[str]:
    command = _tool_input(payload).get("command")
    return command if isinstance(command, str) and command else None


# ---------------------------------------------------------------- matching

def _path_hit(rule: Any, rels: Iterable[str]) -> bool:
    from . import globs
    return any(globs.match_path(g, rel) for g in rule.scope.paths for rel in rels)


def _keyword_hit(rule: Any, text: str) -> bool:
    for kw in rule.scope.keywords:
        kw = _one(kw).lower()
        if kw and re.search(r"(?<!\w)%s(?!\w)" % re.escape(kw), text):
            return True
    return False


# a quoted span starts and ends a word, so the apostrophes in "can't … what's" are no quotes
_QUOTED = re.compile(r"(?<!\w)(?:`([^`\n]+)`|\"([^\"\n]+)\"|'([^'\n]+)')(?!\w)")
_BREAK = re.compile(r"[\s()\[\]<>]+")
_ESCAPED_SPACE = "\x00"


def _prompt_words(root: Path, text: str) -> List[str]:
    """Words of a prompt that may name a path: quoted or backticked spans whole, the rest
    split on spaces and brackets (so ``[x](api/x.ts)`` gives ``api/x.ts``), with ``\\ ``
    kept as a space, a leading ``@`` dropped and the project folder taken off absolute
    paths first (it may hold spaces)."""
    base = str(root).rstrip("/") + "/"
    text = text.replace(base, "")
    words = []  # type: List[str]
    for m in _QUOTED.finditer(text):
        words.append(next(g for g in m.groups() if g is not None))
    rest = _QUOTED.sub(" ", text).replace("\\ ", _ESCAPED_SPACE)
    words += [w.replace(_ESCAPED_SPACE, " ") for w in _BREAK.split(rest)]
    out = []
    for word in words:
        word = word.strip(_STRIP).rstrip(".").lstrip("@").strip(_STRIP)
        if word:
            out.append(word)
    return out


def _prompt_paths(root: Path, text: str) -> List[str]:
    from . import globs
    out = []
    for word in _prompt_words(root, text):
        if "://" in word or not _PATHISH.search(word):
            continue
        rel = globs.rel_path(root, word)
        if rel not in (None, "."):
            out.append(rel)  # type: ignore[arg-type]
        if len(out) >= MAX_PROMPT_PATHS:
            break
    return out


def _part_paths(root: Path, part: Any) -> List[str]:
    """The project paths a command works on: its folder and its arguments (as paths)."""
    import os
    from . import globs
    out = []
    folder = part.folder
    if folder is not None:
        rel = globs.rel_path(root, folder)
        if rel not in (None, "."):
            out.append(rel)
    words = [w for w in part.words[1:] if w and not w.startswith("-") and globs.SUBSTITUTED not in w]
    words += [t for _, t in part.redirects]
    for word in words[:MAX_ARGS]:
        if word.startswith("/"):
            full = word
        elif folder is not None:
            full = os.path.join(folder, word)
        else:
            continue
        rel = globs.rel_path(root, full)
        if rel not in (None, "."):
            out.append(rel)
    return out


def _is_git_add(part: Any) -> bool:
    words = part.words
    if not words or words[0] != "git":
        return False
    k = 1
    while k < len(words) and words[k].startswith("-"):
        k += 2 if words[k] in _GIT_OPTS_WITH_VALUE else 1
    return k < len(words) and words[k] in ("add", "stage")


def _edited_key(rel: str) -> str:
    """State key for "Claude edited rel with its own tools in this session": a hash, so state
    keeps no path."""
    return hashlib.sha256(("edited\0%s" % rel).encode("utf-8", "surrogateescape")).hexdigest()


def _note_edited(rec: Dict[str, Any], rel: str) -> None:
    have = rec.get("edited_hashes") if isinstance(rec.get("edited_hashes"), list) else []
    key = _edited_key(rel)
    rec["edited_hashes"] = ([k for k in have if k != key] + [key])[-MAX_EDITED:]


def _stages_new(root: Path, part: Any, track: Dict[str, Any]) -> bool:
    """Whether git add part can stage content no tracked edit covers (O4). Staging only plain
    file paths that Claude edited with Edit, Write or NotebookEdit in this session adds
    nothing new, because those edits already count. Options, globs, folders, variables and
    any other file count as an edit."""
    import os
    from . import globs
    if not _is_git_add(part):
        return False
    words = list(part.words)
    k = 1
    while words[k].startswith("-"):
        k += 2 if words[k] in _GIT_OPTS_WITH_VALUE else 1
    if k != 1 or part.folder is None:
        return True  # git -C DIR add ...: a folder of its own
    edited = track.get("edited_hashes")
    edited = set(edited) if isinstance(edited, list) else set()
    paths = words[k + 1:]
    if paths[:1] == ["--"]:
        paths = paths[1:]
    elif "--" in paths:
        return True
    if not paths:
        return True
    for word in paths:
        if word.startswith("-") or any(c in word for c in "*?[]$`\\:~") or not word.strip():
            return True
        rel = globs.rel_path(root, word if word.startswith("/") else os.path.join(part.folder, word))
        if rel in (None, ".") or _edited_key(rel) not in edited:
            return True
    return False


def _done_key(root: Path, req: str, folder: Optional[str]) -> Optional[str]:
    """State key for "required command req succeeded in this folder": a hash, because a
    hand-written requires glob may hold a secret. None when the folder is unknown."""
    from . import globs
    if folder is None:
        return None
    rel = globs.rel_path(root, folder)
    where = rel if rel is not None else "abs:" + folder
    return hashlib.sha256(("done\0%s\0%s" % (req, where)).encode("utf-8", "surrogateescape")).hexdigest()


def _requires_met(root: Path, req: str, i: int, parts: Sequence[Any], track: Dict[str, Any]) -> bool:
    """Whether required command glob ``req`` succeeded after the last edit before part i,
    in the same folder: earlier in the same && chain (Part.needs), or in an earlier tool
    call."""
    from . import globs
    edits = [j for j in range(i) if _stages_new(root, parts[j], track)]
    last = max(edits) if edits else None
    folder = parts[i].folder
    if folder is not None and any(globs.match_command(req, parts[j]) and parts[j].folder == folder
                                  and (last is None or j > last) for j in parts[i].needs):
        return True
    if edits:
        return False
    edit_seq = track.get("last_edit_seq")
    if not isinstance(edit_seq, int):
        return True  # no edit this session and nothing staged before it
    done = track.get("done_seq_by_hash")
    key = _done_key(root, req, folder)
    seq = done.get(key) if isinstance(done, dict) and key is not None else None
    return isinstance(seq, int) and seq > edit_seq


# ---------------------------------------------------------------- state

def _track(state: Dict[str, Any]) -> Dict[str, Any]:
    rec = state.get("deliver")
    if not isinstance(rec, dict):
        rec = {}
        state["deliver"] = rec
    return rec


def shown(state: Dict[str, Any], agent: str) -> Set[str]:
    """IDs of the rules shown to this agent in this session (also for T09)."""
    rec = state.get("deliver")
    by_agent = rec.get("shown_ids_by_agent") if isinstance(rec, dict) else None
    ids = by_agent.get(agent) if isinstance(by_agent, dict) else None
    return {x for x in ids if isinstance(x, str)} if isinstance(ids, list) else set()


def _mark(rec: Dict[str, Any], agent: str, ids: Iterable[str]) -> None:
    by_agent = rec.get("shown_ids_by_agent")
    if not isinstance(by_agent, dict):
        by_agent = rec["shown_ids_by_agent"] = {}
    have = by_agent.get(agent) if isinstance(by_agent.get(agent), list) else []
    by_agent[agent] = list(have) + [i for i in ids if i not in have]


def _update(root: Path, session: str, change: Callable[[Dict[str, Any]], Any]) -> Any:
    """Apply change to the deliver record under the state lock; its result, or None when
    the state can't be saved (nothing is then shown as seen, so nothing pauses)."""
    box = []  # type: List[Any]

    def fn(state: Dict[str, Any]) -> Dict[str, Any]:
        box.append(change(_track(state)))
        return state
    try:
        env.update_state(root, fn, session=session)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        return None
    return box[0] if box else None


def _stopped(root: Path) -> List[str]:
    """IDs of interrupted writes that recovery stopped: store notices them on every load
    until a hook has shown them once."""
    from . import store
    ids = env.read_state(root).get(store.STOPPED)
    return [x for x in ids if isinstance(x, str)] if isinstance(ids, list) else []


def _clear_stopped(root: Path, ids: Sequence[str]) -> None:
    from . import store
    if not ids:
        return

    def fn(state: Dict[str, Any]) -> Dict[str, Any]:
        left = [x for x in state.get(store.STOPPED) or [] if x not in ids]
        if left:
            state[store.STOPPED] = left
        else:
            state.pop(store.STOPPED, None)
        return state
    try:
        env.update_state(root, fn)
    except (env.Unsafe, ValueError, OSError, RuntimeError):
        pass


def _rules(root: Path, session: Optional[str]) -> Tuple[List[Any], List[str]]:
    """Active rules, without another session's `until: session` rules (T08) and only those
    the secret sweep lets Claude see (T11)."""
    from . import expiry, store, sweep
    memory = store.load(root)
    return ([r for r in sweep.visible(root, memory.rules, hashes=memory.hashes) if expiry.applies(r, session)],
            list(memory.notices))


# ---------------------------------------------------------------- SessionStart and prompts

def _staged(root: Path) -> bool:
    if not env.repo_info(root).is_repo:
        return False
    out = env.run_git(root, "diff", "--cached", "--name-only", "-z", "--no-renames", "--", ".")
    return bool(out)


def _globals(rules: Sequence[Any]) -> List[Any]:
    found = [r for r in rules if r.scope.is_global and not r.source]
    return [r for r in found if r.kind == "temporary"] + [r for r in found if r.kind != "temporary"]


def _status(rules: Sequence[Any], n_global: int) -> str:
    perm = sum(1 for r in rules if r.kind != "temporary")
    text = "[nsit] never-say-it-twice project memory: %d rule%s (%d permanent, %d temporary)." % (
        len(rules), "" if len(rules) == 1 else "s", perm, len(rules) - perm)
    if n_global:
        text += " Global rules follow;"
    else:
        text += " No global rules;"
    return text + " the others arrive when their paths, commands or keywords come up. `nsit list` shows all."


def _more_notices(n: int) -> str:
    return "- %d more notice%s not shown; run `nsit list` to see them." % (n, "" if n == 1 else "s")


def _notices(notices: Sequence[str], budget: int) -> str:
    """Pending notices within budget, as one block; the rest become a count."""
    text, _ = _fit("[nsit] Notices:", [("", "- " + _one(n, budget)) for n in notices], budget, _more_notices)
    return text


def _start_items(rules: Sequence[Any], notices: Sequence[str], keep: Optional[Set[str]],
                 budget: int) -> Tuple[List[str], List[str]]:
    """Status, notices and global rules (only IDs in keep, if given) within budget."""
    if not rules and not notices:
        return [], []
    glob = [r for r in _globals(rules) if keep is None or r.id in keep]
    items = [_status(rules, len(glob))]
    if notices:
        items.append(_notices(notices, budget // 3))
    used = sum(len(x) + 2 for x in items)
    ids = []  # type: List[str]
    if glob:
        text, ids = _fit("[nsit] Global project rules:", [(r.id, _line(r)) for r in glob], max(budget - used, 200))
        items.append(text)
    return items, ids


def on_session_start(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    session = _session(payload)
    source = payload.get("source")
    stopped = _stopped(root)
    rules, notices = _rules(root, session)
    items, ids = _start_items(rules, notices, None, START_BUDGET)
    if session is not None:
        checked = env.read_state(root, session).get("deliver", {})
        staged = None
        if not (isinstance(checked, dict) and checked.get("start_checked")):
            staged = _staged(root)  # git before the lock

        def change(rec: Dict[str, Any]) -> None:
            if source != "resume":
                rec["shown_ids_by_agent"] = {}
            if staged is not None and not rec.get("start_checked"):
                rec["start_checked"] = True
                if staged and not isinstance(rec.get("last_edit_seq"), int):
                    rec["last_edit_seq"] = 0  # an edit made before the session
                    rec.setdefault("seq", 0)
            if ids:
                _mark(rec, MAIN, ids)
            if source == "resume":
                rec["resume_ids"] = list(ids)
                rec["resume_pending"] = True
        _update(root, session, change)
    if source != "resume":  # on resume the first prompt shows them again, then clears them
        _clear_stopped(root, stopped)
    if not items:
        return None
    result = {"context": "\n\n".join(items)}  # type: Dict[str, Any]
    if notices:
        result["notice"] = _notices(notices, START_BUDGET // 3)
    return result


def on_prompt(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    session = _session(payload)
    if session is None:
        return None
    prompt = payload.get("prompt")
    prompt = prompt[:MAX_PROMPT] if isinstance(prompt, str) else ""
    text = " ".join(prompt.lower().split())  # a keyword may wrap across lines
    stopped = _stopped(root)
    rules, notices = _rules(root, session)
    rec = env.read_state(root, session).get("deliver")
    rec = rec if isinstance(rec, dict) else {}
    pending = rec.get("resume_pending") is True
    hits = [r for r in rules if not r.scope.is_global and not r.source and r.scope.keywords
            and _keyword_hit(r, text)]
    if hits and any(r.scope.paths for r in hits):
        rels = _prompt_paths(root, prompt)
        hits = [r for r in hits if not r.scope.paths or _path_hit(r, rels)]
    if not hits and not pending:
        return None

    def change(rec: Dict[str, Any]) -> List[str]:
        items = []
        budget = BUDGET
        if rec.get("resume_pending") is True:
            queued = rec.get("resume_ids")
            keep = {x for x in queued if isinstance(x, str)} if isinstance(queued, list) else set()
            items, _ = _start_items(rules, notices, keep, BUDGET * 2 // 3)
            rec["resume_pending"] = False
            rec["resume_ids"] = []
            budget -= sum(len(x) + 2 for x in items)
        seen = shown({"deliver": rec}, MAIN)
        new = [r for r in hits if r.id not in seen]
        if new:
            block, ids = _fit("[nsit] Project rules for this request:", [(r.id, _line(r)) for r in new],
                              max(budget, 300))
            items.append(block)
            _mark(rec, MAIN, ids)
        return items

    items = _update(root, session, change)
    if pending and items is not None:
        _clear_stopped(root, stopped)
        items = items + _stale_resume(root, session, PROMPT_ROOM - sum(len(x) + 2 for x in items))
    return {"context": "\n\n".join(items)} if items else None


def _stale_resume(root: Path, session: str, budget: int) -> List[str]:
    """Stale-reference notices SessionStart gave on resume, repeated once (V4, T10)."""
    try:
        from . import stale
        text = stale.resume_notice(root, session, min(budget, stale.BUDGET))
    except Exception:  # a failed check never costs the rules already found
        return []
    return [text] if text else []


# ---------------------------------------------------------------- tools

def _breaking(root: Path, rule: Any, tool: str, target: Optional[str], parts: Sequence[Any],
              paths: Sequence[List[str]], track: Dict[str, Any]) -> List[str]:
    """What this action breaks in the rule, as what would satisfy it; [] if nothing."""
    from . import globs
    if tool in _EDITS:
        if target is None or not rule.forbid.paths:
            return []
        if rule.scope.paths and not _path_hit(rule, [target]):
            return []
        hit = [p for p in rule.forbid.paths if globs.match_path(p, target)]
        return ["don't edit %s" % ", ".join(_code(p) for p in hit)] if hit else []
    out = []  # type: List[str]
    for i, part in enumerate(parts):
        if rule.scope.paths and not _path_hit(rule, paths[i]):
            continue
        for c in rule.forbid.commands:
            if globs.match_command(c, part):
                text = "don't run %s" % _code(c)
                if text not in out:
                    out.append(text)
        if rule.requires and any(globs.match_command(c, part) for c in rule.scope.commands):
            for req in rule.requires:
                if globs.match_command(req, part):
                    continue  # the required command itself
                if not _requires_met(root, req, i, parts, track):
                    text = ("run %s first: it hasn't succeeded since the last edit (run it alone or "
                            "before `&&`, not piped: a pipe hides whether it succeeded)" % _code(req))
                    if text not in out:
                        out.append(text)
    return out


def _scope_hit(rule: Any, tool: str, target: Optional[str], parts: Sequence[Any],
               paths: Sequence[List[str]]) -> bool:
    from . import globs
    if rule.scope.is_global:
        return False  # delivered at SessionStart
    if tool == "Read" or tool in _EDITS:
        return target is not None and _path_hit(rule, [target])
    if rule.scope.paths:
        return any(_path_hit(rule, rels) for rels in paths)
    return any(globs.match_command(c, p) for c in rule.scope.commands for p in parts)


def _more_paused(n: int) -> str:
    return "- %d more rule%s also appl%s: the retry pauses again to show %s." % (
        n, "" if n == 1 else "s", "ies" if n == 1 else "y", "it" if n == 1 else "them")


def _pause_reason(found: Sequence[Tuple[Any, List[str]]]) -> Tuple[str, List[str]]:
    """The deny reason and the IDs it lists: every rule in full if they fit, else every
    rule in short form (ID and what satisfies it), else as many as fit, the rest counted.
    Only listed rules count as shown, so the rest pause again."""
    head = ("[nsit] Paused once by never-say-it-twice: this action would break %s not shown yet in this "
            "session. Read %s; if the action still fits, retry it, otherwise do what %s asks." % (
                "a project rule" if len(found) == 1 else "%d project rules" % len(found),
                "it" if len(found) == 1 else "them", "it" if len(found) == 1 else "each")
            )
    full = [(r.id, _line(r, todo)) for r, todo in found]
    if len(head) + sum(1 + len(x) for _, x in full) <= BUDGET:
        return "\n".join([head] + [x for _, x in full]), [r.id for r, _ in found]
    short = [(r.id, "- %s: %s." % (_cite(r), "; ".join(todo))) for r, todo in found]
    return _fit(head, short, BUDGET, _more_paused)


def on_pre_tool(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    from . import globs
    tool = payload.get("tool_name")
    session = _session(payload)
    if session is None or not isinstance(tool, str) or (tool != "Read" and tool not in _TOOLS):
        return None
    rules, _ = _rules(root, session)
    from . import enforce
    rules = enforce.with_written(root, rules)  # derived written rules pause too (T09)
    if not rules:
        return None
    target = None  # type: Optional[str]
    parts = []  # type: List[Any]
    paths = []  # type: List[List[str]]
    if tool == "Bash":
        command = _command(payload)
        parsed = globs.command_parts(command, _cwd(payload)) if command else None
        if not parsed:
            return None  # never pause or match on a command that can't be read
        parts = parsed
        if any(r.scope.paths for r in rules):  # resolving paths costs a realpath per word
            paths = [_part_paths(root, p) for p in parts]
        else:
            paths = [[] for _ in parts]
    else:
        target = _target(payload, root)
        if target is None:
            return None
    scoped = [r for r in rules if _scope_hit(r, tool, target, parts, paths)]
    may_break = [] if tool == "Read" else [r for r in rules if r.forbid.paths or r.forbid.commands or r.requires]
    if not scoped and not may_break:
        return None
    agent = _agent(payload)

    def decide(rec: Dict[str, Any]) -> Tuple[List[Tuple[Any, List[str]]], List[Any]]:
        seen = shown({"deliver": rec}, agent)
        pause = []
        for r in may_break:
            if r.id in seen:
                continue
            todo = _breaking(root, r, tool, target, parts, paths, rec)  # type: ignore[arg-type]
            if todo:
                pause.append((r, todo))
        if pause:
            return pause, []
        return [], [r for r in scoped if r.id not in seen and not r.source]

    current = env.read_state(root, session).get("deliver")
    pause, context = decide(dict(current) if isinstance(current, dict) else {})
    if not pause and not context:
        return None

    def change(rec: Dict[str, Any]) -> Tuple[List[Tuple[Any, List[str]]], str]:
        pause, context = decide(rec)
        if pause:
            text, ids = _pause_reason(pause)
            _mark(rec, agent, ids)
            return pause, text
        if not context:
            return [], ""
        what = "this file" if tool in _EDITS or tool == "Read" else "this command"
        text, ids = _fit("[nsit] Project rules for %s:" % what, [(r.id, _line(r)) for r in context], BUDGET)
        _mark(rec, agent, ids)
        return [], text

    done = _update(root, session, change)
    if not done:
        return None
    pause, text = done
    if pause:
        return {"decision": "deny", "reason": text}
    return {"context": text} if text else None


def _requires(rules: Sequence[Any]) -> List[str]:
    out = []  # type: List[str]
    for r in rules:
        for req in r.requires:
            if req not in out:
                out.append(req)
    return out


def _record_edit(rec: Dict[str, Any]) -> None:
    seq = rec.get("seq") if isinstance(rec.get("seq"), int) else 0
    rec["seq"] = rec["last_edit_seq"] = seq + 1


def _unfinished(payload: Dict[str, Any]) -> bool:
    """A Bash call run in the background or interrupted: PostToolUse may come before it ends."""
    if _tool_input(payload).get("run_in_background") is True:
        return True
    resp = payload.get("tool_response")
    return isinstance(resp, dict) and (resp.get("interrupted") is True or bool(resp.get("backgroundTaskId")))


def on_post_tool(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    from . import globs
    tool = payload.get("tool_name")
    session = _session(payload)
    if session is None or not isinstance(tool, str):
        return None
    if tool in _EDITS:
        rel = _target(payload, root)
        if rel is not None:  # edits outside the project don't count
            _update(root, session, lambda rec: (_record_edit(rec), _note_edited(rec, rel)))
        return None
    command = _command(payload) if tool == "Bash" else None
    found = globs.succeeded(command, _cwd(payload)) if command else None
    if not found:
        return None
    parts, ok = found
    unfinished = _unfinished(payload)
    if unfinished:
        ok = frozenset()  # started in the background or interrupted: its status proves nothing
    # a git add after || ran only if what came before failed: count it when proven, or
    # when the status proves nothing either way
    adds = [i for i, p in enumerate(parts)
            if _is_git_add(p) and (p.joiner != "||" or i in ok or unfinished)]
    reqs = _requires(_rules(root, session)[0]) if ok else []
    done = []  # type: List[Tuple[int, List[str]]]
    for i in sorted(ok):
        keys = [_done_key(root, q, parts[i].folder) for q in reqs if globs.match_command(q, parts[i])]
        keys = [k for k in keys if k is not None]
        if keys:
            done.append((i, keys))
    if not adds and not done:
        return None

    def change(rec: Dict[str, Any]) -> None:
        by_hash = rec.get("done_seq_by_hash") if isinstance(rec.get("done_seq_by_hash"), dict) else {}
        news = [i for i in adds if _stages_new(root, parts[i], rec)]
        events = sorted([(i, None) for i in news] + done, key=lambda e: e[0])  # type: ignore[arg-type]
        for _, keys in events:
            if keys is None:
                _record_edit(rec)
            else:
                rec["seq"] = (rec.get("seq") if isinstance(rec.get("seq"), int) else 0) + 1
                for k in keys:
                    by_hash[k] = rec["seq"]
        rec["done_seq_by_hash"] = by_hash
    _update(root, session, change)
    return None


def on_failure(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    """A failed command may still have staged changes before it failed: count it as an edit."""
    from . import globs
    session = _session(payload)
    command = _command(payload) if payload.get("tool_name") == "Bash" and session else None
    parts = globs.command_parts(command, _cwd(payload)) if command and session else None
    if parts and any(_is_git_add(p) for p in parts):
        def change(rec: Dict[str, Any]) -> None:
            if any(_stages_new(root, p, rec) for p in parts):
                _record_edit(rec)
        _update(root, session, change)  # type: ignore[arg-type]
    return None
