"""Capture: nudge toward the remember skill, record failure signatures, spot confirmed
fixes and, at Stop, ask once per prompt for what went unrecorded (D7, V5).

Session state (``capture`` in the session file) holds only hashes, counts and booleans
for the current prompt: no command text, arguments or output.
"""
from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING

from . import env

if TYPE_CHECKING:  # globs, secrets and similar load only where used: prompts and Stop skip them
    from pathlib import Path
    from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

NUDGE = ("[nsit] This prompt may state a rule, decision, correction or lesson for this project. If it does, "
         "record it now with the never-say-it-twice:remember skill; if it doesn't, ignore this note.")

MAX_SCAN = 20000        # characters of a prompt looked at
MAX_LINE = 300          # longer lines are pasted data
MAX_PARAGRAPH = 8       # paragraphs with more lines are pasted blocks
MAX_FAILURES = 20       # per prompt

# Any cue nudges; only a strong one (not in a question) arms the Stop backstop.
_CUE = re.compile(
    r"\b(?:from now on|always|never|don'?t|do not|stop \w+ing|instead|we(?: have|'ve)? (?:decided|agreed)"
    r"|until|for now|because|no[,.!]?\s+use|that'?s wrong|that is wrong)\b", re.I)
_STRONG = re.compile(
    r"\b(?:from now on|we(?: have|'ve)? (?:decided|agreed)|no[,.!]?\s+use|that'?s wrong|that is wrong"
    r"|use\b[^.?!]*\binstead)\b", re.I)
# An instruction at the start of the sentence: always / never / don't / stop doing / for
# now, or you / we (should, must) always / never.
_ORDER = re.compile(
    r"(?:(?:ok|okay|so|and|also|but|then)\b[,\s]*)*(?:please\s+)?"
    r"(?:always|never|don'?t|do not|stop \w+ing|for now|let'?s (?:always|never)"
    r"|(?:you|we)\s+(?:(?:should|must)\s+)?(?:always|never)|(?:you|we)\s+(?:should|must)\s+not)\b", re.I)
