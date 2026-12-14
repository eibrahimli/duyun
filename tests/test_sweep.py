"""T11: the secret report. Memory files changed outside nsit are scanned at SessionStart
and Stop; a hit is reported by file, line and detector, its rule is no longer injected
or enforced, and nothing is rewritten. A failed check is reported as such."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from unittest import mock

from support import SOLUTION, ProjectCase, fixture, run_hook

from nsit import secrets, sweep

SESSION = "00000000-0000-4000-8000-000000000001"


def load_dispatch():
    spec = importlib.util.spec_from_file_location("nsit_dispatch_t11", str(SOLUTION / "hooks" / "dispatch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dispatch = load_dispatch()


def fake_secret() -> str:
    return "sk-ant-" + "x" * 24


PNPM = """## R-3f2a9c: Use pnpm, not npm
- why: npm writes a second lockfile
- scope: global
- forbid: commands `npm install`
- enforce: block
"""
DOCS = """## R-0d0c5e: Keep docs short
- why: nobody reads long ones
- scope: global
"""


def leaky() -> str:
    return """## R-5ec4e7: Deploy with the shared key
- why: the key is %s
- scope: global
- forbid: commands `curl *`
- enforce: block
""" % fake_secret()


class SweepCase(ProjectCase):
    def setUp(self) -> None:
        super().setUp()
        self.mem = self.project / ".claude" / "project-memory"
        self.mem.mkdir(parents=True)
        self.permanent = self.mem / "permanent.md"
        self.permanent.write_text("# Permanent rules\n\n" + PNPM + "\n" + DOCS, encoding="utf-8")

    def out(self, event: str, fixture_name: str, **changes) -> dict:
        data = fixture(fixture_name)
        data["cwd"] = str(self.project)
        data["session_id"] = SESSION
        data.update(changes)
        text = dispatch.handle(event, json.dumps(data).encode("utf-8"))
        return json.loads(text) if text else {}

    def start(self) -> dict:
        return self.out("SessionStart", "session_start_startup.json")

    def stop(self) -> dict:
        return self.out("Stop", "stop.json")

    def pre(self, command: str) -> dict:
        return self.out("PreToolUse", "pre_tool_use_bash.json", tool_input={"command": command})

    def add_by_hand(self) -> None:
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n" + leaky())

    def digest(self) -> str:
        return hashlib.sha256(self.permanent.read_bytes()).hexdigest()

    def state_bytes(self) -> bytes:
        path = self.mem / ".state" / "state.json"
        return path.read_bytes() if path.exists() else b""

    def assert_no_value(self, out: dict) -> None:
        self.assertNotIn(fake_secret(), json.dumps(out))
        self.assertNotIn(fake_secret(), self.state_bytes().decode("utf-8", "replace"))


def context(out: dict) -> str:
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


class ReportTest(SweepCase):
    def test_hand_added_secret_is_reported_at_session_start(self) -> None:
        self.add_by_hand()
        before = self.digest()
        out = self.start()
        line = "permanent.md:%d" % (self.permanent.read_text(encoding="utf-8").splitlines()
                                    .index("- why: the key is " + fake_secret()) + 1)
        for text in (out.get("systemMessage", ""), context(out)):
            self.assertIn(line, text)
            self.assertIn("Anthropic or OpenAI API key", text)
            self.assertIn("R-5ec4e7", text)
        self.assertNotIn("Deploy with the shared key", context(out))  # the rule is not injected
        self.assertIn("Keep docs short", context(out))                # the others still are
        self.assert_no_value(out)
        self.assertEqual(self.digest(), before)

    def test_secret_from_a_merge_is_reported_at_stop(self) -> None:
        self.init_repo()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "memory")
        self.assertEqual(self.start().get("systemMessage"), None)  # clean, recorded as such
        self.git("switch", "-q", "-c", "side")
        self.add_by_hand()
        self.git("commit", "-q", "-am", "leak")
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge side", "side")
        before = self.digest()
        out = self.stop()
        self.assertIn("Anthropic or OpenAI API key", out.get("systemMessage", ""))
        self.assertIn("R-5ec4e7", out.get("systemMessage", ""))
        self.assertNotIn("decision", out)  # a report, never an extra turn
        self.assert_no_value(out)
        self.assertEqual(self.digest(), before)

    def test_unchanged_files_are_not_scanned_again_within_a_session(self) -> None:
        self.start()
        with mock.patch.object(secrets, "find", side_effect=AssertionError("scanned")):
            self.assertEqual(self.stop(), {})
            self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="next")
            self.out("PostToolUse", "post_tool_use_bash.json", tool_input={"command": "ls"})

    def env_rule(self, value: str) -> None:
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-e5e5e5: Staging login\n- why: uses %s\n- scope: global\n" % value)
        self.assertIn("Staging login", context(self.start()))  # not a secret yet

    def test_a_value_new_in_env_is_caught_at_the_next_hook(self) -> None:
        value = "hunter" + "3" * 10
        self.env_rule(value)
        (self.project / ".env").write_text("STAGING_PASS=%s\n" % value, encoding="utf-8")
        out = self.out("PostToolUse", "post_tool_use_write.json",
                       tool_input={"file_path": str(self.project / ".env"), "content": "x"})
        self.assertIn("STAGING_PASS", out["systemMessage"])
        self.assertIn("R-e5e5e5", context(out))
        self.assertNotIn(value, json.dumps(out))
        prompt = self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="log in")
        self.assertNotIn(value, json.dumps(prompt))

    def test_a_changed_env_value_is_caught_at_stop(self) -> None:
        value = "hunter" + "4" * 10
        (self.project / ".env").write_text("STAGING_PASS=other-value-123\n", encoding="utf-8")
        self.env_rule(value)
        (self.project / ".env").write_text("STAGING_PASS=%s\n" % value, encoding="utf-8")
        out = self.stop()
        self.assertIn("STAGING_PASS", out["systemMessage"])
        self.assertNotIn(value, json.dumps(out))

    def test_a_new_nested_env_file_is_caught_within_the_session(self) -> None:
        value = "hunter" + "5" * 10
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-e5e5e5: Staging login\n- why: uses %s\n- scope: paths `server/**`\n" % value)
        (self.project / "server").mkdir()
        self.start()
        (self.project / "server" / ".env").write_text("API_PASS=%s\n" % value, encoding="utf-8")
        prompt = self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="log in")
        self.assertIn("API_PASS", prompt["systemMessage"])
        self.assertIn("R-e5e5e5", context(prompt))
        self.assertNotIn(value, json.dumps(prompt))
        read = self.out("PreToolUse", "pre_tool_use_read.json",
                        tool_input={"file_path": str(self.project / "server" / "app.py")})
        self.assertNotIn(value, json.dumps(read))
        self.assertEqual(self.stop(), {})  # reported once

    def test_a_path_rule_is_shown_before_its_value_reaches_a_nested_env(self) -> None:
        value = "hunter" + "7" * 10
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-e5e5e5: Staging login\n- why: uses %s\n- scope: paths `server/**`\n" % value)
        (self.project / "server").mkdir()
        self.start()
        read = self.out("PreToolUse", "pre_tool_use_read.json",
                        tool_input={"file_path": str(self.project / "server" / "app.py")})
        self.assertIn(value, context(read))  # the control: not a secret yet

    def test_a_nested_env_file_made_by_a_tool_is_caught_after_it(self) -> None:
        value = "hunter" + "6" * 10
        self.env_rule(value)
        (self.project / "server").mkdir()
        (self.project / "server" / ".env").write_text("API_PASS=%s\n" % value, encoding="utf-8")
        out = self.out("PostToolUse", "post_tool_use_bash.json", tool_input={"command": "touch server/.env"})
        self.assertIn("API_PASS", out["systemMessage"])
        self.assertNotIn(value, json.dumps(out))

    def test_rules_parsed_from_unchecked_bytes_stay_hidden(self) -> None:
        from nsit import store
        self.start()
        checked = self.permanent.read_bytes()
        self.add_by_hand()
        memory = store.load(self.project)        # parses the unchecked version
        self.permanent.write_bytes(checked)       # then the file goes back, before the hash
        shown = sweep.visible(self.project, memory.rules, hashes=memory.hashes)
        self.assertEqual([r for r in shown if r.kind == "permanent"], [])

    def test_duplicate_id_is_not_offered_nsit_end(self) -> None:
        (self.mem / "temporary.md").write_text(
            "# Temporary rules\n\n" + leaky().replace("- forbid", "- until: 2099-01-01\n- forbid"),
            encoding="utf-8")
        self.add_by_hand()  # the same ID in both files
        out = self.start()
        self.assertIn("R-5ec4e7", out["systemMessage"])
        self.assertNotIn("nsit end", out["systemMessage"])
        self.assertIn("editing the file", out["systemMessage"])

    def test_a_known_secret_is_reported_once_per_session(self) -> None:
        self.add_by_hand()
        self.assertIn("R-5ec4e7", self.start().get("systemMessage", ""))
        self.assertEqual(self.stop(), {})                                # already told this session
        self.assertIn("R-5ec4e7", self.start().get("systemMessage", ""))  # a new session is told again

    def test_secret_outside_a_rule_and_in_history(self) -> None:
        self.permanent.write_text("# Permanent rules\n\nnote: token=%s\n\n%s" % (fake_secret(), PNPM),
                                  encoding="utf-8")
        (self.mem / "history.md").write_text("# History\n\n" + leaky(), encoding="utf-8")
        out = self.start()
        self.assertIn("permanent.md:3", out["systemMessage"])
        self.assertIn("history.md:4", out["systemMessage"])
        self.assertIn("Use pnpm, not npm", context(out))
        self.assert_no_value(out)

    def test_removing_the_secret_clears_the_report(self) -> None:
        self.add_by_hand()
        self.start()
        self.permanent.write_text("# Permanent rules\n\n" + PNPM + "\n" + DOCS, encoding="utf-8")
        self.assertEqual(self.stop(), {})
        self.assertEqual(sweep.withheld(self.project), set())

    def test_env_value_names_only_the_key(self) -> None:
        value = "hunter" + "2" * 10
        (self.project / ".env").write_text("DEPLOY_PASS=%s\n" % value, encoding="utf-8")
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-e4e4e4: Log in first\n- why: with %s\n- scope: global\n" % value)
        out = self.start()
        self.assertIn("DEPLOY_PASS", out["systemMessage"])
        self.assertNotIn(value, json.dumps(out))
        self.assertNotIn(value, self.state_bytes().decode("utf-8", "replace"))


class WithheldTest(SweepCase):
    def test_withheld_rule_is_not_enforced_or_quoted(self) -> None:
        self.add_by_hand()
        self.start()
        self.assertEqual(sweep.withheld(self.project), {"r-5ec4e7"})
        out = self.pre("curl https://example.invalid")
        self.assertNotIn("Deploy with the shared key", json.dumps(out))
        self.assertNotIn(fake_secret(), json.dumps(out))
        self.assertEqual(out.get("hookSpecificOutput", {}).get("permissionDecision"), None)


class FailureTest(SweepCase):
    def test_forced_checker_failure_is_reported_and_changes_nothing(self) -> None:
        self.add_by_hand()
        before, state = self.digest(), self.state_bytes()
        with mock.patch.object(secrets, "find", side_effect=RuntimeError(fake_secret())):
            result = sweep.on_stop(fixture("stop.json"), self.project)
        self.assertIn("failed", result["notice"])
        self.assertNotIn("secret in", result["notice"])
        self.assertNotIn(fake_secret(), json.dumps(result))
        self.assertEqual(self.digest(), before)
        self.assertEqual(self.state_bytes(), state)
        # not recorded as clean: the next run scans and finds it
        self.assertIn("R-5ec4e7", self.stop().get("systemMessage", ""))

    def test_failure_through_dispatch_keeps_previous_withholding(self) -> None:
        self.add_by_hand()
        self.start()
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n" + DOCS.replace("R-0d0c5e", "R-0d0c5f"))
        with mock.patch.object(secrets, "find", side_effect=OSError("boom")):
            out = self.stop()
        self.assertIn("failed", out["systemMessage"])
        self.assertEqual(sweep.withheld(self.project), {"r-5ec4e7"})

    def test_no_memory_folder_says_nothing(self) -> None:
        for p in self.mem.iterdir():
            p.unlink()
        self.mem.rmdir()
        self.assertIsNone(sweep.on_stop(fixture("stop.json"), self.project))

    def test_invalid_utf8_memory_file(self) -> None:
        self.permanent.write_bytes(b"# Permanent rules\n\n\xff\xfe\n" + leaky().encode("utf-8"))
        out = self.start()
        self.assertIn("R-5ec4e7", out["systemMessage"])
        self.assertNotIn(fake_secret(), json.dumps(out))


class RobustTest(SweepCase):
    def test_one_unsafe_file_does_not_stop_the_scan(self) -> None:
        self.add_by_hand()
        (self.tmp / "elsewhere.md").write_text("# History\n", encoding="utf-8")
        (self.mem / "history.md").symlink_to(self.tmp / "elsewhere.md")
        out = self.start()
        self.assertIn("R-5ec4e7", out["systemMessage"])
        self.assertNotIn(fake_secret(), json.dumps(out))

    def test_crlf_line_number(self) -> None:
        text = ("# Permanent rules\n\n" + PNPM + "\n" + leaky()).replace("\n", "\r\n")
        self.permanent.write_bytes(text.encode("utf-8"))
        out = self.start()
        self.assertIn("permanent.md:10`", out["systemMessage"])  # the why line
        self.assertEqual(self.permanent.read_bytes(), text.encode("utf-8"))

    def test_report_is_honest_when_state_cannot_be_saved(self) -> None:
        self.add_by_hand()
        with mock.patch("nsit.env.update_state", side_effect=OSError("disk")):
            result = sweep.on_session_start(fixture("session_start_startup.json"), self.project)
        self.assertIn("R-5ec4e7", result["notice"])
        self.assertNotIn("no longer shows", result["notice"])
        self.assertNotIn(fake_secret(), json.dumps(result))


class NoLeakTest(SweepCase):
    """Every way the secret could still reach Claude: none of them may show it."""

    def post_bash(self, command: str, failed: bool = False) -> dict:
        if failed:
            return self.out("PostToolUseFailure", "post_tool_use_failure_bash.json",
                            tool_input={"command": command}, error="Exit code 1")
        return self.out("PostToolUse", "post_tool_use_bash.json", tool_input={"command": command})

    def merge_leak(self) -> None:
        self.init_repo()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "memory")
        self.start()  # clean, recorded
        self.git("switch", "-q", "-c", "side")
        self.add_by_hand()
        self.git("commit", "-q", "-am", "leak")
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge side", "side")

    def test_merge_during_a_turn_is_caught_after_the_command(self) -> None:
        self.merge_leak()
        post = self.post_bash("git merge side")
        self.assertIn("R-5ec4e7", context(post))  # Claude is told right away
        self.assertIn("R-5ec4e7", post.get("systemMessage", ""))
        for _ in range(2):  # the rule blocks curl, but is withheld: no deny that could quote it
            out = self.pre("curl https://example.invalid")
            self.assertNotIn("permissionDecision", out.get("hookSpecificOutput", {}))
            self.assertNotIn(fake_secret(), json.dumps(out))
        self.assertNotIn(fake_secret(), json.dumps(self.out("UserPromptSubmit", "user_prompt_submit.json",
                                                            prompt="deploy it")))

    def test_failed_merge_is_caught_too(self) -> None:
        self.merge_leak()
        post = self.post_bash("git merge side", failed=True)
        self.assertIn("R-5ec4e7", context(post))
        self.assertNotIn(fake_secret(), json.dumps(post))

    def test_change_with_no_hook_in_between_is_not_shown(self) -> None:
        # the file changes and the very next hook is PreToolUse, which may not read .env:
        # rules from the unscanned file are held back until a scan passes
        self.merge_leak()
        out = self.pre("curl https://example.invalid")
        # still enforced, but named by ID only: no text, no glob, no secret
        self.assertIn("R-5ec4e7", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertNotIn("Deploy with the shared key", json.dumps(out))
        self.assertNotIn(fake_secret(), json.dumps(out))
        read = self.out("PreToolUse", "pre_tool_use_read.json",
                        tool_input={"file_path": str(self.project / "deploy.sh")})
        self.assertNotIn(fake_secret(), json.dumps(read))

    def test_nsit_writes_keep_a_checked_file_shown(self) -> None:
        from nsit import store
        self.start()
        store.add(self.project, store.Rule(title="Run lint first", why="CI fails otherwise",
                                           scope=store.Scope(False, (), (), ("lint",))))
        out = self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="run lint")
        self.assertIn("Run lint first", context(out))
        with mock.patch.object(secrets, "find", side_effect=AssertionError("rescanned")):
            # the store's own write carried the checked hash forward: no rescan needed
            self.assertEqual(self.stop(), {})
            self.assertEqual(sweep.visible(self.project, store.load(self.project).rules),
                             store.load(self.project).rules)

    def test_unreadable_env_hides_changed_rules_and_says_so_once(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        env_file = self.project / ".env"
        env_file.write_text("DEPLOY_PASS=hunter2222222222\n", encoding="utf-8")
        env_file.chmod(0)
        try:
            self.add_by_hand()
            out = self.start()
            self.assertIn("failed", out["systemMessage"])
            self.assertIn("failed", context(out))
            self.assertNotIn(fake_secret(), json.dumps(out))
            self.assertNotIn("Use pnpm, not npm", context(out))  # its file was never checked
            self.assertNotIn(fake_secret(), json.dumps(self.pre("curl https://example.invalid")))
            prompt = self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="next")
            self.assertNotIn("systemMessage", prompt)  # reported once per session, not every turn
            self.assertEqual(self.stop(), {})
        finally:
            env_file.chmod(0o600)
        self.assertIn("R-5ec4e7", self.stop()["systemMessage"])  # readable again: the scan passes

    def test_state_that_cannot_be_saved_shows_nothing(self) -> None:
        self.add_by_hand()
        real = sweep.env.update_state

        def broken(root, fn, session=None):
            if session is None:
                raise OSError("disk full")
            return real(root, fn, session=session)
        with mock.patch.object(sweep.env, "update_state", side_effect=broken):
            out = self.start()
        self.assertIn("R-5ec4e7", out["systemMessage"])
        self.assertIn("could not save", out["systemMessage"])
        self.assertNotIn(fake_secret(), json.dumps(out))
        self.assertNotIn("Deploy with the shared key", json.dumps(out))
        self.assertNotIn(fake_secret(), json.dumps(self.pre("curl https://example.invalid")))

    def test_stale_reference_holding_a_secret_is_not_quoted(self) -> None:
        name = "keys/%s.pem" % fake_secret()
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-7e7e7e: Sign releases\n- why: releases are signed\n- scope: global\n"
                    "- refs: `%s`\n" % name)
        out = self.start()
        self.assertIn("R-7e7e7e", out["systemMessage"])
        self.assertNotIn(fake_secret(), json.dumps(out))
        self.assertNotIn(fake_secret(), self.state_bytes().decode("utf-8", "replace"))

    def test_expiry_notice_names_a_withheld_rule_by_id_only(self) -> None:
        from nsit import expiry, store
        (self.mem / "temporary.md").write_text(
            "# Temporary rules\n\n## R-1e1e1e: Freeze checkout\n- why: redesign\n- scope: global\n"
            "- until: merged `feat-%s` -> main\n" % fake_secret(), encoding="utf-8")
        self.start()
        rule = next(r for r in store.load(self.project).rules if r.id == "R-1e1e1e")
        out = expiry._report(self.project, None, [(rule, "main contains it")], [], 4000)
        self.assertIn("R-1e1e1e", json.dumps(out))
        self.assertNotIn(fake_secret(), json.dumps(out))


class SecondReviewTest(SweepCase):
    def test_expiry_evidence_from_the_until_text_is_withheld(self) -> None:
        (self.mem / "temporary.md").write_text(
            "# Temporary rules\n\n## R-1e1e1e: Keep the old key file\n- why: legacy\n- scope: global\n"
            "- until: missing `keys/%s.pem`\n" % fake_secret(), encoding="utf-8")
        out = self.start()
        self.assertIn("R-1e1e1e", json.dumps(out))
        self.assertNotIn(fake_secret(), json.dumps(out))

    def test_hand_edit_during_a_turn_still_blocks_by_id_only(self) -> None:
        self.start()
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-b10c4d: Never publish by hand\n- why: CI publishes\n- scope: global\n"
                    "- forbid: commands `npm publish`\n- enforce: block\n")
        out = self.pre("npm publish")
        spec = out.get("hookSpecificOutput", {})
        self.assertEqual(spec.get("permissionDecision"), "deny")
        self.assertIn("R-b10c4d", spec.get("permissionDecisionReason", ""))
        self.assertNotIn("Never publish by hand", json.dumps(out))
        self.assertNotIn("CI publishes", json.dumps(out))
        self.assertNotIn("npm publish`", spec.get("permissionDecisionReason", ""))

    def test_recovered_write_keeps_the_file_checked(self) -> None:
        from nsit import store
        self.start()

        def crash(stage: str) -> None:
            if stage == "recorded":
                raise KeyboardInterrupt
        with mock.patch.object(store, "_checkpoint", side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                store.add(self.project, store.Rule(title="Run lint first", why="CI fails otherwise"))
        out = self.start()
        self.assertIn("Run lint first", context(out))
        self.assertIn("Keep docs short", context(out))

    def test_env_value_wrapped_across_lines(self) -> None:
        (self.project / ".env").write_text("DB_PASS=Tr0ub4dor&3xyzQ9 horse\n", encoding="utf-8")
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-3a3a3a: Seed the database\n- why: uses Tr0ub4dor&3xyzQ9\n  horse\n- scope: global\n")
        out = self.start()
        self.assertIn("DB_PASS", out["systemMessage"])
        self.assertIn("R-3a3a3a", out["systemMessage"])
        self.assertNotIn("Tr0ub4dor", json.dumps(out))


class QuestionsTest(SweepCase):
    def test_env_value_with_state_unsaved_at_session_start(self) -> None:
        value = "hunter" + "6" * 10
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-e6e6e6: Staging login\n- why: uses %s\n- scope: global\n" % value)
        self.start()
        (self.project / ".env").write_text("STAGING_PASS=%s\n" % value, encoding="utf-8")
        real = sweep.env.update_state

        def broken(root, fn, session=None):
            if session is None:
                raise OSError("disk full")
            return real(root, fn, session=session)
        with mock.patch.object(sweep.env, "update_state", side_effect=broken):
            out = self.start()
            later = [self.pre("ls"), self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="log in")]
        self.assertIn("could not save", out["systemMessage"])
        for o in [out] + later:
            self.assertNotIn(value, json.dumps(o))

    def test_nested_env_value_with_state_unsaved_at_session_start(self) -> None:
        value = "hunter" + "8" * 10
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-e8e8e8: Staging login\n- why: uses %s\n- scope: paths `server/**`\n" % value)
        (self.project / "server").mkdir()
        self.start()
        (self.project / "server" / ".env").write_text("STAGING_PASS=%s\n" % value, encoding="utf-8")
        real = sweep.env.update_state

        def broken(root, fn, session=None):
            if session is None:
                raise OSError("disk full")
            return real(root, fn, session=session)
        read = {"file_path": str(self.project / "server" / "app.py")}
        with mock.patch.object(sweep.env, "update_state", side_effect=broken):
            out = self.start()
            later = [self.out("PreToolUse", "pre_tool_use_read.json", tool_input=read),
                     self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="log in"),
                     self.out("PreToolUse", "pre_tool_use_read.json", tool_input=read)]
        self.assertIn("could not save", out["systemMessage"])
        for o in [out] + later:
            self.assertNotIn(value, json.dumps(o))

    def path_rule(self, value: str) -> dict:
        with open(str(self.permanent), "a", encoding="utf-8") as f:
            f.write("\n## R-e9e9e9: Staging login\n- why: uses %s\n- scope: paths `server/**`\n" % value)
        (self.project / "server").mkdir(exist_ok=True)
        return {"file_path": str(self.project / "server" / "app.py")}

    def test_an_unlistable_project_hides_rules_until_a_scan_passes(self) -> None:
        value = "hunter" + "9" * 10
        read = self.path_rule(value)
        self.start()  # no .env yet: the saved fingerprint is that of no files
        (self.project / "server" / ".env").write_text("STAGING_PASS=%s\n" % value, encoding="utf-8")
        real = os.scandir
        top = os.path.realpath(str(self.project))

        def unlistable(path=".", *a, **kw):
            if os.path.realpath(os.fspath(path)) == top:
                raise PermissionError("flaky")
            return real(path, *a, **kw)
        with mock.patch.object(os, "scandir", unlistable):
            outs = [self.out("PreToolUse", "pre_tool_use_read.json", tool_input=read),
                    self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="log in"),
                    self.out("PreToolUse", "pre_tool_use_read.json", tool_input=read)]
        outs.append(self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="again"))
        outs.append(self.out("PreToolUse", "pre_tool_use_read.json", tool_input=read))
        self.assertIn("STAGING_PASS", outs[3].get("systemMessage", ""))
        for o in outs:
            self.assertNotIn(value, json.dumps(o))

    def test_a_deleted_nested_env_hides_rules_until_the_next_scan(self) -> None:
        value = "hunter" + "1" * 10
        read = self.path_rule(value)
        (self.project / "server" / ".env").write_text("OTHER_PASS=other-value-123\n", encoding="utf-8")
        self.start()
        (self.project / "server" / ".env").unlink()
        self.assertNotIn(value, json.dumps(self.out("PreToolUse", "pre_tool_use_read.json", tool_input=read)))
        self.out("UserPromptSubmit", "user_prompt_submit.json", prompt="next")
        self.assertIn(value, context(self.out("PreToolUse", "pre_tool_use_read.json", tool_input=read)))

    def test_an_env_rewritten_with_the_same_size_and_mtime_is_noticed(self) -> None:
        value = "hunter" + "2" * 10
        read = self.path_rule(value)
        env_file = self.project / "server" / ".env"
        env_file.write_text("STAGING_PASS=%s\n" % ("z" * len(value)), encoding="utf-8")
        self.start()
        st = os.stat(str(env_file))
        with open(str(env_file), "r+", encoding="utf-8") as f:  # same inode and size
            f.write("STAGING_PASS=%s\n" % value)
        os.utime(str(env_file), ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertNotIn(value, json.dumps(self.out("PreToolUse", "pre_tool_use_read.json", tool_input=read)))

    def test_session_rules_stay_separate_while_held(self) -> None:
        a, b = "00000000-0000-4000-8000-00000000000a", "00000000-0000-4000-8000-00000000000b"
        (self.mem / "temporary.md").write_text(
            "# Temporary rules\n\n## R-5e5a00: No deploy in session A\n- why: demo\n- scope: global\n"
            "- forbid: commands `make deploy`\n- enforce: block\n- until: session %s\n" % a, encoding="utf-8")
        for sid in (a, b):
            self.out("SessionStart", "session_start_startup.json", session_id=sid)
        with open(str(self.mem / "temporary.md"), "a", encoding="utf-8") as f:
            f.write("\n<!-- a note by hand -->\n")

        def deploy(sid: str) -> str:
            out = self.out("PreToolUse", "pre_tool_use_bash.json", session_id=sid,
                           tool_input={"command": "make deploy"})
            return out.get("hookSpecificOutput", {}).get("permissionDecision", "")
        self.assertEqual(deploy(b), "")
        self.assertEqual(deploy(a), "deny")

    def test_rule_that_expires_in_the_same_hook_is_not_reported(self) -> None:
        self.init_repo()
        (self.mem / "temporary.md").write_text(
            "# Temporary rules\n\n## R-0e0e0e: Use the temp key\n- why: key %s\n- scope: global\n"
            "- until: date 2020-01-01\n" % fake_secret(), encoding="utf-8")
        out = self.start()
        self.assertNotIn("temporary.md:", out.get("systemMessage", ""))
        self.assertNotIn("editing the file", json.dumps(out))
        self.assertIn("R-0e0e0e", json.dumps(out))  # its ending is still announced, by ID
        self.assertNotIn(fake_secret(), json.dumps(out))
        self.assertNotIn(fake_secret(), (self.mem / "history.md").read_text(encoding="utf-8"))
        self.assertNotIn(fake_secret(), self.state_bytes().decode("utf-8", "replace"))

    def test_branch_name_holding_a_secret_is_not_saved(self) -> None:
        self.init_repo()
        branch = "feat-" + fake_secret()
        (self.mem / "temporary.md").write_text(
            "# Temporary rules\n\n## R-0f0f0f: Freeze checkout\n- why: redesign\n- scope: global\n"
            "- until: merged `%s` -> main\n" % branch, encoding="utf-8")
        self.git("switch", "-q", "-c", branch)
        self.git("commit", "-q", "--allow-empty", "-m", "work")
        self.git("switch", "-q", "main")
        out = self.start()
        self.assertNotIn(fake_secret(), json.dumps(out))
        self.assertNotIn(fake_secret(), self.state_bytes().decode("utf-8", "replace"))


class HookRunTest(SweepCase):
    def test_real_hook_process(self) -> None:
        self.add_by_hand()
        data = fixture("session_start_startup.json")
        data["cwd"] = str(self.project)
        proc = run_hook("SessionStart", json.dumps(data).encode("utf-8"))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, b"")
        out = json.loads(proc.stdout)
        self.assertIn("R-5ec4e7", out["systemMessage"])
        self.assertNotIn(fake_secret().encode(), proc.stdout)


if __name__ == "__main__":
    import unittest
    unittest.main()
