"""Capture: nudge toward the remember skill, record failure signatures, spot confirmed
fixes and, at Stop, ask once per prompt for what went unrecorded (D7, V5).

Session state (``capture`` in the session file) holds only hashes and booleans for the
current prompt: no command text, arguments or output.
"""
from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:  # globs and secrets load only where used: prompts and Stop skip them
    from pathlib import Path
    from . import globs
    from typing import Any, Dict, List, Optional, Sequence, Tuple

NUDGE = ("[nsit] This prompt may state a rule, decision, correction or lesson for this project. If it does, "
         "record it now with the never-say-it-twice:remember skill; if it doesn't, ignore this note.")

MAX_SCAN = 20000        # characters of a prompt looked at
MAX_LINE = 300          # longer lines are pasted data
MAX_PARAGRAPH = 8       # paragraphs with more lines are pasted blocks
MAX_FAILURES = 20       # per prompt

_CUE = re.compile(
    r"\b(?:from now on|always|never|don'?t|do not|stop \w+ing|instead|we(?: have|'ve)? (?:decided|agreed)"
    r"|until|for now|because|no[,.!]?\s+use|that'?s wrong|that is wrong)\b", re.I)
_FENCE = re.compile(r"(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_BULLET = re.compile(r"\s{0,3}(?:[-*+]|\d{1,2}[.)])\s+\S.{0,118}\Z")  # a short list item
_DROPPED = "\x00"
_EXIT = re.compile(r"Exit code (\d{1,3})\b")
_PLAIN = re.compile(r"[A-Za-z][A-Za-z0-9_:-]{0,63}\Z")
_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?\Z")

# Parts that don't do the job themselves, and output filters after a pipe.
_SKIP = frozenset({"cd", "pushd", "popd", "export", "set", "unset", "source", ".", "true", ":", "echo",
                   "printf", "sleep", "wait"})
_FILTERS = frozenset({"head", "tail", "grep", "egrep", "fgrep", "rg", "sort", "uniq", "less", "more", "cat",
                      "tee", "wc", "awk", "sed", "cut", "tr", "jq", "column"})
_PMS = frozenset({"npm", "pnpm", "yarn", "bun"})
_INFO = frozenset({"--version", "-V", "--help", "-h", "help", "version"})
_EDITS = frozenset({"Edit", "Write", "NotebookEdit"})
_WRITES = frozenset({"add", "replace", "end", "adopt", "allow", "keep", "breach"})


# ---------------------------------------------------------------- cues

def _prose(text: str) -> str:
    """The prompt without fenced or indented code, long lines and long pasted blocks."""
    text = text[:MAX_SCAN].replace("’", "'")
    kept = []  # type: List[str]
    fence = None  # type: Optional[str]
    for line in text.splitlines():
        s = line.lstrip()
        if fence is not None:
            if s.startswith(fence):
                fence = None
            continue
        m = _FENCE.match(s)
        if m:
            fence = m.group(1)
            continue
        if line.startswith(("    ", "\t")) or len(line) > MAX_LINE:
            kept.append(_DROPPED)  # not blank: it still counts toward its paragraph's length
            continue
        kept.append(line)
    out = []
    for p in "\n".join(kept).split("\n\n"):
        lines = [x for x in p.split("\n") if x.strip()]
        if len(lines) <= MAX_PARAGRAPH or all(_BULLET.match(x) for x in lines[1:]):
            out.append(p.replace(_DROPPED, ""))
    return _INLINE_CODE.sub(" ", "\n\n".join(out))


def has_cue(prompt: str) -> bool:
    """Whether the prompt's own words read like a decision, correction or lesson."""
    return bool(_CUE.search(_prose(prompt)))


# ---------------------------------------------------------------- commands

def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogateescape")).hexdigest()


def _candidates(parts: Sequence[globs.Part]) -> List[List[str]]:
    """Words of the parts that do the job: no cd/echo, output filters or shell -c wrappers."""
    from . import globs
    out = []
    for p in parts:
        words = list(p.words)
        if not words or words[0] in _SKIP or words[0] == "eval" or (
                words[0] in globs.SHELLS and any(w.startswith("-") and "c" in w[1:] for w in words[1:2])):
            continue
        if p.joiner == "|" and words[0] in _FILTERS:
            continue
        out.append(words)
    return out


