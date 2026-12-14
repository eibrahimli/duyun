"""T11: the secret report. Memory files changed outside nsit are scanned at SessionStart
and Stop; a hit is reported by file, line and detector, its rule is no longer injected
or enforced, and nothing is rewritten. A failed check is reported as such."""
from __future__ import annotations

import hashlib
import importlib.util
import json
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

    def test_unchanged_files_are_not_scanned_again(self) -> None:
        self.start()
        with mock.patch.object(secrets, "find", side_effect=AssertionError("scanned")):
            self.assertEqual(self.stop(), {})
            self.start()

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
