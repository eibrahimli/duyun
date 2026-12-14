"""T06: the remember skill, cue nudges, failure signatures, confirmed fixes and the Stop backstop."""
from __future__ import annotations

import importlib.util
import json
import re
from unittest import mock

from support import SOLUTION, ProjectCase, fixture, run_hook

from nsit import capture, env, secrets

SESSION = "00000000-0000-4000-8000-000000000001"
PROMPT_A = "00000000-0000-4000-8000-0000000000aa"
PROMPT_B = "00000000-0000-4000-8000-0000000000bb"


def load_dispatch():
    spec = importlib.util.spec_from_file_location("nsit_dispatch_t06", str(SOLUTION / "hooks" / "dispatch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dispatch = load_dispatch()


def fake_secret() -> str:
    return "sk-ant-" + "x" * 24


class CaptureCase(ProjectCase):
    """Drives the hooks in this process through dispatch.handle, as Claude Code would."""

    def event(self, name: str, fixture_name: str, **changes) -> str:
        data = fixture(fixture_name)
        data["cwd"] = str(self.project)
        data.update(changes)
        return dispatch.handle(name, json.dumps(data).encode("utf-8"))

    def prompt(self, text: str, prompt_id: str = PROMPT_A) -> str:
        return self.event("UserPromptSubmit", "user_prompt_submit.json", prompt=text, prompt_id=prompt_id)

    def bash_fail(self, command: str, code: int = 1, prompt_id: str = PROMPT_A, **changes) -> str:
        return self.event("PostToolUseFailure", "post_tool_use_failure_bash.json", prompt_id=prompt_id,
                          tool_input={"command": command}, error="Exit code %d\nsome output" % code, **changes)

    def ok(self, command: str, prompt_id: str = PROMPT_A, **changes) -> str:
        return self.event("PostToolUse", "post_tool_use_bash.json", prompt_id=prompt_id,
                          tool_input={"command": command}, **changes)

    def stop(self, active: bool = False, prompt_id: str = PROMPT_A) -> str:
        return self.event("Stop", "stop.json", stop_hook_active=active, prompt_id=prompt_id)

    def stop_reason(self) -> str:
        out = self.stop()
        if not out:
            return ""
        data = json.loads(out)
        self.assertEqual(data["decision"], "block")
        return data["reason"]

    def session_bytes(self) -> bytes:
        path = self.project / ".claude" / "project-memory" / ".state" / ("session-%s.json" % SESSION)
        return path.read_bytes() if path.exists() else b""


# ---------------------------------------------------------------- cues

class CueTest(CaptureCase):
    CUES = [
        "From now on use pnpm, npm breaks the lockfile.",
        "Always run make lint before you commit.",
        "Never edit the generated files in dist/.",
        "Don't touch the migrations folder.",
        "Don’t use moment.js here.",
        "do not add new dependencies",
        "Stop adding console.log calls.",
        "Use httpx instead of requests.",
        "We decided to keep the API versioned under /v2.",
        "We agreed on tabs for the Makefile.",
        "Keep the feature flag on until the redesign is merged.",
        "For now, skip the flaky e2e suite.",
        "Use UTC in logs because the servers span time zones.",
        "No, use the staging database.",
        "That's wrong, the config lives in config/app.toml.",
    ]
    NEUTRAL = [
        "Add a login page to the app.",
        "Run the tests and fix any failures.",
        "What does parse_config do?",
        "Refactor utils.py into two modules.",
        "Can you explain this stack trace?",
        "Stop the dev server.",
    ]

    STRONG = [
        "From now on use pnpm, npm breaks the lockfile.",
        "Always run make lint before you commit.",
        "Never edit the generated files in dist/.",
        "Don't touch the migrations folder.",
        "Don’t use moment.js here.",
        "do not add new dependencies",
        "Stop adding console.log calls.",
        "Use httpx instead of requests.",
        "We decided to keep the API versioned under /v2.",
        "We agreed on tabs for the Makefile.",
        "For now, skip the flaky e2e suite.",
        "No, use the staging database.",
        "That's wrong, the config lives in config/app.toml.",
        "Please don't push to main.",
        "You should always run make lint.",
        "We never deploy on Fridays.",
        "OK, and never commit .env files.",
    ]
    WEAK_ONLY = [
        "That's all for now, thanks.",
        "Let's leave it for now.",
        "We don't have tests for that module yet.",
        "You don't need to rerun the build.",
        "The tests stop passing after the upgrade.",
        "I used yarn instead of npm yesterday.",
        "Keep the feature flag on until the redesign is merged.",
        "Use UTC in logs because the servers span time zones.",
        "Fix the import because CI is red.",
        "Wait until the server starts.",
        "Why does the build always fail?",
        "Should we use pnpm from now on?",
        "The job never finishes on CI.",
    ]
    IDIOMS = [
        "Never mind, let's look at the parser.",
        "Don't worry about the tests.",
        "I don't know why it fails.",
        "I don't think that matters.",
        "I don't understand this error.",
        "I don't care which name you pick.",
        "Do not worry about formatting.",
        "Don't forget to run the tests.",
    ]

    def test_strong_cues_arm_the_backstop(self) -> None:
        for text in self.STRONG:
            with self.subTest(text=text):
                self.assertTrue(capture.has_cue(text))
                self.assertTrue(capture.strong_cue(text))

    def test_weak_cues_only_nudge(self) -> None:
        for text in self.WEAK_ONLY:
            with self.subTest(text=text):
                self.assertTrue(capture.has_cue(text))
                self.assertFalse(capture.strong_cue(text))

    def test_idioms_are_not_cues(self) -> None:
        for text in self.IDIOMS:
            with self.subTest(text=text):
                self.assertFalse(capture.has_cue(text))
                self.assertFalse(capture.strong_cue(text))

    def test_cue_phrases_are_found(self) -> None:
        for text in self.CUES:
            with self.subTest(text=text):
                self.assertTrue(capture.has_cue(text))

    def test_neutral_prompts_have_no_cue(self) -> None:
        for text in self.NEUTRAL:
            with self.subTest(text=text):
                self.assertFalse(capture.has_cue(text))

    def test_fenced_code_is_ignored(self) -> None:
        text = "Why does this fail?\n\n```python\n# never do this\nif x: always()\n```\n"
        self.assertFalse(capture.has_cue(text))
        self.assertFalse(capture.has_cue("Look:\n~~~\ndon't\n~~~"))
        self.assertFalse(capture.has_cue("Unclosed fence:\n```\nnever ever"))

    def test_long_pasted_block_is_ignored(self) -> None:
        log = "\n".join("12:00:%02d WARN worker %d: never retried, don't panic" % (i, i) for i in range(20))
        self.assertFalse(capture.has_cue("Here is the log:\n" + log + "\n\nWhat happened?"))
        self.assertFalse(capture.has_cue("Trace:\n" + "    at never.js:%d\n" * 3))
        self.assertFalse(capture.has_cue("x" * 500 + " always " + "y" * 500))

    def test_unfenced_traceback_is_ignored(self) -> None:
        frames = "".join('  File "app/mod%d.py", line %d, in run\n    always_retry(x)\n' % (i, i) for i in range(12))
        text = "Traceback (most recent call last):\n" + frames + "TypeError: don't pass int\n\nWhat is wrong?"
        self.assertFalse(capture.has_cue(text))

    def test_long_list_of_rules_still_counts(self) -> None:
        rules = "\n".join("- rule %d: never edit dist/" % i for i in range(12))
        self.assertTrue(capture.has_cue("Rules for this repo:\n" + rules))

    def test_nudge_survives_a_state_write_failure(self) -> None:
        with mock.patch.object(env, "update_state", side_effect=env.Unsafe("x", "a symlink")):
            out = json.loads(self.prompt("From now on use pnpm."))
        self.assertEqual(out["hookSpecificOutput"]["additionalContext"], capture.NUDGE)

    def test_cue_outside_a_paste_still_counts(self) -> None:
        log = "\n".join("line %d" % i for i in range(20))
        self.assertTrue(capture.has_cue("```\n" + log + "\n```\n\nFrom now on, run the linter first."))

    def test_prompt_with_cue_gets_one_nudge(self) -> None:
        out = json.loads(self.prompt("From now on always use pnpm. Never npm. Don't forget, because lockfiles."))
        self.assertEqual(out, {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                                      "additionalContext": capture.NUDGE}})
        self.assertIn("never-say-it-twice:remember", capture.NUDGE)

    def test_neutral_prompt_gets_nothing(self) -> None:
        self.assertEqual(self.prompt("Add a login page to the app."), "")
        self.assertEqual(self.session_bytes(), b"")

    def test_hook_subprocess_exact_output(self) -> None:
        data = fixture("user_prompt_submit.json")
        data["cwd"] = str(self.project)
        res = run_hook("UserPromptSubmit", json.dumps(data).encode("utf-8"))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout), {"hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": capture.NUDGE}})

    def test_invalid_utf8_prompt_exits_quietly(self) -> None:
        raw = b'{"hook_event_name": "UserPromptSubmit", "prompt": "\xff\xfe never", "session_id": "s1"}'
        res = run_hook("UserPromptSubmit", raw)
        self.assertEqual((res.returncode, res.stderr), (0, b""))