def _job(words: Sequence[str]) -> Tuple[str, Optional[str], bool]:
    """(family, job word, info-only) of one command: the executable it really runs (python
    -m X, npx X, pnpm exec X, uv run X), with the JS package managers as one family, and
    its subcommand, script or target if that is a plain word."""
    exe, args = words[0], list(words[1:])
    eff = exe
    if _PYTHON.match(exe) and len(args) >= 2 and args[0] == "-m":
        eff, args = args[1], args[2:]
    elif exe in ("npx", "bunx") or (exe in _PMS and args[:1] in (["exec"], ["dlx"])) or (
            exe in ("uv", "poetry", "pipenv") and args[:1] == ["run"]):
        if exe not in ("npx", "bunx"):
            args = args[1:]
        while args and args[0].startswith("-"):
            args = args[1:]
        if args:
            eff, args = args[0].rsplit("/", 1)[-1], args[1:]
    elif exe in _PMS and args[:1] in (["run"], ["run-script"]):
        args = args[1:]
    job = args[0] if args and _PLAIN.match(args[0]) else None
    info = any(a in _INFO for a in args)
    return ("js" if eff in _PMS else eff), job, info


def _keys(words: Sequence[str]) -> Dict[str, Any]:
    """What a later command is compared on. No hash covers the other arguments, which may
    hold a password the secret check can't see: a different command is a different
    executable or a different number of arguments."""
    family, job, _ = _job(words)
    return {"job_hash": _hash("job", family, job or ""), "exe_hash": _hash("exe", words[0]),
            "arg_count": len(words) - 1, "jobless": job is None}


def _matches(failed: Dict[str, Any], words: Sequence[str]) -> bool:
    """A different command doing the same job: same subcommand, script or target, or the
    failed executable run another way. Info commands never count."""
    if "job_hash" not in failed or _job(words)[2]:
        return False
    keys = _keys(words)
    if keys["job_hash"] != failed["job_hash"]:
        return False
    other_exe = keys["exe_hash"] != failed["exe_hash"]
    return other_exe or (not failed["jobless"] and keys["arg_count"] != failed["arg_count"])


def _record(command: str, error: str, cwd: Optional[str],
            root: Path) -> Optional[Tuple[Tuple[str, int, Optional[str]], Dict[str, Any]]]:
    """The failure's signature and its stored record, or None when it is unclear or the
    secret check fails. A command holding a secret keeps only the signature (never a fix)."""
    from . import globs, secrets
    m = _EXIT.match(error or "")
    parts = globs.command_parts(command, cwd) if m else None
    cands = _candidates(parts or [])
    if len(cands) != 1:
        return None
    words = cands[0]
    exe = words[0]
    arg = words[1] if len(words) > 1 and _PLAIN.match(words[1]) else None
    sig = (exe, int(m.group(1)), arg)  # type: ignore[union-attr]
    verdict = secrets.check([" ".join(words)], root)
    if verdict.status == secrets.FAILED:
        return None
    if verdict.status == secrets.CLEAN:
        record = _keys(words)
    else:
        if secrets.check([exe], root).status != secrets.CLEAN:
            return None
        if arg is not None:
            status = secrets.check([arg], root).status
            if status == secrets.FAILED:
                return None
            if status == secrets.SECRET:
                arg = None
        sig = (exe, sig[1], arg)
        record = {}
    record["sig"] = _hash("sig", exe, str(sig[1]), arg or "")
    return sig, record


def signature(command: str, error: str, cwd: Optional[str], root: Path) -> Optional[Tuple[str, int, Optional[str]]]:
    """(executable, exit code, first argument if a plain word that passes the secret check),
    or None if the failing command is unclear or the check fails."""
    found = _record(command, error, cwd, root)
    return found[0] if found else None


def fixes(failed: str, passed: str, cwd: Optional[str]) -> bool:
    """Whether ``passed`` succeeding after ``failed`` failed is a confirmed fix (no secret
    check: for tests and callers that hold no secret)."""
    from . import globs
    f = _candidates(globs.command_parts(failed, cwd) or [])
    p = _candidates(globs.command_parts(passed, cwd) or [])
    return len(f) == 1 and any(_matches(_keys(f[0]), words) for words in p)


# ---------------------------------------------------------------- state

def _session(payload: Dict[str, Any]) -> Optional[str]:
    sid = payload.get("session_id")
    return sid if isinstance(sid, str) and sid else None


def _prompt(payload: Dict[str, Any]) -> Optional[str]:
    pid = payload.get("prompt_id")
    return _hash("prompt", pid) if isinstance(pid, str) and pid else None


def _agent(payload: Dict[str, Any]) -> str:
    aid = payload.get("agent_id")
    return _hash("agent", aid if isinstance(aid, str) else "")


def _current(state: Dict[str, Any], prompt: Optional[str]) -> Dict[str, Any]:
    """This prompt's capture record (a new one when the stored one is older)."""
    cap = state.get("capture")
    if not isinstance(cap, dict):
        cap = {}
    if prompt is not None and cap.get("prompt_hash") != prompt:
        cap = {"prompt_hash": prompt}
    return cap


