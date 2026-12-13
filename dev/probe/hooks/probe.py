"""nsit-probe hook (T00): logs hook metadata only, and answers on cue.

Usage (from hooks.json): python3 -I probe.py <Event> [tag]

Logs one JSON line per call to ../out/hooks.jsonl: event, tag, key names, value
types and lengths, a few enum fields (source, tool_name, permission_mode, reason,
agent_type), booleans and timings. Never prompts, commands, file contents, paths
or environment values. session_id is logged as a short hash only.

Answers (the action text is read to decide, never logged):
  SessionStart/UserPromptSubmit tag "plain": plain stdout with a codeword
  SessionStart/UserPromptSubmit tag "json":  JSON additionalContext with a codeword
  PreToolUse tag "read":     additionalContext with a codeword
  PreToolUse tag "guarded":  deny / ask / crash when the Bash command or the file
                             name contains probe-deny / probe-ask / probe-crash;
                             otherwise, with NSIT_PROBE containing "prectx",
                             additionalContext with a codeword
  Stop, with NSIT_PROBE containing "stop_block": block once (stop_hook_active)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time

T0 = time.monotonic()
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "out")
ENV_NAMES = ("CLAUDE_PLUGIN_ROOT", "CLAUDE_PLUGIN_DATA", "CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "CLAUDECODE")
ENUMS = ("source", "tool_name", "permission_mode", "reason", "hook_event_name", "trigger",
         "notification_type", "stop_reason")
# agent_type can name a user-defined agent: log built-in names only, anything else as "custom".
BUILTIN_AGENTS = ("", "general-purpose", "Explore", "Plan", "claude", "statusline-setup", "claude-code-guide")
SOURCES = ("startup", "resume", "clear", "compact")
BOOLS = ("stop_hook_active", "is_interrupt")

CODEWORDS = {
    ("SessionStart", "plain"): "AMBER-FALCON",
    ("SessionStart", "json"): "COBALT-HERON",
    ("UserPromptSubmit", "plain"): "JADE-OTTER",
    ("UserPromptSubmit", "json"): "RUBY-MOTH",
    ("PreToolUse", "read"): "SILVER-LYNX",
    ("PreToolUse", "guarded"): "OCHRE-WREN",
}


def shape(value: object) -> object:
    """Type and length of a value, never the value."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return type(value).__name__
    if value is None:
        return "null"
    if isinstance(value, str):
        return "str:%d" % len(value)
    if isinstance(value, list):
        return "list:%d" % len(value)
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    return type(value).__name__


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:12]


def log(record: dict) -> None:
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "hooks.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def main() -> None:
    event = sys.argv[1] if len(sys.argv) > 1 else "?"
    tag = sys.argv[2] if len(sys.argv) > 2 else ""
    scenario = set(filter(None, os.environ.get("NSIT_PROBE", "").split(",")))
    raw = sys.stdin.buffer.read()
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    rec = {"event": event, "tag": tag, "stdin_bytes": len(raw), "shape": shape(payload)}
    for k in ENUMS:
        if isinstance(payload.get(k), str):
            rec[k] = payload[k]
    for k in BOOLS:
        if isinstance(payload.get(k), bool):
            rec[k] = payload[k]
    if isinstance(payload.get("agent_type"), str):
        rec["agent_type"] = payload["agent_type"] if payload["agent_type"] in BUILTIN_AGENTS else "custom"
    rec["has_agent_id"] = "agent_id" in payload
    if isinstance(payload.get("session_id"), str):
        rec["session"] = short_hash(payload["session_id"])
    rec["env_set"] = {n: n in os.environ for n in ENV_NAMES}
    proj = os.environ.get("CLAUDE_PROJECT_DIR")
    cwd = payload.get("cwd")
    rec["project_dir_is_cwd"] = bool(proj and isinstance(cwd, str) and os.path.realpath(proj) == os.path.realpath(cwd))
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rec["plugin_root_is_probe"] = bool(root and os.path.realpath(root) == os.path.realpath(here))

    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    command = tool_input.get("command") if isinstance(tool_input.get("command"), str) else ""
    target = ""
    for key in ("file_path", "notebook_path"):
        if isinstance(tool_input.get(key), str):
            target = os.path.basename(tool_input[key])
    if command:
        rec["command_len"] = len(command)
        rec["command_has_heredoc"] = "<<" in command
    err = payload.get("error")
    if isinstance(err, str):
        m = re.match(r"Exit code (\d+)", err)
        rec["error_starts_exit_code"] = bool(m)
        if m:
            rec["error_exit_code"] = int(m.group(1))

    out = None
    plain = None
    cue = command + " " + target
    codeword = CODEWORDS.get((event, tag))
    source_note = " Source: %s." % payload["source"] if payload.get("source") in SOURCES else ""
    if event in ("SessionStart", "UserPromptSubmit") and tag == "plain":
        plain = "nsit-probe %s (plain stdout). Codeword: %s.%s" % (event, codeword, source_note)
    elif event in ("SessionStart", "UserPromptSubmit") and tag == "json":
        out = {"hookSpecificOutput": {"hookEventName": event,
                                      "additionalContext": "nsit-probe %s (JSON). Codeword: %s.%s" % (event, codeword, source_note)}}
        if event == "SessionStart":
            out["systemMessage"] = "nsit-probe loaded"
    elif event == "PreToolUse" and tag == "guarded":
        if "probe-crash" in cue:
            rec["answer"] = "crash"
            log(rec)
            raise RuntimeError("nsit-probe: deliberate crash")
        if "probe-deny" in cue:
            rec["answer"] = "deny"
            out = {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny",
                                          "permissionDecisionReason": "Denied by nsit-probe. Codeword: TEAL-BADGER."}}
        elif "probe-ask" in cue:
            rec["answer"] = "ask"
            out = {"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "ask",
                                          "permissionDecisionReason": "nsit-probe asks. Codeword: VIOLET-CRANE."}}
        elif "prectx" in scenario:
            rec["answer"] = "context"
            out = {"hookSpecificOutput": {"hookEventName": event,
                                          "additionalContext": "nsit-probe PreToolUse. Codeword: %s." % codeword}}
    elif event == "PreToolUse" and tag == "read":
        rec["answer"] = "context"
        out = {"hookSpecificOutput": {"hookEventName": event,
                                      "additionalContext": "nsit-probe Read. Codeword: %s." % codeword}}
    elif event == "Stop" and "stop_block" in scenario and not payload.get("stop_hook_active"):
        rec["answer"] = "block"
        out = {"decision": "block", "reason": "nsit-probe Stop: reply with the single word PLUM-GECKO, then stop."}

    # Time spent in this script after the interpreter started; excludes interpreter startup.
    rec["script_ms"] = round((time.monotonic() - T0) * 1000, 1)
    log(rec)
    if out is not None:
        sys.stdout.write(json.dumps(out))
    elif plain is not None:
        sys.stdout.write(plain + "\n")


if __name__ == "__main__":
    main()