# ---------------------------------------------------------------- failure signatures

class SignatureTest(CaptureCase):
    def sig(self, command: str, error: str = "Exit code 1\nboom"):
        return capture.signature(command, error, str(self.project), self.project)

    def test_executable_exit_code_and_plain_first_argument(self) -> None:
        self.assertEqual(self.sig("npm test"), ("npm", 1, "test"))
        self.assertEqual(self.sig("npm run test:unit -- --watch", "Exit code 3"), ("npm", 3, "run"))
        self.assertEqual(self.sig("/usr/local/bin/make build ENV=dev", "Exit code 2"), ("make", 2, "build"))
        self.assertEqual(self.sig("pytest tests/unit"), ("pytest", 1, None))
        self.assertEqual(self.sig("ls -la"), ("ls", 1, None))

    def test_cd_and_output_filters_are_skipped(self) -> None:
        self.assertEqual(self.sig("cd frontend && npm test"), ("npm", 1, "test"))
        self.assertEqual(self.sig("npm test 2>&1"), ("npm", 1, "test"))

    def test_unclear_commands_give_no_signature(self) -> None:
        self.assertIsNone(self.sig("npm install && npm test"))
        self.assertIsNone(self.sig("echo 'unclosed"))
        self.assertIsNone(self.sig("npm test", "Interrupted"))
        for command in ("npm test | tail -20", "npm test || true", "npm test; echo done", "npm test &",
                        "! npm test", "if true; then npm test; fi"):  # the status may not be npm test's
            with self.subTest(command=command):
                self.assertIsNone(self.sig(command))

    def test_first_argument_only_when_it_looks_like_a_subcommand(self) -> None:
        self.assertEqual(self.sig("login Summer2024"), ("login", 1, None))  # passes the secret check
        self.assertEqual(self.sig("login hunter2"), ("login", 1, None))
        self.assertEqual(self.sig("npm run test:unit"), ("npm", 1, "run"))
        self.assertEqual(self.sig("make build-all"), ("make", 1, "build-all"))

    def test_curl_with_credentials_leaves_only_curl(self) -> None:
        url = "https://deploy:" + fake_secret() + "@api.example.invalid/v1/items"
        self.assertEqual(self.sig("curl %s" % url, "Exit code 22"), ("curl", 22, None))
        self.assertEqual(self.sig("curl -H 'Authorization: Bearer %s' %s" % (fake_secret(), url), "Exit code 6"),
                         ("curl", 6, None))

    def test_secret_first_argument_is_dropped(self) -> None:
        self.assertEqual(self.sig("./deploy.sh %s" % fake_secret()), ("deploy.sh", 1, None))

    def test_env_value_first_argument_is_dropped(self) -> None:
        (self.project / ".env").write_text("DEPLOY_TOKEN=hunter2pass\n", encoding="utf-8")
        self.assertEqual(self.sig("login hunter2pass"), ("login", 1, None))

    def test_failed_check_gives_nothing(self) -> None:
        failed = secrets.Verdict(secrets.FAILED, [secrets.FAILED_REASON])
        with mock.patch.object(secrets, "check", return_value=failed):
            self.assertIsNone(self.sig("npm test"))
            self.assertEqual(self.bash_fail("npm test"), "")
        self.assertNotIn(b"failures", self.session_bytes())

    def test_check_that_raises_records_nothing(self) -> None:
        with mock.patch.object(secrets, "check", side_effect=RuntimeError("boom")):
            self.assertEqual(self.bash_fail("npm test"), "")
        self.assertNotIn(b"failures", self.session_bytes())

    def test_state_holds_no_output_and_no_arguments(self) -> None:
        url = "https://deploy:" + fake_secret() + "@api.example.invalid/v1/items"
        self.assertEqual(self.bash_fail("curl -s %s" % url, code=22), "")
        self.bash_fail("npm test --reporter=dot", code=1)
        raw = self.session_bytes()
        self.assertIn(b"failures", raw)
        for word in (fake_secret(), "example.invalid", "deploy", "curl", "npm", "reporter", "some output"):
            self.assertNotIn(word.encode(), raw)
        state = env.read_state(self.project, SESSION)
        self.assertEqual(len(state["capture"]["failures"]), 2)

    def test_state_holds_no_hash_of_the_whole_command(self) -> None:
        import hashlib
        words = ["mysql", "-pS3cretPass", "db"]  # a password the secret check can't see
        self.bash_fail(" ".join(words))
        raw = self.session_bytes()
        self.assertIn(b"failures", raw)
        for k in range(1, len(words) + 1):
            for tag in ("cmd", "args", ""):
                digest = hashlib.sha256("\0".join(([tag] if tag else []) + words[:k]).encode()).hexdigest()
                self.assertNotIn(digest.encode(), raw)
        self.assertNotIn(b"cmd_hash", raw)

    def test_unclear_argument_is_never_hashed(self) -> None:
        self.bash_fail("login Summer2024")
        failure = env.read_state(self.project, SESSION)["capture"]["failures"][0]
        self.assertEqual(failure["sig"], capture._hash("sig", "login", "1", ""))
        self.assertNotIn("job_hash", failure)  # an unclear first argument: never a fix