def _save(root: Path, session: str, prompt: Optional[str], change: Any) -> None:
    def fn(state: Dict[str, Any]) -> Dict[str, Any]:
        cap = _current(state, prompt)
        change(cap)
        state["capture"] = cap
        return state
    env.update_state(root, fn, session=session)


def _bash(payload: Dict[str, Any]) -> Optional[Tuple[str, Optional[str]]]:
    if payload.get("tool_name") != "Bash":
        return None
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command:
        return None
    cwd = payload.get("cwd")
    return command, (cwd if isinstance(cwd, str) and cwd else None)


def reason(cue: bool, fix: bool) -> str:
    """The Stop message: Claude reads it, and the user sees it as a hook problem (V5)."""
    what = []
    if cue:
        what.append("an instruction that sounds like a lasting rule")
    if fix:
        what.append("a failed command that a different command fixed")
    if cue and fix:
        then = "record them with the remember skill, the fix as an advisory lesson, or say briefly why not"
    elif fix:
        then = "record it as an advisory lesson with the remember skill, or say briefly why not"
    else:
        then = "record it with the remember skill, or say briefly why it is not a rule"
    return "never-say-it-twice: nothing was recorded yet for %s. Claude will now %s." % (" and for ".join(what), then)


# ---------------------------------------------------------------- handlers

def on_prompt(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    session = _session(payload)
    text = payload.get("prompt")
    cue = isinstance(text, str) and has_cue(text)
    prompt = _prompt(payload)
    if session is not None and (cue or (prompt is None and "capture" in env.read_state(root, session))):
        def change(cap: Dict[str, Any]) -> None:
            cap.clear()
            if prompt is not None:
                cap["prompt_hash"] = prompt
            if cue:
                cap["cue"] = True
        try:
            _save(root, session, prompt, change)
        except Exception:  # noqa: BLE001 - the nudge doesn't depend on state; the backstop does
            pass
    return {"context": NUDGE} if cue else None


def on_failure(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    bash = _bash(payload)
    session = _session(payload)
    if bash is None or session is None or payload.get("is_interrupt") is True:
        return None
    error = payload.get("error")
    found = _record(bash[0], error if isinstance(error, str) else "", bash[1], root)
    if found is None:
        return None
    record = dict(found[1], agent_hash=_agent(payload))

    def change(cap: Dict[str, Any]) -> None:
        failures = cap.get("failures") if isinstance(cap.get("failures"), list) else []
        cap["failures"] = (failures + [record])[-MAX_FAILURES:]
    _save(root, session, _prompt(payload), change)
    return None


def on_post_tool(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    session = _session(payload)
    if session is None:
        return None
    prompt = _prompt(payload)
    cap = _current(env.read_state(root, session), prompt)
    if not (cap.get("cue") or cap.get("fix") or cap.get("failures")):
        return None
    agent = _agent(payload)
    if payload.get("tool_name") in _EDITS:  # a later success is the edit's doing, not another command's
        if any(isinstance(f, dict) and f.get("agent_hash") == agent for f in cap.get("failures") or []):
            def edited(c: Dict[str, Any]) -> None:
                c["failures"] = [f for f in c.get("failures") or [] if f.get("agent_hash") != agent]
            _save(root, session, prompt, edited)
        return None
    bash = _bash(payload)
    if bash is None:
        return None
    from . import globs
    parts = globs.command_parts(bash[0], bash[1])
    if not parts:
        return None
    if any(p.words[:1] == ["nsit"] and len(p.words) > 1 and p.words[1] in _WRITES for p in parts):
        if cap.get("cue") or cap.get("fix"):
            def wrote(c: Dict[str, Any]) -> None:
                c["cue"] = c["fix"] = False
            _save(root, session, prompt, wrote)
        return None
    failures = [f for f in cap.get("failures") or [] if isinstance(f, dict) and f.get("agent_hash") == agent]
    if not failures:
        return None
    commands = _candidates(parts)
    fixed = [f["sig"] for f in failures if any(_matches(f, words) for words in commands)]
    if fixed:
        def change(c: Dict[str, Any]) -> None:
            c["fix"] = True
            c["failures"] = [f for f in c.get("failures") or [] if f.get("sig") not in fixed]
        _save(root, session, prompt, change)
    return None


def on_stop(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    session = _session(payload)
    if session is None or payload.get("stop_hook_active") is True:
        return None
    prompt = _prompt(payload)
    cap = _current(env.read_state(root, session), prompt)
    cue, fix = cap.get("cue") is True, cap.get("fix") is True
    if cap.get("blocked") or not (cue or fix):
        return None

    def change(c: Dict[str, Any]) -> None:
        c["blocked"] = True
    _save(root, session, prompt, change)
    return {"decision": "block", "reason": reason(cue, fix)}