_IDIOM = re.compile(
    r"\b(?:never mind|(?:don'?t|do not) (?:worry|know|think|understand|care|see|remember|forget))\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_FENCE = re.compile(r"(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_BULLET = re.compile(r"\s{0,3}(?:[-*+]|\d{1,2}[.)])\s+\S.{0,118}\Z")  # a short list item
_DROPPED = "\x00"
_EXIT = re.compile(r"Exit code (\d{1,3})\b")
_WORD = re.compile(r"[a-z][a-z:_-]{0,31}\Z")  # looks like a subcommand: no digits or capitals
_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_BACKGROUND = re.compile(r"(?<![&>|<])&(?![&>])")
_NEGATED = re.compile(r"(?:^|[;&|(]|\bthen\b|\bdo\b)\s*!\s")
_PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?\Z")
_LOOP = re.compile(r"(?:^|[;&|(\n]|\bthen\b|\bdo\b)\s*(?:if|while|until|for|case|select)\s", re.M)

# A pipe into one of these passes the output on unchanged in substance (X 2>&1 | tail -30);
# all but head keep its end, where failures are reported.
_FILTERS = frozenset({"tail", "head", "cat", "tee"})
_KEEP_END = frozenset({"tail", "cat", "tee"})
# Executables that always print a _MARKS marker when they fail, so a piped run whose kept
# end shows none succeeded. npm, for one, prints nothing when a script exits non-zero.
_ALWAYS_MARKED = frozenset({"make"})
MAX_OUTPUT = 20000      # characters read from the end of each output stream
# Failure markers a piped command leaves in its output, with the executable they name
# ("" when the marker names it in its first group) and the exit code (an int, or "" to
# read it from the first group). make exits 2 whatever the recipe's own code was.
_MARKS = (
    # make: "make: *** [t] Error 1", "Makefile:2: *** ENV is not set.  Stop." ($(error) and
    # parse errors), after output with no final newline ("oopsmake: ***"), and BSD make's
    # "*** Error code 1" and lone "Stop.": anywhere in a line, whatever comes before
    (re.compile(r"\*\*\* [^\n]*?(?:\bError(?: code)? \d+|Stop\.)"), "make", 2),
    (re.compile(r"^Stop\.$", re.M), "make", 2),
    (re.compile(r"^npm (?:error|ERR!) ", re.M), "npm", 1),
    (re.compile(r"^\s*ERR_PNPM_[A-Z_]+", re.M), "pnpm", 1),
    (re.compile(r"^error Command failed with exit code (\d+)", re.M), "yarn", ""),
    (re.compile(r"^(?:[\w./-]+: )?(?:line \d+: )?([\w.+-]+): command not found$", re.M), "", 127),
    (re.compile(r"command not found: ([\w.+-]+)$", re.M), "", 127),
)

# Parts that don't do the job themselves.
_SKIP = frozenset({"cd", "pushd", "popd", "export", "set", "unset", "source", ".", "true", ":", "echo",
                   "printf", "sleep", "wait"})
_PMS = frozenset({"npm", "pnpm", "yarn", "bun"})
_INFO = frozenset({"--version", "-V", "--help", "-h", "help", "version"})
_EDITS = frozenset({"Edit", "Write", "NotebookEdit"})
_WRITES = frozenset({"add", "end", "adopt", "allow", "keep", "breach"})  # and replace with a rule ID
_RULE_ID = re.compile(r"R-[0-9A-Za-z]{1,64}\Z")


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


def _sentences(prompt: str) -> List[str]:
    text = _IDIOM.sub(" ", _prose(prompt))
    return [s.strip() for s in _SENTENCE.split(text) if s.strip()]


def has_cue(prompt: str) -> bool:
    """Whether the prompt's own words may state a decision, correction or lesson (nudge)."""
    return any(_CUE.search(s) for s in _sentences(prompt))


def strong_cue(prompt: str) -> bool:
    """Whether a sentence that isn't a question gives an instruction (arms the backstop)."""
    return any(not s.endswith("?") and (_STRONG.search(s) or _ORDER.match(s.lstrip("-*+> ")))
               for s in _sentences(prompt))


# ---------------------------------------------------------------- commands

def _hash(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogateescape")).hexdigest()


def _shell_text(command: str) -> str:
    """The command up to the end of the first line that starts a heredoc, whose body is data."""
    lines = command.split("\n")
    for i, line in enumerate(lines):
        if "<<" in line:
            return "\n".join(lines[:i + 1])
    return command


def _commands(command: str, cwd: Optional[str]) -> Optional[List[Tuple[List[str], Optional[str]]]]:
    """(words, folder) of the commands that do the job, or None when the command's exit
    status doesn't prove each one's: only commands joined by ``&&`` count, with no ``||``,
    ``;``, pipe, background ``&``, ``!``, if/while or ``$( )``. cd, echo and the like are
    left out. The folder is None where a cd made it unknown. Assignments before a command
    come after its words (``ENV=test make test`` as ``make test ENV=test``)."""
    from . import globs
    parts = globs.command_parts(command, cwd)
    shell = _shell_text(command)
    if not parts or _BACKGROUND.search(shell) or _NEGATED.search(shell):
        return None
    out = []
    for p in parts:
        if p.joiner not in (None, "&&") or any(globs.SUBSTITUTED in w for w in p.words):
            return None  # $( ) and <( ): the outer command's status isn't theirs
        words = list(p.words)
        if not words or words[0] in _SKIP:
            continue
        if words[0] == "eval" or (words[0] in globs.SHELLS and any(
                w.startswith("-") and "c" in w[1:] for w in words[1:2])):
            continue  # the script it runs is parsed as its own parts
        out.append((words + list(p.env), p.folder))
    return out


def _piped(command: str, cwd: Optional[str]) -> Optional[Tuple[List[Tuple[List[str], Optional[str]]], bool]]:
    """(words, folder) of the jobs in a command with a pipe that only passes output on
    (``make test 2>&1 | tail -30; cat Makefile``): parts joined by ``&&``, ``;`` or a pipe
    into tail, head, cat or tee, with no ``||``, background ``&``, ``!``, loop or ``$( )``.
    None for anything else; else (jobs, whether Claude Code saw the output's end: every
    filter keeps it and no redirect sends output to a file). Its exit status proves
    nothing; its output may (T12)."""
    from . import globs
    parts = globs.command_parts(command, cwd)
    shell = _shell_text(command)
    if (not parts or not any(p.joiner == "|" for p in parts) or _BACKGROUND.search(shell)
            or _NEGATED.search(shell) or _LOOP.search(shell)):
        return None
    out, keeps_end = [], True
    for p in parts:
        words = list(p.words)
        if any(_hides(op, target) for op, target in p.redirects):
            keeps_end = False  # its output went to a file: what Claude Code saw proves nothing
        if p.joiner not in (None, "&&", ";", "|") or any(globs.SUBSTITUTED in w for w in words):
            return None
        if p.joiner == "|":
            if not words or words[0] not in _FILTERS:
                return None
            keeps_end = keeps_end and words[0] in _KEEP_END
            continue
        if not words or words[0] in _SKIP:
            continue
        if words[0] == "eval" or (words[0] in globs.SHELLS and any(
                w.startswith("-") and "c" in w[1:] for w in words[1:2])):
            return None
        out.append((words + list(p.env), p.folder))
    return out, keeps_end


def _hides(op: str, target: str) -> bool:
    """Whether a redirect sends stdout or stderr somewhere Claude Code doesn't see: anything
    that writes, except one standard stream into the other (2>&1, >&2)."""
    if op.startswith("<"):
        return False  # input, heredocs included
    return not (op.endswith("&") and target in ("1", "2"))


def _output(payload: Dict[str, Any]) -> Optional[str]:
    """The end of a finished Bash call's stdout and stderr, or None (background, interrupted)."""
    resp = payload.get("tool_response")
    tool_input = payload.get("tool_input")
    if not isinstance(resp, dict) or resp.get("interrupted") is True or resp.get("backgroundTaskId") or (
            isinstance(tool_input, dict) and tool_input.get("run_in_background") is True):
        return None
    texts = [resp.get(k) for k in ("stdout", "stderr")]
    return "\n".join(t[-MAX_OUTPUT:] for t in texts if isinstance(t, str))


def _whole(payload: Dict[str, Any]) -> bool:
    """Whether _output read all of the output (nothing cut from the front)."""
    resp = payload.get("tool_response")
    return isinstance(resp, dict) and all(
        not isinstance(resp.get(k), str) or len(resp[k]) <= MAX_OUTPUT for k in ("stdout", "stderr"))


def _failed_jobs(jobs: Sequence[Tuple[List[str], Optional[str]]],
                 output: str) -> Tuple[Set[str], List[Tuple[List[str], Optional[str], int]]]:
    """(the executables the output shows failing, the jobs it pins a failure on, with exit
    codes). A marker counts only when exactly one job is the executable it names."""
    seen, out = set(), []  # type: Set[str], List[Tuple[List[str], Optional[str], int]]
    for pattern, exe, code in _MARKS:
        for m in pattern.finditer(output):
            name = m.group(1) if exe == "" else exe
            seen.add(name)
            status = int(m.group(1)) if code == "" else code
            hits = [j for j in jobs if j[0][0] == name]
            if len(hits) == 1 and not any(hits[0][0] is f[0] for f in out):
                out.append((hits[0][0], hits[0][1], status))  # type: ignore[arg-type]
    return seen, out


def _job(words: Sequence[str]) -> Tuple[str, Optional[str], List[str]]:
    """(family, job, arguments) of one command: the executable it really runs (python -m X,
    npx X, pnpm exec X, uv run X), with the JS package managers as one family; its first
    argument as the job ("" for none or a flag, None when it is a word that doesn't look
    like a subcommand: then it is never compared); and the arguments after the runner."""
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
    if not args or args[0].startswith("-"):  # no subcommand, or one hidden behind a flag's value
        job = "" if all(a.startswith("-") for a in args) else None  # type: Optional[str]
    else:
        job = args[0] if _WORD.match(args[0]) else None
    return ("js" if eff in _PMS else eff), job, args


def _keys(words: Sequence[str], folder: Optional[str]) -> Dict[str, Any]:
    """What a later command is compared on: hashes of the job, executable and folder, and
    counts of flags and VAR=value arguments, never their text (one may be a password the
    secret check can't see). An unclear job, or plain arguments after it, give nothing to
    compare."""
    family, job, args = _job(words)
    flags = sum(1 for a in args if a.startswith("-"))
    assigns = sum(1 for a in args if _ASSIGN.match(a))
    if job is None or folder is None or len(args) - flags - assigns > (1 if job else 0):
        return {}  # plain arguments after the job can't be compared without keeping them
    return {"job_hash": _hash("job", family, job), "exe_hash": _hash("exe", words[0]),
            "folder_hash": _hash("folder", folder), "flag_count": flags, "assign_count": assigns}


def _matches(failed: Dict[str, Any], words: Sequence[str], folder: Optional[str]) -> bool:
    """A different command doing the same job in the same folder, without narrowing it:
    another executable or runner (npm -> pnpm, pytest -> python -m pytest), or the same one
    with only a VAR=value argument added or removed (make build ENV=dev). Flag-only
    changes, extra arguments and flags, and info commands never count."""
    keys = _keys(words, folder)
    if not keys or "job_hash" not in failed or any(a in _INFO for a in _job(words)[2]):
        return False
    same = ("job_hash", "folder_hash", "flag_count")
    if any(keys[k] != failed.get(k) for k in same):
        return False
    return keys["exe_hash"] != failed.get("exe_hash") or keys["assign_count"] != failed.get("assign_count")


def _record(command: str, error: str, cwd: Optional[str],
            root: Path) -> Optional[Tuple[Tuple[str, int, Optional[str]], Dict[str, Any]]]:
    """The failure's signature and its stored record, or None when it is unclear or the
    secret check fails. A command holding a secret keeps only the signature (never a fix)."""
    m = _EXIT.match(error or "")
    cands = _commands(command, cwd) if m else None
    if not cands or len(cands) != 1:
        return None
    return _record_job(cands[0][0], cands[0][1], int(m.group(1)), root)  # type: ignore[union-attr]


def _record_job(words: Sequence[str], folder: Optional[str], code: int,
                root: Path) -> Optional[Tuple[Tuple[str, int, Optional[str]], Dict[str, Any]]]:
    """_record for one failed job whose words and exit code are known."""
    from . import secrets
    exe = words[0]
    arg = words[1] if len(words) > 1 and _WORD.match(words[1]) else None
    sig = (exe, code, arg)
    verdict = secrets.check([" ".join(words)], root)
    if verdict.status == secrets.FAILED:
        return None
    if verdict.status == secrets.CLEAN:
        record = _keys(words, folder)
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
    """(executable, exit code, first argument if it looks like a subcommand and passes the
    secret check), or None if the failing command is unclear or the check fails."""
    found = _record(command, error, cwd, root)
    return found[0] if found else None


def fixes(failed: str, passed: str, cwd: Optional[str]) -> bool:
    """Whether ``passed`` succeeding after ``failed`` failed is a confirmed fix (no secret
    check: for tests and callers that hold no secret)."""
    f = _commands(failed, cwd) or []
    p = _commands(passed, cwd) or []
    return len(f) == 1 and any(_matches(_keys(*f[0]), words, folder) for words, folder in p)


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
    strong = cue and strong_cue(text)  # type: ignore[arg-type]
    prompt = _prompt(payload)
    if session is not None and (strong or (prompt is None and "capture" in env.read_state(root, session))):
        def change(cap: Dict[str, Any]) -> None:
            cap.clear()
            if prompt is not None:
                cap["prompt_hash"] = prompt
            if strong:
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


def _nsit(words: Sequence[str]) -> Optional[str]:
    """"write" for an nsit command that records or ends a rule, the file's project path
    for replace FILE:LINE (it only prints an edit to that instruction file), else None."""
    if len(words) < 2 or words[0] != "nsit":
        return None
    if words[1] in _WRITES:
        return "write"
    if words[1] != "replace":
        return None
    rest, targets = list(words[2:]), []
    while rest:
        w = rest.pop(0)
        if w == "--distinct" and rest:
            rest.pop(0)
        elif not w.startswith("-"):
            targets.append(w)
    if len(targets) != 1:
        return None
    if _RULE_ID.match(targets[0]):
        return "write"
    from . import similar
    rel = similar.normalize_rel(targets[0].rsplit(":", 1)[0]) if ":" in targets[0] else None
    return rel  # None when it isn't FILE:LINE


def _edited_hash(payload: Dict[str, Any], root: Path) -> Optional[str]:
    """Hash of the instruction file an Edit, Write or NotebookEdit changed, else None."""
    from . import globs, similar
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    rel = globs.rel_path(root, path) if isinstance(path, str) and path else None
    return _hash("path", rel) if rel is not None and similar.is_instruction(rel) else None


def _piped_result(payload: Dict[str, Any], bash: Optional[Tuple[str, Optional[str]]], proven: Any,
                  root: Path, session: str, prompt: Optional[str],
                  agent: str) -> Tuple[bool, Optional[List[Tuple[List[str], Optional[str]]]]]:
    """For a piped command (_piped): record the failures its output pins on its jobs.
    (handled, jobs proven to succeed): handled is True when it was such a command. A job
    counts as succeeded only when it always prints a failure marker (make), every filter
    keeps the output's end, the whole output was read and it shows no failure of that
    executable."""
    if bash is None or proven is not None:
        return False, None
    found = _piped(*bash)
    jobs, keeps_end = found if found else ([], False)
    output = _output(payload) if jobs else None
    if not jobs or output is None:
        return bool(jobs), None
    seen, failed = _failed_jobs(jobs, output)
    records = []
    for words, folder, code in failed:
        found = _record_job(words, folder, code, root)
        if found is not None:
            records.append(dict(found[1], agent_hash=agent))
    if records:
        def change(cap: Dict[str, Any]) -> None:
            failures = cap.get("failures") if isinstance(cap.get("failures"), list) else []
            cap["failures"] = (failures + records)[-MAX_FAILURES:]
        _save(root, session, prompt, change)
    trusted = [j for j in jobs if j[0][0] in _ALWAYS_MARKED and j[0][0] not in seen]
    return True, (trusted if trusted and keeps_end and _whole(payload) else None)


def on_post_tool(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    session = _session(payload)
    if session is None:
        return None
    prompt = _prompt(payload)
    agent = _agent(payload)
    bash = _bash(payload)
    proven = _commands(*bash) if bash is not None else None  # parsed once
    piped, passed = _piped_result(payload, bash, proven, root, session, prompt, agent)
    cap = _current(env.read_state(root, session), prompt)
    if not (cap.get("cue") or cap.get("fix") or cap.get("failures")):
        return None
    if payload.get("tool_name") in _EDITS:
        # a later success is the edit's doing, not another command's
        mine = any(isinstance(f, dict) and f.get("agent_hash") == agent for f in cap.get("failures") or [])
        # replace FILE:LINE counts as a write once the edit it proposed is made
        made = bool(cap.get("proposed_hashes") and (cap.get("cue") or cap.get("fix"))
                    and _edited_hash(payload, root) in cap["proposed_hashes"])
        if mine or made:
            def edited(c: Dict[str, Any]) -> None:
                c["failures"] = [f for f in c.get("failures") or [] if f.get("agent_hash") != agent]
                if made:
                    c["cue"] = c["fix"] = False
                    c["proposed_hashes"] = []
            _save(root, session, prompt, edited)
        return None
    commands = passed if piped else proven
    if not commands:
        return None  # nothing ran for certain
    # an nsit write counts only with a proven status: a refused `nsit add | tail` saved nothing
    kinds = set() if piped else {_nsit(words) for words, _ in commands} - {None}
    if kinds:
        if cap.get("cue") or cap.get("fix"):
            def wrote(c: Dict[str, Any]) -> None:
                if "write" in kinds:
                    c["cue"] = c["fix"] = False
                    c["proposed_hashes"] = []
                else:  # proposed edits: they count once made
                    c["proposed_hashes"] = list(c.get("proposed_hashes") or []) + [
                        _hash("path", rel) for rel in sorted(kinds)]  # type: ignore[arg-type]
            _save(root, session, prompt, wrote)
        return None
    failures = [f for f in cap.get("failures") or [] if isinstance(f, dict) and f.get("agent_hash") == agent]
    fixed = [f["sig"] for f in failures if any(_matches(f, words, folder) for words, folder in commands)]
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