# ---------------------------------------------------------------- confirmed fixes

FIXES = [
    ("npm test", "pnpm test"),
    ("npm test", "pnpm run test"),
    ("make build", "make build ENV=dev"),
    ("pytest", "python -m pytest"),
    ("cd web && npm run lint", "cd web && yarn lint"),
    ("npm test", "cd . && pnpm test 2>&1"),
    ("make test", "ENV=test make test"),          # T12: an assignment before the command
    ("make test", "cd . && ENV=test make test"),
]
NOT_FIXES = [
    ("npm test", "npm --version"),
    ("npm test", "npm install"),
    ("npm test", "npm test"),
    ("npm test", "pnpm test --help"),
    ("npm test", "cargo test"),
    ("pytest -x", "pytest -q"),
    ("make build A=1", "make build A=2"),
    ("A=1 make build", "A=2 make build"),  # same shape: can't tell it from a rerun without keeping arguments
    ("npm test", "npm test -- -t login"),   # a narrower run
    ("cargo test", "cargo test auth"),
    ("npm test", "pnpm test auth"),
    ("git push", "git push --force"),       # flag-only
    ("git commit -m x", "git commit -m x --no-verify"),
    ("npm install", "npm install --legacy-peer-deps"),
    ("cd a && npm test", "cd b && pnpm test"),  # another folder
    ("npm test", "pnpm test || echo failed"),   # success the shell doesn't prove
    ("npm test", "if true; then pnpm test; fi"),
    ("npm test", "pnpm test | tail -5"),         # a pipe hides pnpm's status (restored after review)
    ("npm test", "pnpm test &"),
    ("npm test", "! pnpm test"),
    ("npm test | tail -5", "pnpm test"),
    ("pytest tests/", "python3 -m pytest tests/"),  # an unclear argument is never compared
    ("login Summer2024", "login2 Summer2024"),
    ("npm test login", "pnpm test checkout"),      # other plain arguments: never compared
    ("make build login", "make build checkout ENV=dev"),
    ("npm test", "pnpm test --filter=auth"),        # another executable with a narrowing flag
    ("pytest", "python3 -m pytest -kauth"),
    ("npm --prefix web test", "pnpm --dir web build"),  # a flag first: the job is unclear
    ("yarn --cwd web test", "pnpm -C web lint"),
    ("npm test", "echo $(pnpm test)"),           # inside $( ): the status is echo's
    ("npm test", "ls \"$(pnpm test)\""),
]


