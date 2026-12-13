"""T01: hooks.json, dispatch.py routing and merging, the nsit stub and the manifests."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from support import FIXTURES, REPO, SOLUTION, ProjectCase, copy_plugin, fixture, run_hook

EVENTS = {
    "SessionStart": "session_start",
    "UserPromptSubmit": "user_prompt_submit",
    "PreToolUse": "pre_tool_use",
    "PostToolUse": "post_tool_use",
    "PostToolUseFailure": "post_tool_use_failure",
    "Stop": "stop",
    "SessionEnd": "session_end",
}


def load_dispatch():
    spec = importlib.util.spec_from_file_location("nsit_dispatch", str(SOLUTION / "hooks" / "dispatch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dispatch = load_dispatch()


def ctx(text):
    return lambda payload, root: {"context": text}


class HooksJsonTest(ProjectCase):
    def test_every_event_runs_dispatch(self) -> None:
        with open(SOLUTION / "hooks" / "hooks.json", encoding="utf-8") as f:
            hooks = json.load(f)["hooks"]
        self.assertEqual(set(hooks), set(EVENTS))
        matchers = {e: [g.get("matcher") for g in groups] for e, groups in hooks.items()}
        self.assertEqual(matchers["PreToolUse"], ["Read", "Edit|Write|NotebookEdit|Bash"])
        self.assertEqual(matchers["PostToolUse"], ["Edit|Write|NotebookEdit|Bash"])
        self.assertEqual(matchers["PostToolUseFailure"], ["Bash"])
        for event, groups in hooks.items():
            for group in groups:
                for hook in group["hooks"]:
                    self.assertEqual(hook["type"], "command")
                    self.assertEqual(
                        hook["command"],
                        'python3 -I "${CLAUDE_PLUGIN_ROOT}/hooks/dispatch.py" ' + event,
                    )


class SubprocessTest(ProjectCase):
    def payload(self, name: str) -> bytes:
        data = fixture(name)
        data["cwd"] = str(self.project)
        if "prompt" in data:  # the fixture's prompt is a cue that capture (T06) answers; test dispatch alone
            data["prompt"] = "Add a login page."
        return json.dumps(data).encode("utf-8")

    def test_every_fixture_exits_0_quietly(self) -> None:
        for path in sorted(FIXTURES.glob("*.json")):
            event = json.loads(path.read_text(encoding="utf-8"))["hook_event_name"]
            if event not in EVENTS:
                continue
            with self.subTest(fixture=path.name):
                res = run_hook(event, self.payload(path.name))
                self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def test_session_start_creates_state_folder(self) -> None:
        res = run_hook("SessionStart", self.payload("session_start_startup.json"))
        self.assertEqual((res.returncode, res.stdout), (0, b""))
        self.assertTrue((self.project / ".claude" / "project-memory" / ".state" / ".gitignore").is_file())

    def test_cli_in_nested_project_uses_the_session_root(self) -> None:
        mono = self.init_repo(self.tmp / "mono")
        web = mono / "apps" / "web"
        (web / "src").mkdir(parents=True)
        for root in (web, mono):  # both have memory folders; the session runs in mono
            env = dict(os.environ, CLAUDE_PROJECT_DIR=str(root), CLAUDE_ENV_FILE=str(self.tmp / "envfile"))
            data = fixture("session_start_startup.json")
            data["cwd"] = str(root)
            res = run_hook("SessionStart", json.dumps(data).encode("utf-8"), env=env)
            self.assertEqual((res.returncode, res.stdout), (0, b""))
        # Claude's Bash: CLAUDE_PROJECT_DIR unset, CLAUDE_ENV_FILE sourced, run from the nested project.
        bash_env = dict(os.environ)
        bash_env.pop("CLAUDE_PROJECT_DIR")
        script = 'source "$1"; cd "$2"; "$3" -I -c "import sys; sys.path.insert(0, sys.argv[1]); ' \
                 'from nsit import env; print(env.project_root())" "$4"'
        out = subprocess.run(["bash", "-c", script, "-", str(self.tmp / "envfile"), str(web / "src"),
                              sys.executable, str(SOLUTION / "lib")],
                             stdout=subprocess.PIPE, env=bash_env, check=True).stdout
        self.assertEqual(out.decode("utf-8").strip(), str(mono))

    def test_session_start_notice_for_symlinked_state(self) -> None:
        mem = self.project / ".claude" / "project-memory"
        mem.mkdir(parents=True)
        (mem / ".state").symlink_to(self.tmp)
        res = run_hook("SessionStart", self.payload("session_start_startup.json"))
        self.assertEqual(res.returncode, 0)
        out = json.loads(res.stdout)
        self.assertIn(".state", out["systemMessage"])
        self.assertIn(".state", out["hookSpecificOutput"]["additionalContext"])

    def test_bad_input_exits_0_quietly(self) -> None:
        bad = [b"", b"\xff\xfe{not json", b"not json", b"[1,2]", b'{"cwd": "\xff\xff"}',
               b'{"hook_event_name": "PreToolUse", "tool_input": {"command": "x\xc3\x28"}}']
        for event in ("SessionStart", "PreToolUse", "Nope"):
            for raw in bad:
                with self.subTest(event=event, raw=raw):
                    res = run_hook(event, raw)
                    self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def test_no_argument_exits_0_quietly(self) -> None:
        res = subprocess.run([sys.executable, "-I", str(SOLUTION / "hooks" / "dispatch.py")],
                             input=b"{}", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def _plugin_with(self, module: str, body: str) -> Path:
        plugin = copy_plugin(self.tmp)
        (plugin / "lib" / "nsit" / (module + ".py")).write_text(body, encoding="utf-8")
        return plugin

    def test_handler_that_raises_gives_exit_0_and_no_output(self) -> None:
        plugin = self._plugin_with("deliver", "def on_prompt(payload, root):\n    raise RuntimeError('boom')\n")
        res = run_hook("UserPromptSubmit", self.payload("user_prompt_submit.json"), plugin=plugin)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def test_handler_that_exits_gives_exit_0_and_no_output(self) -> None:
        plugin = self._plugin_with("deliver", "import sys\ndef on_prompt(payload, root):\n    sys.exit(3)\n")
        res = run_hook("UserPromptSubmit", self.payload("user_prompt_submit.json"), plugin=plugin)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def test_broken_module_import_gives_exit_0(self) -> None:
        plugin = self._plugin_with("deliver", "raise ImportError('broken')\n")
        res = run_hook("UserPromptSubmit", self.payload("user_prompt_submit.json"), plugin=plugin)
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))

    def test_real_handler_output_and_root(self) -> None:
        plugin = self._plugin_with(
            "deliver", "def on_prompt(payload, root):\n    return {'context': 'root=' + root.name}\n")
        res = run_hook("UserPromptSubmit", self.payload("user_prompt_submit.json"), plugin=plugin)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout), {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": "root=project"}})

    def test_root_falls_back_to_payload_cwd(self) -> None:
        plugin = self._plugin_with(
            "deliver", "def on_prompt(payload, root):\n    return {'context': 'root=' + root.name}\n")
        env = dict(os.environ)
        env.pop("CLAUDE_PROJECT_DIR")
        res = run_hook("UserPromptSubmit", self.payload("user_prompt_submit.json"), plugin=plugin, env=env)
        self.assertEqual(json.loads(res.stdout)["hookSpecificOutput"]["additionalContext"], "root=project")

    def test_plugin_path_with_space_and_old_python(self) -> None:
        if not os.path.exists("/usr/bin/python3"):
            self.skipTest("no /usr/bin/python3")
        res = run_hook("PreToolUse", self.payload("pre_tool_use_bash.json"), python="/usr/bin/python3")
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))
        self.assertIn(" ", str(self.tmp))
        plugin = copy_plugin(self.tmp)
        res = run_hook("PreToolUse", self.payload("pre_tool_use_bash.json"), plugin=plugin,
                       python="/usr/bin/python3")
        self.assertEqual((res.returncode, res.stdout, res.stderr), (0, b"", b""))


class MergeTest(ProjectCase):
    def run_event(self, event: str, handlers, payload: dict | None = None):
        raw = json.dumps(payload or {"cwd": str(self.project)}).encode("utf-8")
        out = dispatch.handle(event, raw, handlers=handlers)
        return json.loads(out) if out else None

    def test_no_result_means_no_output(self) -> None:
        self.assertIsNone(self.run_event("PreToolUse", [lambda p, r: None, lambda p, r: {}]))

    def test_deny_beats_ask_and_context(self) -> None:
        out = self.run_event("PreToolUse", [
            ctx("rule A"),
            lambda p, r: {"decision": "ask", "reason": "approve?"},
            lambda p, r: {"decision": "deny", "reason": "blocked one"},
            lambda p, r: {"decision": "deny", "reason": "blocked two"},
        ])
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertEqual(hso["permissionDecisionReason"], "blocked one\n\nblocked two")
        self.assertEqual(hso["additionalContext"], "rule A")

    def test_ask_beats_context(self) -> None:
        out = self.run_event("PreToolUse", [ctx("rule A"), lambda p, r: {"decision": "ask", "reason": "ok?"}])
        hso = out["hookSpecificOutput"]
        self.assertEqual((hso["permissionDecision"], hso["permissionDecisionReason"]), ("ask", "ok?"))

    def test_raising_handler_keeps_earlier_and_later_deny(self) -> None:
        def boom(p, r):
            raise RuntimeError("secret-ish text")

        for order in ([lambda p, r: {"decision": "deny", "reason": "no"}, boom],
                      [boom, lambda p, r: {"decision": "deny", "reason": "no"}]):
            out = self.run_event("PreToolUse", order)
            self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
            self.assertNotIn("secret-ish", json.dumps(out))

    def test_context_items_and_limit(self) -> None:
        items = ["x" * 1500 for _ in range(4)]
        out = self.run_event("UserPromptSubmit", [lambda p, r: {"context": items}])
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertLessEqual(len(text), 4000)
        self.assertEqual(text.count("x" * 1500), 2)
        self.assertTrue(text.endswith("[nsit] 2 more not shown; run `nsit list`."))
        out = self.run_event("SessionStart", [lambda p, r: {"context": items}])
        text = out["hookSpecificOutput"]["additionalContext"]
        self.assertLessEqual(len(text), 8000)
        self.assertEqual(text.count("x" * 1500), 4)

    def test_single_item_too_long_becomes_count(self) -> None:
        out = self.run_event("PostToolUse", [ctx("y" * 5000)])
        self.assertEqual(out["hookSpecificOutput"]["additionalContext"],
                         "[nsit] 1 more not shown; run `nsit list`.")

    def test_long_deny_reason_is_shortened_not_hidden(self) -> None:
        out = self.run_event("PreToolUse", [lambda p, r: {"decision": "deny", "reason": "why " * 2000}])
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertTrue(reason.startswith("why why"))
        self.assertTrue(reason.endswith("…"))
        self.assertLessEqual(len(reason), 4000)

    def test_events_render(self) -> None:
        for event in ("SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure"):
            out = self.run_event(event, [ctx("c"), lambda p, r: {"decision": "deny", "reason": "r"}])
            self.assertEqual(out, {"hookSpecificOutput": {"hookEventName": event, "additionalContext": "c"}})
        self.assertEqual(self.run_event("Stop", [ctx("c"), lambda p, r: {"decision": "block", "reason": "why"}]),
                         {"decision": "block", "reason": "why"})
        self.assertIsNone(self.run_event("Stop", [ctx("c")]))
        self.assertIsNone(self.run_event("SessionEnd", [ctx("c"), lambda p, r: {"notice": "n"}]))
        self.assertEqual(self.run_event("PreToolUse", [lambda p, r: {"notice": "careful"}]),
                         {"systemMessage": "careful"})

    def test_handler_gets_payload_and_root(self) -> None:
        seen = []
        self.run_event("PreToolUse", [lambda p, r: seen.append((p["tool_name"], r))],
                       payload={"cwd": str(self.project), "tool_name": "Bash"})
        self.assertEqual(seen, [("Bash", self.project)])

    def test_routes_name_real_handler_functions(self) -> None:
        self.assertEqual(set(dispatch.ROUTES), set(EVENTS))
        for event, (func, modules) in dispatch.ROUTES.items():
            self.assertTrue(func.startswith("on_"))
            self.assertTrue(modules)


class NsitAndManifestTest(ProjectCase):
    def test_nsit_version(self) -> None:
        nsit = SOLUTION / "bin" / "nsit"
        self.assertTrue(os.access(str(nsit), os.X_OK))
        res = subprocess.run([str(nsit), "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             cwd=str(self.project))
        with open(SOLUTION / ".claude-plugin" / "plugin.json", encoding="utf-8") as f:
            version = json.load(f)["version"]
        self.assertEqual((res.returncode, res.stdout.decode()), (0, "nsit %s\n" % version))

    def test_nsit_unknown_is_usage_error(self) -> None:
        res = subprocess.run([str(SOLUTION / "bin" / "nsit"), "frobnicate"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(res.returncode, 2)

    def test_nsit_broken_cli_is_not_hidden(self) -> None:
        plugin = copy_plugin(self.tmp)
        (plugin / "lib" / "nsit" / "cli.py").write_text("import no_such_module_nsit\n", encoding="utf-8")
        res = subprocess.run([str(plugin / "bin" / "nsit"), "--version"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotIn(res.returncode, (0, 2))

    def test_manifests(self) -> None:
        with open(SOLUTION / ".claude-plugin" / "plugin.json", encoding="utf-8") as f:
            plugin = json.load(f)
        with open(REPO / ".claude-plugin" / "marketplace.json", encoding="utf-8") as f:
            market = json.load(f)
        self.assertEqual(plugin["author"]["name"], "eibrahimli")
        self.assertEqual(market["owner"]["name"], "eibrahimli")
        entry = market["plugins"][0]
        self.assertEqual((entry["name"], entry["source"]), (plugin["name"], "./solution"))
        self.assertEqual(entry["description"], plugin["description"])
        self.assertNotIn("challenge", plugin["description"])
        from nsit import __version__
        self.assertEqual(__version__, plugin["version"])

    def test_claude_plugin_validate_with_space_in_path(self) -> None:
        claude = shutil.which("claude")
        if not claude:
            self.skipTest("Claude Code is not installed")
        plugin = copy_plugin(self.tmp)
        self.assertIn(" ", str(plugin))
        for path in (SOLUTION, plugin):
            res = subprocess.run([claude, "plugin", "validate", str(path)],
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120)
            self.assertEqual(res.returncode, 0, res.stdout.decode("utf-8", "replace")[-2000:])
