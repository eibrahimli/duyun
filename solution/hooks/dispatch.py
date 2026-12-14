"""Hook entry point: python3 -I dispatch.py <Event> < payload.json

Routes the event to the handler modules in lib/nsit/, merges what they return and
prints Claude Code's hook JSON. It fails open: any error means exit 0 and no output.
Secret gates fail closed inside their own handlers (they return a deny).

A handler is ``on_<name>(payload: dict, root: Path) -> dict | None``. The dict may hold:
  decision  "deny" or "ask" (PreToolUse), "block" (Stop)
  reason    why, for the decision
  context   text, or a list of items, for Claude (additionalContext)
  notice    text shown to the user (systemMessage)
Merging: deny beats ask beats context; each kind is joined within the event's limit,
and items that don't fit become a count.
"""
from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only: typing costs import time in every hook
    from typing import Any, Callable, Dict, List, Optional, Sequence

    Handler = Callable[[Dict[str, Any], Path], Optional[Dict[str, Any]]]

LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "lib")

# event -> (handler function, modules that may define it, in call order)
ROUTES = {
    # sweep before the modules that show rules: it decides which ones they may show (T11).
    # At SessionStart expiry comes first, so a rule that has already ended isn't reported;
    # it names rules the sweep hasn't passed by ID only.
    "SessionStart": ("on_session_start", ("expiry", "sweep", "stale", "enforce", "deliver")),
    "UserPromptSubmit": ("on_prompt", ("sweep", "deliver", "capture")),
    "PreToolUse": ("on_pre_tool", ("enforce", "deliver")),
    "PostToolUse": ("on_post_tool", ("sweep", "capture", "deliver", "enforce", "expiry")),
    "PostToolUseFailure": ("on_failure", ("sweep", "capture", "deliver")),
    "Stop": ("on_stop", ("sweep", "capture")),
    "SessionEnd": ("on_session_end", ("expiry", "deliver")),
}
CONTEXT_EVENTS = frozenset({"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                            "PostToolUseFailure"})
LIMITS = {"SessionStart": 8000}
DEFAULT_LIMIT = 4000


def _more(n: int) -> str:
    return "[nsit] %d more not shown; run `nsit list`." % n


def fit(items: Sequence[str], limit: int) -> str:
    """Join items with blank lines within limit; what doesn't fit becomes a count."""
    shown: List[str] = []
    total = 0
    for i, item in enumerate(items):
        add = len(item) + (2 if shown else 0)
        rest = len(items) - i - 1
        reserve = len(_more(rest)) + 2 if rest else 0
        if total + add + reserve > limit:
            break
        shown.append(item)
        total += add
    hidden = len(items) - len(shown)
    if hidden:
        shown.append(_more(hidden))
    return "\n\n".join(shown)


def fit_reason(reasons: Sequence[str], limit: int) -> str:
    """Like fit, but a decision always says why: a first reason that is too long is
    shortened instead of becoming a count."""
    if reasons and len(reasons[0]) > limit:
        return reasons[0][:limit - 1] + "…"
    return fit(reasons, limit)


def _texts(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, str) and v]
    return []


def _handlers(event: str) -> List[Handler]:
    func_name, modules = ROUTES[event]
    found: List[Handler] = []
    for name in modules:
        try:
            module = importlib.import_module("nsit." + name)
        except BaseException:  # not built yet, or broken: fail open
            continue
        func = getattr(module, func_name, None)
        if callable(func):
            found.append(func)
    return found


def _prepare(payload: Dict[str, Any], root: Path) -> Optional[Dict[str, Any]]:
    from nsit import env
    notice = env.prepare(root)
    return {"notice": notice, "context": notice} if notice else None


def _export_root(payload: Dict[str, Any], root: Path) -> None:
    from nsit import env
    env.export_root(root)


def render(event: str, results: Sequence[Any]) -> Optional[Dict[str, Any]]:
    """Merge handler results into the hook output for this event, or None."""
    limit = LIMITS.get(event, DEFAULT_LIMIT)
    denies: List[str] = []
    asks: List[str] = []
    blocks: List[str] = []
    context: List[str] = []
    notices: List[str] = []
    for result in results:
        if not isinstance(result, dict):
            continue
        reason = _texts(result.get("reason")) or ["(no reason given)"]
        decision = result.get("decision")
        if decision == "deny":
            denies += reason
        elif decision == "ask":
            asks += reason
        elif decision == "block":
            blocks += reason
        context += _texts(result.get("context"))
        notices += _texts(result.get("notice"))
    if event not in ROUTES or event == "SessionEnd":
        return None
    out: Dict[str, Any] = {}
    if notices:
        out["systemMessage"] = fit(notices, limit)
    if event in CONTEXT_EVENTS:
        specific: Dict[str, Any] = {"hookEventName": event}
        if event == "PreToolUse" and (denies or asks):
            specific["permissionDecision"] = "deny" if denies else "ask"
            specific["permissionDecisionReason"] = fit_reason(denies or asks, limit)
        if context:
            specific["additionalContext"] = fit(context, limit)
        if len(specific) > 1:
            out["hookSpecificOutput"] = specific
    elif event == "Stop" and blocks:
        out.update({"decision": "block", "reason": fit_reason(blocks, limit)})
    return out or None


def handle(event: str, raw: bytes, handlers: Optional[Sequence[Handler]] = None) -> str:
    """The hook's stdout for this event and payload ("" for none). Tests pass handlers."""
    if event not in ROUTES:
        return ""
    if LIB not in sys.path:
        sys.path.insert(0, LIB)
    from nsit import env

    payload = json.loads(raw.decode("utf-8", "surrogateescape"))
    if not isinstance(payload, dict):
        return ""
    cwd = payload.get("cwd")
    root = env.project_root(cwd if isinstance(cwd, str) and cwd else None)
    steps: List[Handler] = [_prepare, _export_root] if event == "SessionStart" else []
    steps += list(handlers) if handlers is not None else _handlers(event)
    results = []
    for step in steps:
        try:
            results.append(step(payload, root))
        except BaseException:  # one handler failing never cancels another's result
            continue
    out = render(event, results)
    return json.dumps(out) if out else ""


def main() -> None:
    real_stdout = sys.stdout
    out = ""
    try:
        sys.stderr = open(os.devnull, "w")
        sys.stdout = sys.stderr  # stray prints from handlers must not corrupt the JSON
        event = sys.argv[1] if len(sys.argv) > 1 else ""
        raw = sys.stdin.buffer.read() if sys.stdin is not None else b""
        out = handle(event, raw)
    except BaseException:
        out = ""
    try:
        if out:
            real_stdout.write(out)
        real_stdout.flush()
    except BaseException:
        pass
    os._exit(0)


if __name__ == "__main__":
    main()