class FixTest(CaptureCase):
    def test_pure_rule(self) -> None:
        for failed, passed in FIXES:
            with self.subTest(failed=failed, passed=passed):
                self.assertTrue(capture.fixes(failed, passed, str(self.project)))
        for failed, passed in NOT_FIXES:
            with self.subTest(failed=failed, passed=passed):
                self.assertFalse(capture.fixes(failed, passed, str(self.project)))

    def test_confirmed_fix_makes_stop_ask_for_a_lesson(self) -> None:
        for failed, passed in FIXES:
            with self.subTest(failed=failed, passed=passed):
                self.setUp_session()
                self.bash_fail(failed)
                self.assertEqual(self.ok(passed), "")
                reason = self.stop_reason()
                self.assertIn("advisory lesson", reason)

    def setUp_session(self) -> None:
        sd = self.project / ".claude" / "project-memory" / ".state"
        for f in sd.glob("session-*.json") if sd.exists() else ():
            f.unlink()

    def test_success_after_an_edit_is_not_a_fix(self) -> None:
        for tool, fixture_name in (("Edit", "post_tool_use_edit.json"), ("Write", "post_tool_use_write.json"),
                                   ("NotebookEdit", "post_tool_use_notebook_edit.json")):
            with self.subTest(tool=tool):
                self.setUp_session()
                self.bash_fail("npm test")
                self.event("PostToolUse", fixture_name, prompt_id=PROMPT_A)
                self.ok("npm test -- -t login")
                self.assertEqual(self.stop(), "")

    def test_edit_by_another_agent_keeps_the_failure(self) -> None:
        self.bash_fail("npm test")
        self.event("PostToolUse", "post_tool_use_edit.json", prompt_id=PROMPT_A, agent_id="a0000000000000001")
        self.ok("pnpm test")
        self.assertIn("advisory lesson", self.stop_reason())

    def test_not_a_fix(self) -> None:
        for failed, passed in NOT_FIXES:
            with self.subTest(failed=failed, passed=passed):
                self.setUp_session()
                self.bash_fail(failed)
                self.ok(passed)
                self.assertEqual(self.stop(), "")

    def test_only_failing_teaches_nothing(self) -> None:
        self.bash_fail("npm test")
        self.bash_fail("npm test")
        self.assertEqual(self.stop(), "")

    def test_fix_in_a_later_prompt_does_not_count(self) -> None:
        self.bash_fail("npm test", prompt_id=PROMPT_A)
        self.ok("pnpm test", prompt_id=PROMPT_B)
        self.assertEqual(self.stop(prompt_id=PROMPT_B), "")

    def test_fix_by_another_agent_does_not_count(self) -> None:
        self.bash_fail("npm test")
        self.ok("pnpm test", agent_id="a0000000000000001", agent_type="general-purpose")
        self.assertEqual(self.stop(), "")

    def test_piped_success_with_no_output_proves_nothing(self) -> None:
        # capture.fixes sees no output, so a pipe still proves nothing there (PipedTest has the hook path)
        self.assertFalse(capture.fixes("npm test", "pnpm test | tail -5", str(self.project)))

    def test_secret_command_failure_is_never_a_fix(self) -> None:
        self.bash_fail("deploy %s" % fake_secret())
        self.ok("deploy --token-file .token")
        self.assertEqual(self.stop(), "")


# ---------------------------------------------------------------- Stop backstop

class StopTest(CaptureCase):
    def test_cue_without_write_blocks_once(self) -> None:
        self.prompt("From now on use pnpm, npm breaks the lockfile.")
        reason = self.stop_reason()
        self.assertTrue(reason.startswith("never-say-it-twice: "))
        self.assertIn("remember skill", reason)
        self.assertEqual(self.stop(active=True), "")
        self.assertEqual(self.stop(), "")  # at most once per prompt, even without stop_hook_active

    def test_reason_reads_as_plain_sentences(self) -> None:
        self.prompt("Never use npm here.")
        self.bash_fail("npm test")
        self.ok("pnpm test")
        reason = self.stop_reason()
        self.assertNotIn("\n", reason)
        self.assertNotIn("`", reason)
        self.assertTrue(reason.endswith("."))
        sentences = [s for s in re.split(r"(?<=\.) ", reason) if s]
        self.assertLessEqual(len(sentences), 2)
        self.assertIn("advisory lesson", reason)
        self.assertIn("rule", reason)

    def test_nsit_write_satisfies_the_backstop(self) -> None:
        self.prompt("From now on use pnpm, npm breaks the lockfile.")
        self.ok("nsit add <<'EOF'\ntitle: Use pnpm, not npm\nkeyword: install\nEOF")
        self.assertEqual(self.stop(), "")

    def test_nsit_read_does_not(self) -> None:
        self.prompt("From now on use pnpm, npm breaks the lockfile.")
        self.ok("nsit similar 'use pnpm'")
        self.ok("nsit list")
        self.assertIn("rule", self.stop_reason())

    def test_write_before_the_fix_does_not_cover_it(self) -> None:
        self.prompt("Never use npm here.")
        self.ok("nsit add <<'EOF'\ntitle: Use pnpm\nkeyword: install\nEOF")
        self.bash_fail("npm test")
        self.ok("pnpm test")
        reason = self.stop_reason()
        self.assertIn("advisory lesson", reason)
        self.assertNotIn("sounds like", reason)

    def test_write_after_the_fix_covers_both(self) -> None:
        self.prompt("Never use npm here.")
        self.bash_fail("npm test")
        self.ok("pnpm test")
        self.ok("nsit add <<'EOF'\ntitle: Use pnpm test\nenforce: advisory\nEOF")
        self.assertEqual(self.stop(), "")

    def test_weak_cue_does_not_arm_the_backstop(self) -> None:
        self.assertIn("additionalContext", self.prompt("Fix the import because CI is red."))
        self.assertEqual(self.stop(), "")

    def test_refused_write_does_not_count(self) -> None:
        self.prompt("From now on use pnpm.")
        self.ok("nsit add <<'EOF' || true\ntitle: Use pnpm\nkeyword: install\nEOF")
        self.assertIn("rule", self.stop_reason())

    def test_ampersand_or_bang_in_the_rule_text_still_counts(self) -> None:
        self.prompt("From now on use pnpm.")
        self.ok("nsit add <<'EOF'\ntitle: Use pnpm & pnpm-lock.yaml\nwhy: npm breaks it ! (twice)\nkeyword: install\nEOF")
        self.assertEqual(self.stop(), "")

    def test_write_after_cd_to_an_unknown_folder_counts(self) -> None:
        self.prompt("From now on use pnpm.")
        self.ok("cd \"$CLAUDE_PROJECT_DIR\" && nsit add <<'EOF'\ntitle: Use pnpm\nkeyword: install\nEOF")
        self.assertEqual(self.stop(), "")

    def test_write_inside_substitution_does_not_count(self) -> None:
        self.prompt("From now on use pnpm.")
        self.ok("echo $(nsit add <<'EOF'\ntitle: Use pnpm\nkeyword: install\nEOF\n)")
        self.assertIn("rule", self.stop_reason())

    def test_replace_by_id_counts_as_a_write(self) -> None:
        self.prompt("From now on use pnpm.")
        self.ok("nsit replace R-abc123 <<'EOF'\ntitle: Use pnpm\nkeyword: install\nEOF")
        self.assertEqual(self.stop(), "")

    def test_replace_of_an_instruction_line_counts_once_the_edit_is_made(self) -> None:
        self.prompt("From now on use pnpm.")
        self.ok("nsit replace CLAUDE.md:3 <<'EOF'\ntitle: Use pnpm\nkeyword: install\nEOF")
        self.event("PostToolUse", "post_tool_use_edit.json", prompt_id=PROMPT_A,
                   tool_input={"file_path": str(self.project / "src" / "app.ts"), "old_string": "a", "new_string": "b"})
        self.assertIn("rule", self.stop_reason())

        self.prompt("From now on use pnpm.", prompt_id=PROMPT_B)
        self.ok("nsit replace CLAUDE.md:3 <<'EOF'\ntitle: Use pnpm\nkeyword: install\nEOF", prompt_id=PROMPT_B)
        self.event("PostToolUse", "post_tool_use_edit.json", prompt_id=PROMPT_B,
                   tool_input={"file_path": str(self.project / "CLAUDE.md"), "old_string": "a", "new_string": "b"})
        self.assertEqual(self.stop(prompt_id=PROMPT_B), "")

    def test_edit_of_another_instruction_file_does_not_count(self) -> None:
        self.prompt("From now on use pnpm.")
        self.ok("nsit replace CLAUDE.md:3 <<'EOF'\ntitle: Use pnpm\nkeyword: install\nEOF")
        self.event("PostToolUse", "post_tool_use_edit.json", prompt_id=PROMPT_A,
                   tool_input={"file_path": str(self.project / "pkg" / "CLAUDE.md"), "old_string": "a",
                               "new_string": "b"})
        self.assertIn("rule", self.stop_reason())

        self.prompt("From now on use pnpm.", prompt_id=PROMPT_B)
        self.ok("nsit replace ./pkg/CLAUDE.md:3 <<'EOF'\ntitle: Use pnpm\nkeyword: install\nEOF", prompt_id=PROMPT_B)
        self.event("PostToolUse", "post_tool_use_edit.json", prompt_id=PROMPT_B,
                   tool_input={"file_path": str(self.project / "pkg" / "CLAUDE.md"), "old_string": "a",
                               "new_string": "b"})
        self.assertEqual(self.stop(prompt_id=PROMPT_B), "")

    def test_instruction_edit_without_a_proposal_does_not_count(self) -> None:
        self.prompt("From now on use pnpm.")
        self.event("PostToolUse", "post_tool_use_edit.json", prompt_id=PROMPT_A,
                   tool_input={"file_path": str(self.project / "CLAUDE.md"), "old_string": "a", "new_string": "b"})
        self.assertIn("rule", self.stop_reason())

    def test_new_prompt_starts_clean(self) -> None:
        self.prompt("From now on use pnpm.", prompt_id=PROMPT_A)
        self.prompt("Add a login page.", prompt_id=PROMPT_B)
        self.assertEqual(self.stop(prompt_id=PROMPT_B), "")

    def test_quiet_turn_passes(self) -> None:
        self.prompt("Add a login page.")
        self.ok("make lint")
        self.assertEqual(self.stop(), "")

    def test_stop_subprocess_exact_output(self) -> None:
        self.prompt("From now on use pnpm, npm breaks the lockfile.")
        data = fixture("stop.json")
        data["cwd"] = str(self.project)
        res = run_hook("Stop", json.dumps(data).encode("utf-8"))
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout), {"decision": "block", "reason": capture.reason(True, False)})
        res = run_hook("Stop", json.dumps(data).encode("utf-8"))
        self.assertEqual((res.returncode, res.stdout), (0, b""))


# ---------------------------------------------------------------- the skill

class SkillTest(CaptureCase):
    def frontmatter(self):
        text = (SOLUTION / "skills" / "remember" / "SKILL.md").read_text(encoding="utf-8")
        m = re.match(r"---\n(.*?)\n---\n(.*)\Z", text, re.S)
        self.assertIsNotNone(m)
        fields = dict(line.split(": ", 1) for line in m.group(1).splitlines())
        return fields, m.group(2)

    def test_description_starts_with_its_triggers(self) -> None:
        fields, _ = self.frontmatter()
        self.assertEqual(fields["name"], "remember")
        self.assertTrue(fields["description"].startswith("Use when"))

    def test_allowed_tools_are_only_the_safe_subcommands(self) -> None:
        fields, _ = self.frontmatter()
        tools = [t.strip() for t in fields["allowed-tools"].split(",")]
        self.assertEqual(tools, ["Bash(nsit add *)", "Bash(nsit list)", "Bash(nsit similar *)",
                                 "Bash(nsit keep *)", "Bash(nsit adopt *)",
                                 "Bash(nsit breach *)"])  # keep: T08; adopt, breach: T09

    def test_body_covers_the_flow(self) -> None:
        _, body = self.frontmatter()
        for needed in ("nsit similar", "nsit add", "--distinct", "nsit replace", "key: value", "JSON",
                       "enforce: advisory", "forbid_command", "until:", ".env", "other arguments"):
            with self.subTest(needed=needed):
                self.assertIn(needed, body)

    def test_skill_asks_who_a_time_limited_rule_is_for(self) -> None:
        """T08: "just for today" could mean this session or the whole project and team."""
        _, body = self.frontmatter()
        for needed in ("just for today", "ask the user", "only this session", "whole project", "teammates"):
            with self.subTest(needed=needed):
                self.assertIn(needed, body)

    def test_skill_never_sends_claude_into_env_files(self) -> None:
        _, body = self.frontmatter()
        self.assertNotIn("sed ", body)
        self.assertNotIn("cut ", body)
        self.assertIn("ask the user", body)

# ---------------------------------------------------------------- T12: piped output

def out(stdout: str, stderr: str = "") -> dict:
    return {"stdout": stdout, "stderr": stderr, "interrupted": False, "isImage": False,
            "noOutputExpected": False}


class PipedTest(CaptureCase):
    """T12 end to end: Claude runs `make test 2>&1 | tail -30`. The pipe exits 0, so Claude
    Code sends PostToolUse, not PostToolUseFailure, and no failure was ever recorded.
    Markers in the output record failures; a piped run proves success only for make, which
    always prints one when it fails (npm prints nothing when a script exits non-zero)."""

    def setUp(self) -> None:
        super().setUp()
        self.prompt("run the tests")

    def piped(self, command: str, stdout: str, stderr: str = "") -> str:
        return self.ok(command, tool_response=out(stdout, stderr))

    def failures(self) -> list:
        return env.read_state(self.project, SESSION).get("capture", {}).get("failures", [])

    def fresh(self) -> None:
        FixTest.setUp_session(self)  # type: ignore[arg-type]
        self.prompt("run the tests")

    def test_failure_seen_through_a_pipe_then_a_piped_make_fix(self) -> None:
        self.piped("make test 2>&1 | tail -30; echo ---; cat Makefile",
                   "make: ENV is not set\nmake: *** [test] Error 1\n---\ntest:\n")
        self.assertEqual(self.failures()[0]["sig"], capture._hash("sig", "make", "2", "test"), "make exits 2")
        self.piped("npm run db:seed 2>&1 | tail -5; ENV=test make test 2>&1 | tail -30", "seeded\ntests ok\n")
        self.assertIn("advisory lesson", self.stop_reason())

    def test_markers_record_failures_for_the_command_they_name(self) -> None:
        cases = [
            ("npm test 2>&1 | tail -20", "npm error Missing script: \"test\"\n", "pnpm test"),
            ("yarn test | head", "error Command failed with exit code 1.\n", "pnpm test"),
            ("pnpm test | tail", " ERR_PNPM_RECURSIVE_RUN_FIRST_FAIL  x\n", "npm test"),
            ("make build 2>&1 | tail", "make[1]: *** [build] Error 1\n", "make build ENV=dev"),
            ("make nope | tail", "make: *** No rule to make target `nope'.  Stop.\n", "make nope ENV=x"),
            ("cd web && npm run lint 2>&1 | tail", "npm ERR! missing script: lint\n", "cd web && yarn lint"),
        ]
        for failed, output, passed in cases:
            with self.subTest(failed=failed):
                self.fresh()
                self.piped(failed, output)
                self.assertEqual(len(self.failures()), 1)
                self.ok(passed)  # a proven success
                self.assertIn("advisory lesson", self.stop_reason())

    def test_command_not_found(self) -> None:
        self.piped("pnpm test 2>&1 | tail -5", "bash: pnpm: command not found\n")
        self.assertEqual(self.failures()[0]["sig"], capture._hash("sig", "pnpm", "127", "test"))
        self.ok("npm test")
        self.assertIn("advisory lesson", self.stop_reason())

    def test_piped_success_counts_only_for_make(self) -> None:
        # review: these still fail but show no marker, or (npm) print none at all
        for failed, passed, output in (("pytest", "python -m pytest 2>&1 | tail -5", "1 failed in 0.1s\n"),
                                       ("npm test", "pnpm test 2>&1 | tail", "ok\n"),
                                       ("npm test", "npm test 2>&1 | tail -3", "> exit 3\n"),
                                       ("cargo test", "cargo test --all 2>&1 | tail", "test result: FAILED\n")):
            with self.subTest(passed=passed):
                self.fresh()
                self.bash_fail(failed)
                self.piped(passed, output)
                self.assertEqual(self.stop(), "")

    def test_head_or_a_cut_output_proves_nothing(self) -> None:
        for passed, output in (("make test ENV=x 2>&1 | head -3", "ok\n"),
                               ("make test ENV=x 2>&1 | tail", "x" * (capture.MAX_OUTPUT + 10))):
            with self.subTest(passed=passed):
                self.fresh()
                self.bash_fail("make test", code=2)
                self.piped(passed, output)
                self.assertEqual(self.stop(), "")

    def test_every_make_failure_shape_is_seen(self) -> None:
        # real GNU make 3.81 output: $(error) and parse errors name the Makefile, not make;
        # a recipe's output without a final newline runs into make's own line; BSD make
        shapes = ("Makefile:2: *** ENV is not set.  Stop.\n",
                  "Makefile:2: *** missing separator.  Stop.\n",
                  "oopsmake: *** [t] Error 1\n",
                  "Makefile:1: config.mk: No such file or directory\nmake: *** No rule to make target `config.mk'.  Stop.\n",
                  "make: *** No targets specified and no makefile found.  Stop.\n",
                  "*** Error code 1\n\nStop.\nmake: stopped in /src\n")
        for output in shapes:
            with self.subTest(output=output):
                self.fresh()
                self.piped("make test 2>&1 | tail", output)
                self.assertEqual(len(self.failures()), 1, "recorded as a failure")
                self.fresh()
                self.bash_fail("make test", code=2)
                self.piped("make test ENV=x 2>&1 | tail", output)
                self.assertEqual(self.stop(), "", "never a fix")

    def test_output_sent_to_a_file_proves_nothing(self) -> None:
        # make's error went to the file, so the output shows nothing: never a fix
        for passed in ("make test ENV=x 2>err.log | tail", "make test ENV=x > build.log 2>&1 | tail",
                       "make test ENV=x &> build.log | tail", "make test ENV=x 2>/dev/null | tail",
                       "make test ENV=x 2>&1 | tail > out.txt", "exec 2>log; make test ENV=x | tail",
                       "{ make test ENV=x; } 2>>err.log | tail", "make test ENV=x 2>&1 >/dev/null | tail"):
            with self.subTest(passed=passed):
                self.fresh()
                self.bash_fail("make test", code=2)
                self.piped(passed, "")
                self.assertEqual(self.stop(), "")

    def test_redirects_that_keep_the_output_still_count(self) -> None:
        for passed in ("make test ENV=x 2>&1 | tail", "make test ENV=x < in.txt 2>&1 | tail -5",
                       "make test ENV=x 2>&1 | tee build.log | tail", "make test ENV=x >&2 | cat"):
            with self.subTest(passed=passed):
                self.fresh()
                self.bash_fail("make test", code=2)
                self.piped(passed, "tests ok\n")
                self.assertIn("advisory lesson", self.stop_reason())

    def test_a_make_marker_blocks_the_make_fix(self) -> None:
        self.bash_fail("make test", code=2)
        self.piped("make test ENV=x 2>&1 | tail", "make: *** [test] Error 1\n")
        self.assertEqual(self.stop(), "")

    def test_a_refused_piped_nsit_add_keeps_the_backstop(self) -> None:
        # review: `nsit add <<EOF ... | tail` that nsit refused must not count as recorded
        self.fresh()
        self.prompt("from now on use pnpm, not npm")
        self.piped("nsit add <<'EOF' 2>&1 | tail -3\ntitle: Use pnpm\nEOF", "nsit: not saved\n")
        self.assertIn("lasting rule", self.stop_reason())

    def test_a_marker_from_another_command_is_not_this_ones(self) -> None:
        self.piped("make test 2>&1 | tail; npm run x | tail", "npm error Missing script\n")
        self.assertEqual(len(self.failures()), 1)  # npm run x, not make test
        self.piped("make test ENV=dev | tail", "ok\n")
        self.assertEqual(self.stop(), "")

    def test_a_marker_with_two_such_jobs_is_unclear(self) -> None:
        self.piped("make a | tail; make b | tail", "make: *** [a] Error 2\n")
        self.assertEqual(self.failures(), [])

    def test_filters_that_change_the_output_prove_nothing(self) -> None:
        for failed in ("make test | grep -v Error", "make test | sort", "make test || true | tail",
                       "make test | tail &", "echo $(make test) | tail"):
            with self.subTest(failed=failed):
                self.fresh()
                self.piped(failed, "make: *** [test] Error 2\n")
                self.assertEqual(self.failures(), [])

    def test_unpiped_success_output_is_not_read(self) -> None:
        self.piped("make test", "make: *** [test] Error 2\n")  # exit 0: PostToolUse is right
        self.assertEqual(self.failures(), [])

    def test_no_failure_markers_and_no_prior_failure_saves_nothing(self) -> None:
        before = self.session_bytes()
        self.piped("make test | tail", "ok\n")
        self.assertEqual(self.session_bytes(), before)

    def test_output_text_is_never_saved(self) -> None:
        self.piped("make test 2>&1 | tail", "make: *** [test] Error 2 SECRETWORD\n")
        self.assertNotIn(b"SECRETWORD", self.session_bytes())
        self.assertNotIn(b"Error 2", self.session_bytes())
