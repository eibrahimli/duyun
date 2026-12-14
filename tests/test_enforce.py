"""T09: enforcement, adoption and approvals: confirmed violations, blocks and when not to
block, clear written rules, adopt, breach and allow, and the PreToolUse gates."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
from pathlib import Path
from unittest import mock

from support import SOLUTION, ProjectCase, fixture

from nsit import cli, enforce, env, secrets, similar, store

SESSION = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"


def load_dispatch():
    spec = importlib.util.spec_from_file_location("nsit_dispatch_t09", str(SOLUTION / "hooks" / "dispatch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dispatch = load_dispatch()


def fake_secret() -> str:
    return "sk-ant-" + "x" * 24


def block(rid: str, title: str, **fields: str) -> str:
    lines = ["## %s: %s" % (rid, title)]
    for key in ("why", "scope", "forbid", "requires", "enforce", "refs", "until", "source"):
        if fields.get(key):
            lines.append("- %s: %s" % (key, fields[key]))
    return "\n".join(lines) + "\n"


PNPM = block("R-3f2a9c", "Use pnpm, not npm", why="npm writes a second lockfile",
             scope="commands `npm *`", forbid="commands `npm install`")
NEVER_NPM = "Never run `npm install`; use `pnpm install`."


class EnforceCase(ProjectCase):
    session = SESSION

    def setUp(self) -> None:
        super().setUp()
        self.mem = self.project / ".claude" / "project-memory"
        self.mem.mkdir(parents=True)
        stubs = self.tmp / "stubs"
        stubs.mkdir()
        for name in ("npm", "pnpm", "make"):
            path = stubs / name
            path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
        git_dir = os.path.dirname(shutil.which("git") or "/usr/bin/git")
        os.environ["PATH"] = os.pathsep.join([str(stubs), git_dir])
        os.environ.pop(enforce_session_var(), None)
        self.calls = 0

    def tearDown(self) -> None:
        os.environ.pop(enforce_session_var(), None)
        super().tearDown()

    # files
    def rules(self, permanent: str = "", temporary: str = "") -> None:
        if permanent:
            (self.mem / "permanent.md").write_text("# Permanent rules\n\n" + permanent, encoding="utf-8")
        if temporary:
            (self.mem / "temporary.md").write_text("# Temporary rules\n\n" + temporary, encoding="utf-8")

    def claude_md(self, *lines: str, rel: str = "CLAUDE.md") -> None:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def loaded(self, rid: str):
        return next((r for r in store.load(self.project).rules if r.id == rid), None)

    # hooks
    def out(self, name: str, fixture_name: str, **changes) -> dict:
        data = fixture(fixture_name)
        data["cwd"] = str(self.project)
        data["session_id"] = self.session
        data.update(changes)
        text = dispatch.handle(name, json.dumps(data).encode("utf-8"))
        return json.loads(text) if text else {}

    def start(self) -> dict:
        return self.out("SessionStart", "session_start_startup.json")

    def tool_id(self) -> str:
        self.calls += 1
        return "toolu_t09_%04d" % self.calls

    def pre(self, command: str, tid: str = None, **changes) -> dict:
        return self.out("PreToolUse", "pre_tool_use_bash.json", tool_input={"command": command},
                        tool_use_id=tid or self.tool_id(), **changes)

    def attempt(self, command: str, succeed: bool = True, **changes) -> dict:
        """PreToolUse, then (unless denied) PostToolUse or PostToolUseFailure, as Claude Code runs them."""
        tid = self.tool_id()
        out = self.pre(command, tid, **changes)
        if decision(out) != "deny":
            if succeed:
                post = self.out("PostToolUse", "post_tool_use_bash.json", tool_input={"command": command},
                                tool_use_id=tid, **changes)
                out["post"] = post
            else:
                self.out("PostToolUseFailure", "post_tool_use_failure_bash.json", tool_input={"command": command},
                         tool_use_id=tid, error="Exit code 1", **changes)
        return out

    def edit(self, path: str, new: str = "b", tool: str = "Edit") -> dict:
        full = path if os.path.isabs(path) else str(self.project / path)
        if tool == "Write":
            ti = {"file_path": full, "content": new}
        elif tool == "NotebookEdit":
            ti = {"notebook_path": full, "new_source": new, "cell_id": "c1"}
        else:
            ti = {"file_path": full, "old_string": "a", "new_string": new}
        return self.out("PreToolUse", "pre_tool_use_edit.json", tool_name=tool, tool_input=ti,
                        tool_use_id=self.tool_id())

    # cli
    def nsit(self, *args: str, stdin: str = "", session: str = None):
        if session:
            os.environ[enforce_session_var()] = session
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(list(args), stdin=io.BytesIO(stdin.encode("utf-8")))
        finally:
            os.environ.pop(enforce_session_var(), None)
        return code, out.getvalue() + err.getvalue()


def enforce_session_var() -> str:
    from nsit import expiry
    return expiry.SESSION_VAR


def decision(out: dict) -> str:
    return out.get("hookSpecificOutput", {}).get("permissionDecision", "")


def reason(out: dict) -> str:
    return out.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")


def context(out: dict) -> str:
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


# ---------------------------------------------------------------- violations and blocks

class ViolationTest(EnforceCase):
    def test_one_violation_blocks_the_next_attempt(self) -> None:
        self.rules(PNPM)
        self.start()
        first = self.attempt("npm install")
        self.assertEqual(decision(first), "deny")
        self.assertIn("Paused once", reason(first))
        self.assertEqual(self.loaded("R-3f2a9c").enforce, "remind", "a pause doesn't count")
        retry = self.attempt("npm install")
        self.assertEqual(decision(retry), "")
        self.assertIn("R-3f2a9c was broken", context(retry["post"]))
        self.assertEqual(self.loaded("R-3f2a9c").enforce, "block", "a successful retry after the pause counts")
        out = self.attempt("npm install")
        self.assertEqual(decision(out), "deny")
        self.assertIn("Blocked", reason(out))
        self.assertIn("npm writes a second lockfile", reason(out))
        self.assertIn("nsit allow R-3f2a9c", reason(out))
        self.assertEqual(decision(self.attempt("cd web && npm install")), "deny")
        self.assertEqual(decision(self.attempt("npm run build")), "")

    def test_a_failed_attempt_does_not_count(self) -> None:
        self.rules(PNPM)
        self.start()
        self.attempt("npm install")  # pause
        self.assertEqual(decision(self.attempt("npm install", succeed=False)), "")
        self.assertEqual(self.loaded("R-3f2a9c").enforce, "remind")
        self.assertEqual(decision(self.pre("npm install")), "")

    def test_only_parts_that_ran_count(self) -> None:
        self.rules(PNPM)
        self.start()
        self.attempt("npm install")  # pause
        self.attempt("npm install || true")  # npm may have failed
        self.assertEqual(self.loaded("R-3f2a9c").enforce, "remind")

    def test_a_lesson_never_blocks(self) -> None:
        self.rules(block("R-1e5500", "Run tests with pnpm", why="npm test fails here",
                         scope="commands `npm test*`", forbid="commands `npm test`", enforce="advisory"))
        self.start()
        self.assertEqual(decision(self.attempt("npm test")), "deny")  # one reminder (R2)
        self.attempt("npm test")
        self.assertEqual(self.loaded("R-1e5500").enforce, "advisory")
        self.assertEqual(decision(self.attempt("npm test")), "")
        code, text = self.nsit("breach", "R-1e5500")
        self.assertEqual(code, 1)
        self.assertIn("lesson", text)

    def test_breach_blocks_from_now_on(self) -> None:
        self.rules(PNPM)
        code, text = self.nsit("breach", "R-3f2a9c")
        self.assertEqual(code, 0, text)
        self.start()
        out = self.pre("npm install")
        self.assertEqual(decision(out), "deny")
        self.assertIn("Blocked", reason(out))
        self.assertNotIn("Paused", reason(out), "a block counts as shown: no second, pause reason")

    def test_requires_rule_violation_and_block(self) -> None:
        self.rules(block("R-0b1c2d", "Run make lint before committing", why="CI rejects unlinted code",
                         scope="commands `git commit *`", requires="`make lint`"))
        self.start()
        self.out("PostToolUse", "post_tool_use_edit.json", tool_use_id=self.tool_id(),
                 tool_input={"file_path": str(self.project / "a.py"), "old_string": "a", "new_string": "b"})
        self.assertEqual(decision(self.attempt("git commit -m x")), "deny")  # pause
        self.attempt("git commit -m x")
        self.assertEqual(self.loaded("R-0b1c2d").enforce, "block")
        self.assertEqual(decision(self.pre("git commit -m y")), "deny")
        self.assertEqual(decision(self.pre("make lint && git commit -m y")), "")


class NoBlockTest(EnforceCase):
    def blocking(self, **fields: str) -> str:
        fields.setdefault("scope", "commands `npm *`")
        fields.setdefault("forbid", "commands `npm install`")
        return block("R-b10c00", "Use pnpm, not npm", why="lockfile", enforce="block", **fields)

    def test_no_block_once_the_rule_ended(self) -> None:
        self.rules(self.blocking())
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "deny")
        store.end(self.project, "R-b10c00", "done", "Jane")
        self.assertEqual(decision(self.pre("npm install")), "")

    def test_live_recheck_ends_a_rule_merged_since_the_last_check(self) -> None:
        self.init_repo()
        self.git("switch", "-q", "-c", "feature")
        (self.project / "f.txt").write_text("f\n", encoding="utf-8")
        self.git("add", "f.txt")
        self.git("commit", "-q", "-m", "feature")
        self.git("switch", "-q", "main")
        main = self.git("rev-parse", "HEAD").strip()
        self.rules(temporary=self.blocking(until="merged `feature` -> `main` (main at %s)" % main))
        self.start()  # sees feature outside main
        self.assertEqual(decision(self.pre("npm install")), "deny")
        self.git("merge", "-q", "--no-ff", "-m", "merge feature", "feature")  # no hook saw it
        out = self.pre("npm install")
        self.assertEqual(decision(out), "")
        self.assertIn("has ended", context(out))
        self.assertIsNone(self.loaded("R-b10c00"))

    def test_no_block_when_the_source_line_changed(self) -> None:
        line = "- Installs go through the workspace tool."
        self.claude_md("# Rules", "", line)
        self.rules(self.blocking(source="CLAUDE.md:3 #%s" % similar.line_hash(line)))
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "deny")
        self.claude_md("# Rules", "", "- Installs go through whatever tool you like.")
        out = self.pre("npm install")
        self.assertEqual(decision(out), "")
        self.assertIn("not blocked", context(out))
        notice = self.start()  # the next session says so, and the rule stops pausing too
        self.assertIn("nsit adopt", notice.get("systemMessage", ""))
        self.session = OTHER
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "")

    def test_no_block_when_a_ref_is_gone(self) -> None:
        (self.project / "package.json").write_text("{}\n", encoding="utf-8")
        self.rules(self.blocking(refs="`package.json`"))
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "deny")
        (self.project / "package.json").unlink()
        self.assertEqual(decision(self.pre("npm install")), "")

    def test_no_block_outside_the_rules_paths(self) -> None:
        (self.project / "api").mkdir()
        (self.project / "web").mkdir()
        self.rules(self.blocking(scope="paths `api/**`"))
        self.start()
        self.assertEqual(decision(self.pre("cd web && npm install")), "")
        self.assertEqual(decision(self.pre("cd api && npm install")), "deny")

    def test_no_block_on_a_command_that_cannot_be_parsed(self) -> None:
        self.rules(self.blocking())
        self.start()
        self.assertEqual(self.pre("npm install 'unterminated"), {})

    def test_an_exception_allows_exactly_one_action(self) -> None:
        self.rules(self.blocking())
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "deny")
        code, text = self.nsit("allow", "R-b10c00", session=SESSION)
        self.assertEqual(code, 0, text)
        out = self.attempt("npm install")
        self.assertEqual(decision(out), "")
        self.assertIn("exception", context(out))
        self.assertIn("Exception for R-b10c00", (self.mem / "history.md").read_text(encoding="utf-8"))
        self.assertEqual(self.loaded("R-b10c00").enforce, "block")
        self.assertEqual(decision(self.pre("npm install")), "deny")

    def test_an_exception_unblocks_an_unseen_rule_without_a_pause(self) -> None:
        self.rules(self.blocking())
        self.nsit("allow", "R-b10c00", session=SESSION)
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "")

    def test_an_exception_stays_in_its_session(self) -> None:
        self.rules(self.blocking())
        self.start()
        self.nsit("allow", "R-b10c00", session=SESSION)
        self.session = OTHER
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "deny", "a parallel session (RF6)")
        self.session = SESSION
        self.out("SessionEnd", "session_end.json")
        self.assertEqual(decision(self.pre("npm install")), "deny", "expires with the session")

    def test_allow_needs_a_session(self) -> None:
        self.rules(self.blocking())
        code, text = self.nsit("allow", "R-b10c00")
        self.assertEqual(code, 1)
        self.assertIn("session", text)


# ---------------------------------------------------------------- clear written rules

class WrittenTest(EnforceCase):
    def test_a_clear_written_rule_pauses_then_blocks(self) -> None:
        self.claude_md("# Project", "", "- " + NEVER_NPM)
        self.start()
        first = self.attempt("npm install")
        self.assertEqual(decision(first), "deny")
        self.assertIn("CLAUDE.md:3", reason(first))
        self.assertNotIn("pnpm install", reason(first), "cited, not quoted")
        self.assertEqual(decision(self.attempt("npm install")), "")  # the retry: a violation
        out = self.attempt("npm install")
        self.assertEqual(decision(out), "deny")
        self.assertIn("Blocked", reason(out))
        self.assertIn("CLAUDE.md:3", reason(out))
        state = (self.mem / ".state" / "state.json").read_text(encoding="utf-8")
        self.assertNotIn("pnpm", state, "no copied text")
        self.assertNotIn("Never", state)
        self.assertEqual(decision(self.pre("npm run build")), "")

    def test_what_derives_nothing(self) -> None:
        self.claude_md("# Project", "",
                       "- Don't run `npm install` without `--frozen-lockfile`.",
                       "- Never commit `.env`.",
                       "- Never run `not-a-program-here x`.",
                       "- Never run `npm install` unless the lockfile changed.",
                       "",
                       "```",
                       NEVER_NPM,
                       "```")
        self.assertEqual(enforce.derive_written(self.project), [])

    def test_what_derives(self) -> None:
        self.claude_md("# Project", "",
                       "- **Never** run `npm install`.",
                       "- Do not edit `dist/**`.",
                       "* must not use `make deploy`")
        found = {(r.source.split(" #")[0], r.forbid.commands, r.forbid.paths)
                 for r in enforce.derive_written(self.project)}
        self.assertEqual(found, {("CLAUDE.md:3", ("npm install", "npm install *"), ()),
                                 ("CLAUDE.md:4", (), ("dist/**",)),
                                 ("CLAUDE.md:5", ("make deploy", "make deploy *"), ())})

    def test_a_written_command_covers_its_arguments(self) -> None:
        # T12 end to end: "Never run `npm publish`." let `npm publish --dry-run` through
        self.claude_md("# Project", "", "- Never run `npm publish`.", "- Never run `npm test *`.")
        self.start()
        self.assertEqual(decision(self.pre("npm publish --dry-run")), "deny")
        self.assertEqual(decision(self.pre("npm publisher")), "")
        found = {r.source.split(" #")[0]: r.forbid.commands for r in enforce.derive_written(self.project)}
        self.assertEqual(found["CLAUDE.md:4"], ("npm test *",), "a glob is kept as written")

    def test_a_memory_rule_without_forbid_is_derived(self) -> None:
        self.rules(block("R-a0a0a0", "Never run `npm install`", why="lockfile", scope="commands `npm *`"))
        self.start()
        self.assertEqual(decision(self.attempt("npm install")), "deny")
        self.attempt("npm install")
        self.assertEqual(self.loaded("R-a0a0a0").enforce, "block")
        self.assertEqual(decision(self.pre("npm install")), "deny")

    def test_a_nested_file_applies_in_its_folder(self) -> None:
        (self.project / "api").mkdir()
        self.claude_md("- " + NEVER_NPM, rel="web/CLAUDE.md")
        self.start()
        self.assertEqual(decision(self.pre("cd api && npm install")), "")
        self.assertEqual(decision(self.pre("cd web && npm install")), "deny")

    def test_end_on_a_derived_rule_only_stops_enforcing_it(self) -> None:
        self.claude_md("- " + NEVER_NPM)
        self.start()
        rid = enforce.derive_written(self.project)[0].id
        before = (self.project / "CLAUDE.md").read_bytes()
        code, text = self.nsit("end", rid, "--reason", "not needed")
        self.assertEqual(code, 0, text)
        self.assertEqual((self.project / "CLAUDE.md").read_bytes(), before)
        self.assertEqual(decision(self.pre("npm install")), "")
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "", "still ended after a rescan")

    def test_list_shows_derived_rules(self) -> None:
        self.claude_md("- " + NEVER_NPM)
        self.start()
        code, text = self.nsit("list")
        self.assertEqual(code, 0)
        self.assertIn("CLAUDE.md:1", text)
        self.assertNotIn("pnpm", text)


# ---------------------------------------------------------------- adopt and private files

class AdoptTest(EnforceCase):
    LINE = "- Deploys go through the release pipeline."

    def test_an_adopted_line_blocks_after_one_violation_without_copying_text(self) -> None:
        self.claude_md("# Project", "", self.LINE)
        code, text = self.nsit("adopt", "CLAUDE.md:3", stdin="forbid_command: make deploy\n")
        self.assertEqual(code, 0, text)
        perm = (self.mem / "permanent.md").read_text(encoding="utf-8")
        self.assertIn("Enforces CLAUDE.md:3", perm)
        self.assertNotIn("release pipeline", perm)
        self.start()
        self.assertEqual(decision(self.attempt("make deploy")), "deny")
        self.attempt("make deploy")
        out = self.attempt("make deploy")
        self.assertEqual(decision(out), "deny")
        self.assertIn("CLAUDE.md:3", reason(out))
        self.assertNotIn("release pipeline", reason(out))

    def test_an_adopted_line_follows_its_files_paths_after_a_restart(self) -> None:
        def deploy_md(folder: str) -> None:
            self.claude_md("---", "paths:", '  - "%s/**"' % folder, "---", "# Deploy", "",
                           "Deploys go through the pipeline, so leave lock files alone.", rel=".claude/rules/deploy.md")
        deploy_md("api")
        code, text = self.nsit("adopt", ".claude/rules/deploy.md:7", stdin="forbid_path: **/*.lock\n")
        self.assertEqual(code, 0, text)
        perm = (self.mem / "permanent.md").read_bytes()
        self.start()
        self.assertEqual(decision(self.edit("api/x.lock", tool="Write")), "deny")
        self.assertEqual(decision(self.edit("web/x.lock", tool="Write")), "")
        deploy_md("web")
        self.session = OTHER
        self.start()
        self.assertEqual(decision(self.edit("api/x.lock", tool="Write")), "")
        self.assertEqual(decision(self.edit("web/x.lock", tool="Write")), "deny")
        self.assertEqual((self.mem / "permanent.md").read_bytes(), perm, "permanent.md is never rewritten")
        listed = self.nsit("list", session=OTHER)[1]
        self.assertIn("scope paths web/**", listed)
        self.assertNotIn("api/**", listed)

    def test_an_adopted_line_whose_file_loses_its_paths_applies_everywhere(self) -> None:
        self.claude_md("---", "paths:", '  - "api/**"', "---", "Deploys go through the pipeline.",
                       rel=".claude/rules/deploy.md")
        self.assertEqual(self.nsit("adopt", ".claude/rules/deploy.md:5", stdin="forbid_path: **/*.lock\n")[0], 0)
        self.claude_md("Deploys go through the pipeline.", rel=".claude/rules/deploy.md")
        self.start()
        self.assertEqual(decision(self.edit("web/x.lock", tool="Write")), "deny")

    def test_an_adopted_files_paths_holding_a_secret_never_reach_state(self) -> None:
        def deploy_md(folder: str) -> None:
            self.claude_md("---", "paths:", '  - "%s/**"' % folder, "---", "Deploys go through the pipeline.",
                           rel=".claude/rules/deploy.md")
        deploy_md("api")
        self.assertEqual(self.nsit("adopt", ".claude/rules/deploy.md:5", stdin="forbid_path: **/*.lock\n")[0], 0)
        self.start()
        deploy_md(fake_secret())
        self.session = OTHER
        self.start()
        state = (self.mem / ".state" / "state.json").read_text(encoding="utf-8")
        self.assertNotIn(fake_secret(), state)
        self.assertEqual(decision(self.edit("api/x.lock", tool="Write")), "deny")  # the saved scope holds

    def test_a_file_whose_paths_now_hold_a_secret_keeps_the_scope_read_before(self) -> None:
        def deploy_md(folder: str) -> None:
            self.claude_md("---", "paths:", '  - "%s/**"' % folder, "---", "Deploys go through the pipeline.",
                           rel=".claude/rules/deploy.md")
        deploy_md("api")
        self.assertEqual(self.nsit("adopt", ".claude/rules/deploy.md:5", stdin="forbid_path: **/*.lock\n")[0], 0)
        deploy_md("web")
        self.start()
        deploy_md(fake_secret())
        self.session = OTHER
        self.start()
        self.assertEqual(decision(self.edit("web/x.lock", tool="Write")), "deny")
        self.assertEqual(decision(self.edit("api/x.lock", tool="Write")), "")

    def test_an_over_long_path_keeps_the_scope_and_the_rest_of_state(self) -> None:
        def deploy_md(folder: str) -> None:
            self.claude_md("---", "paths:", '  - "%s/**"' % folder, "---", "Deploys go through the pipeline.",
                           rel=".claude/rules/deploy.md")
        deploy_md("web")
        self.claude_md("# Project", "", AdoptTest.LINE)
        self.assertEqual(self.nsit("adopt", ".claude/rules/deploy.md:5", stdin="forbid_path: **/*.lock\n")[0], 0)
        self.assertEqual(self.nsit("adopt", "CLAUDE.md:3", stdin="forbid_command: make deploy\n")[0], 0)
        self.start()
        deploy_md("d" * 2000)
        self.claude_md("# Project")  # the other adopted line is gone
        self.session = OTHER
        out = self.start()
        self.assertIn("nsit adopt FILE:LINE", out.get("systemMessage", ""))  # unlinking was still saved
        self.assertEqual(decision(self.pre("make deploy")), "")
        self.assertEqual(decision(self.edit("web/x.lock", tool="Write")), "deny")

    def test_a_failed_check_keeps_the_scope_read_before(self) -> None:
        def deploy_md(folder: str) -> None:
            self.claude_md("---", "paths:", '  - "%s/**"' % folder, "---", "Deploys go through the pipeline.",
                           rel=".claude/rules/deploy.md")
        deploy_md("api")
        self.assertEqual(self.nsit("adopt", ".claude/rules/deploy.md:5", stdin="forbid_path: **/*.lock\n")[0], 0)
        deploy_md("web")
        self.start()
        deploy_md("docs")
        self.session = OTHER
        with mock.patch.object(secrets, "check", return_value=secrets.Verdict(secrets.FAILED, ())):
            self.start()
        self.assertEqual(decision(self.edit("web/x.lock", tool="Write")), "deny")
        self.assertEqual(decision(self.edit("docs/x.lock", tool="Write")), "")

    def test_adopt_then_breach_a_memory_rule(self) -> None:
        self.rules(block("R-c0ffee", "Deploy only through CI", why="audit trail", scope="keywords deploy"))
        code, text = self.nsit("breach", "R-c0ffee")
        self.assertEqual(code, 1)
        self.assertIn("nsit adopt", text)
        self.assertEqual(self.nsit("adopt", "R-c0ffee", stdin="forbid_command: make deploy\n")[0], 0)
        self.assertEqual(self.nsit("breach", "R-c0ffee")[0], 0)
        self.start()
        self.assertEqual(decision(self.pre("make deploy")), "deny")

    def test_adopt_refuses_lines_already_enforced(self) -> None:
        self.claude_md("- " + NEVER_NPM)
        self.start()
        code, text = self.nsit("adopt", "CLAUDE.md:1", stdin="forbid_command: npm install\n")
        self.assertEqual(code, 1)
        self.assertIn("already enforces", text)

    def test_private_files_are_never_opened_adopted_or_scanned(self) -> None:
        self.init_repo()
        for name in ("CLAUDE.local.md", "sub/claude.local.md"):
            self.claude_md("- " + NEVER_NPM, rel=name)
        (self.project / "link").mkdir()
        os.symlink(str(self.project / "CLAUDE.local.md"), str(self.project / "link" / "CLAUDE.md"))
        opened = []
        real_read = env.read_nofollow
        real_open = os.open

        def spy_read(path, limit=None):
            opened.append(str(path))
            return real_read(path, limit)

        def spy_open(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)
        with mock.patch.object(env, "read_nofollow", spy_read), mock.patch.object(os, "open", spy_open):
            self.start()
            self.assertEqual(decision(self.pre("npm install")), "")
            for target in ("CLAUDE.local.md:1", "sub/claude.local.md:1", "link/CLAUDE.md:1"):
                code, text = self.nsit("adopt", target, stdin="forbid_command: npm install\n")
                self.assertEqual(code, 1, target)
                self.assertIn("private", text)
            out = self.edit("CLAUDE.local.md", "token " + fake_secret(), tool="Write")
            self.assertEqual(decision(out), "deny")
            self.assertEqual(decision(self.edit("sub/claude.local.md", "x " + fake_secret())), "deny")
            self.assertEqual(decision(self.edit("link/CLAUDE.md", "x " + fake_secret())), "deny")
        self.assertEqual([p for p in opened if "local.md" in p.casefold()], [])
        self.assertEqual(enforce.derive_written(self.project), [])

    def test_a_secret_in_a_user_level_instruction_file_is_denied(self) -> None:
        home_rules = self.home / ".claude"
        out = self.edit(str(home_rules / "CLAUDE.md"), "key " + fake_secret(), tool="Write")
        self.assertEqual(decision(out), "deny")
        self.assertEqual(decision(self.edit(str(home_rules / "rules" / "x.md"), "k " + fake_secret())), "deny")


# ---------------------------------------------------------------- gates

class GateTest(EnforceCase):
    def test_end_replace_and_allow_ask_for_approval_however_called(self) -> None:
        nsit_path = str(SOLUTION / "bin" / "nsit")
        cli_path = str(SOLUTION / "lib" / "nsit" / "cli.py")
        for command in ("nsit end R-abcdef --reason done", nsit_path + " end R-abcdef --reason done",
                        "python3 %s end R-abcdef --reason x" % cli_path, "python3 -I %s end R-1 --reason x" % nsit_path,
                        "cd sub && nsit replace R-abcdef <<'EOF'\ntitle: x\nEOF", "nsit allow R-abcdef",
                        "true && NSIT_SESSION_ID=x nsit end R-1 --reason y", "bash -c 'nsit end R-1 --reason y'"):
            with self.subTest(command=command):
                out = self.pre(command)
                self.assertEqual(decision(out), "ask")
                self.assertIn("approval", reason(out))
        for command in ("nsit list", "nsit add <<'EOF'\ntitle: x\nEOF", "nsit similar end", "echo nsit"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.pre(command)), "")

    def test_memory_files_are_guarded(self) -> None:
        self.rules(PNPM)
        self.assertEqual(decision(self.edit(".claude/project-memory/permanent.md")), "deny")
        self.assertEqual(decision(self.edit(".claude/project-memory/new.md", tool="Write")), "deny")
        for command in ("echo x >> .claude/project-memory/permanent.md",
                        "cd .claude && echo x > project-memory/temporary.md",
                        "tee -a .claude/project-memory/history.md < x",
                        "cp /tmp/x .claude/project-memory/permanent.md",
                        "mv .claude/project-memory/permanent.md /tmp/",
                        "rm -f .claude/project-memory/permanent.md",
                        "sed -i '' s/a/b/ .claude/project-memory/permanent.md",
                        "truncate -s 0 '%s'" % (self.mem / "permanent.md")):
            with self.subTest(command=command):
                out = self.pre(command)
                self.assertEqual(decision(out), "deny")
                self.assertIn("nsit", reason(out))
        for command in ("cat .claude/project-memory/permanent.md", "sed -n 1p .claude/project-memory/permanent.md",
                        "grep pnpm .claude/project-memory/permanent.md > /tmp/out"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.pre(command)), "")

    def test_a_secret_in_a_claude_md_edit_names_only_the_detector_or_key(self) -> None:
        (self.project / ".env").write_text("DEPLOY_TOKEN=Zq8vLm2pRt5wXy9b\n", encoding="utf-8")
        out = self.edit("CLAUDE.md", "Deploy with Zq8vLm2pRt5wXy9b from now on.")
        self.assertEqual(decision(out), "deny")
        self.assertIn("DEPLOY_TOKEN", reason(out))
        self.assertNotIn("Zq8vLm2pRt5wXy9b", json.dumps(out))
        out = self.edit(".claude/rules/api.md", "key: " + fake_secret(), tool="Write")
        self.assertEqual(decision(out), "deny")
        self.assertNotIn(fake_secret(), json.dumps(out))
        self.assertEqual(decision(self.edit("CLAUDE.md", "Use pnpm, not npm.")), "")
        self.assertEqual(decision(self.edit("src/app.py", "x = '%s'" % fake_secret())), "")

    def test_a_failed_secret_check_denies(self) -> None:
        with mock.patch.object(secrets, "check", return_value=secrets.Verdict(secrets.FAILED, ["x"])):
            out = self.edit("CLAUDE.md", "Use pnpm.")
        self.assertEqual(decision(out), "deny")
        self.assertIn("check", reason(out))
        with mock.patch.object(enforce, "_new_texts", side_effect=RuntimeError("boom")):
            self.assertEqual(decision(self.edit("CLAUDE.md", "Use pnpm.")), "deny")

    def test_an_internal_error_lets_the_action_through(self) -> None:
        self.rules(block("R-b10c00", "Use pnpm", scope="commands `npm *`", forbid="commands `npm install`",
                         enforce="block"))
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "deny")
        with mock.patch.object(enforce, "_enforce", side_effect=RuntimeError("boom")):
            self.assertEqual(self.pre("npm install"), {})  # delivery saw the rule already: no pause either
        with mock.patch.object(enforce, "_shell_writes_memory", side_effect=RuntimeError("boom")):
            self.assertEqual(decision(self.pre("echo x >> .claude/project-memory/permanent.md")), "")


class ReviewFindingsTest(EnforceCase):
    """Regression tests for the T09 review findings."""

    BLOCKING = block("R-b10c00", "Use pnpm, not npm", why="lockfile", scope="commands `npm *`",
                     forbid="commands `npm install`", enforce="block")

    def session_file(self, sid: str = SESSION) -> Path:
        return self.mem / ".state" / ("session-%s.json" % sid)

    def test_one_exception_covers_one_action_not_two_in_one_command(self) -> None:
        (self.project / "a").mkdir()
        (self.project / "b").mkdir()
        self.rules(self.BLOCKING)
        self.start()
        self.pre("npm install")
        self.nsit("allow", "R-b10c00", session=SESSION)
        both = self.attempt("cd a && npm install && cd ../b && npm install")
        self.assertEqual(decision(both), "deny")
        self.assertIn("one action", reason(both))
        self.assertIn("R-b10c00", reason(both))
        self.assertNotIn("used:", (self.mem / "history.md").read_text(encoding="utf-8")
                         if (self.mem / "history.md").exists() else "")
        first = self.attempt("cd a && npm install")
        self.assertEqual(decision(first), "", "the exception is still there for one install")
        self.assertEqual(decision(self.attempt("cd b && npm install")), "deny", "and only one")

    def test_one_exception_on_a_remind_rule_covers_one_action(self) -> None:
        self.rules(PNPM)
        self.start()
        self.attempt("npm install")  # pause: now shown
        self.nsit("allow", "R-3f2a9c", session=SESSION)
        out = self.attempt("npm install && cd b && npm install")
        self.assertEqual(decision(out), "deny")
        self.assertEqual(self.loaded("R-3f2a9c").enforce, "remind")
        self.assertEqual(decision(self.attempt("npm install")), "")
        self.assertEqual(self.loaded("R-3f2a9c").enforce, "remind", "the exception covered this one")

    def test_one_exception_lets_one_of_two_parallel_calls_through(self) -> None:
        self.rules(self.BLOCKING)
        self.start()
        self.nsit("allow", "R-b10c00", session=SESSION)
        stale = env.read_state(self.project, SESSION)
        real = env.read_state

        def read(root, session=None):  # both calls read the state before either one wrote
            return json.loads(json.dumps(stale)) if session == SESSION else real(root, session)
        with mock.patch.object(env, "read_state", read):
            first, second = self.pre("npm install"), self.pre("npm install")
        self.assertEqual(sorted([decision(first), decision(second)]), ["", "deny"])

    def test_no_exception_when_it_cannot_be_used_up(self) -> None:
        self.rules(self.BLOCKING)
        self.start()
        self.nsit("allow", "R-b10c00", session=SESSION)
        with mock.patch.object(env, "update_state", side_effect=env.Unsafe("x", "a symlink")):
            self.assertEqual(decision(self.pre("npm install")), "deny")

    def test_an_exception_is_kept_when_another_rule_pauses_the_call(self) -> None:
        self.rules(self.BLOCKING + "\n" + block("R-de9105", "Deploy through CI", scope="commands `make *`",
                                                 forbid="commands `make deploy`"))
        self.start()
        self.nsit("allow", "R-b10c00", session=SESSION)
        out = self.pre("npm install && make deploy")
        self.assertEqual(decision(out), "deny")
        self.assertIn("Paused", reason(out))
        self.assertFalse((self.mem / "history.md").exists())
        self.assertEqual(decision(self.attempt("npm install && make deploy")), "")
        self.assertIn("Exception for R-b10c00", (self.mem / "history.md").read_text(encoding="utf-8"))
        self.assertEqual(decision(self.pre("npm install")), "deny")

    def written_blocked(self) -> str:
        self.claude_md("- " + NEVER_NPM)
        self.start()
        rid = enforce.derive_written(self.project)[0].id
        self.assertEqual(self.nsit("breach", rid)[0], 0)
        return rid

    def test_flags_survive_a_failed_secret_check_at_rescan(self) -> None:
        self.written_blocked()
        with mock.patch.object(secrets, "check", return_value=secrets.Verdict(secrets.FAILED, ["x"])):
            self.start()
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "deny")

    def test_flags_survive_a_rescan_that_lists_no_files(self) -> None:
        rid = self.written_blocked()
        with mock.patch.object(similar, "instruction_files", return_value=[]):
            self.start()
        self.assertEqual(decision(self.pre("npm install")), "")  # not found: not enforced meanwhile
        state = (self.mem / ".state" / "state.json").read_text(encoding="utf-8")
        self.assertIn("stale", state)
        self.assertNotIn("npm install", state, "a stale record keeps only its flags")
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "deny")
        self.nsit("end", rid, "--reason", "x")
        with mock.patch.object(similar, "instruction_files", return_value=[]):
            self.start()
        self.start()
        self.assertEqual(decision(self.pre("npm install")), "", "ended stays ended")

    def test_numbered_redirects_and_folder_removal_are_denied(self) -> None:
        self.rules(PNPM)
        for command in ("echo x 1> .claude/project-memory/permanent.md",
                        "make 2> .claude/project-memory/permanent.md",
                        "make 2>> .claude/project-memory/history.md",
                        "make >& .claude/project-memory/permanent.md",
                        "rm -rf .claude", "mv .claude /tmp/x", "rm -r .",
                        "ln -sf /tmp/x .claude/project-memory/permanent.md",
                        "perl -pi -e s/a/b/ .claude/project-memory/permanent.md"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.pre(command)), "deny")
        for command in ("timeout 5 rm -rf .claude", "nice -n 5 rm -f .claude/project-memory/permanent.md",
                        "mv .claude/project-memory/permanent.md .", "mv -t /tmp .claude"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.pre(command)), "deny")
        for command in ("make 2>&1", "echo x > out.txt", "rm -rf build", "cp .claude/settings.json /tmp/x",
                        "mv ../notes.txt .", "mv a.txt ./", "mv /tmp/settings.json .claude/",
                        "cp /tmp/x .claude/"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.pre(command)), "")

    def temporary_blocking(self) -> None:
        self.rules(temporary=block("R-b10c00", "Use pnpm, not npm", why="lockfile", scope="commands `npm *`",
                                   forbid="commands `npm install`", enforce="block",
                                   until="merged `feature` -> `main`"))
        self.start()
        from nsit import expiry
        with mock.patch.object(expiry, "evaluate", return_value=expiry.Outcome(expiry.ACTIVE, None)):
            self.assertEqual(decision(self.pre("npm install")), "deny")  # blocked once: shown, so no pause later

    def test_an_unclear_recheck_reminds_instead_of_blocking(self) -> None:
        from nsit import expiry
        self.temporary_blocking()
        with mock.patch.object(expiry, "evaluate", return_value=expiry.Outcome(expiry.UNCLEAR, None)):
            out = self.pre("npm install")
        self.assertEqual(decision(out), "")
        self.assertIn("not blocked", context(out))
        with mock.patch.object(expiry, "evaluate", return_value=expiry.Outcome(expiry.ACTIVE, None)):
            self.assertEqual(decision(self.pre("npm install")), "deny")

    def test_an_expired_rule_that_cannot_be_ended_is_not_blocked(self) -> None:
        from nsit import expiry
        self.temporary_blocking()
        with mock.patch.object(expiry, "evaluate", return_value=expiry.Outcome(expiry.EXPIRED, "merged")), \
                mock.patch.object(expiry, "_end", return_value=False):
            self.assertEqual(decision(self.pre("npm install")), "")

    def test_ask_through_wrappers(self) -> None:
        for command in ("timeout 5 nsit end R-1 --reason y", "nice nsit allow R-1", "nice -n 5 nsit allow R-1",
                        "echo R-1 | xargs nsit allow", "xargs -n 1 nsit allow < ids", "nohup nsit end R-1 --reason y",
                        "env NSIT_X=1 nsit allow R-1", "timeout -s KILL 5 nsit end R-1 --reason y", "stdbuf -oL nsit end R-1 --reason y"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.pre(command)), "ask")
        for command in ("xargs -d x nsit allow < ids", "doas -u root nsit end R-1 --reason y"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.pre(command)), "ask")
        for command in ("timeout 5 python3 build.py end", "nice make replace", "echo nsit end"):
            with self.subTest(command=command):
                self.assertEqual(decision(self.pre(command)), "")

    def test_a_wrapper_does_not_hide_a_forbidden_command(self) -> None:
        self.rules(self.BLOCKING)
        self.start()
        self.assertEqual(decision(self.pre("timeout 60 npm install")), "deny")
        self.assertEqual(decision(self.pre("nice -n 10 npm install")), "deny")

    def test_a_git_failure_does_not_unlink_adopted_rules(self) -> None:
        self.init_repo()
        self.claude_md("# Project", "", AdoptTest.LINE)
        self.assertEqual(self.nsit("adopt", "CLAUDE.md:3", stdin="forbid_command: make deploy\n")[0], 0)
        real = env.run_git

        def failing(root, *args, **kw):
            return None if args[:1] == ("ls-files",) else real(root, *args, **kw)
        with mock.patch.object(env, "run_git", failing):
            out = self.start()
        self.assertNotIn("nsit adopt", out.get("systemMessage", ""))
        self.assertEqual(decision(self.pre("make deploy")), "deny")  # still pauses

    def test_an_adopted_file_that_git_starts_ignoring_unlinks_and_is_not_opened(self) -> None:
        self.init_repo()
        self.claude_md("# Project", "", AdoptTest.LINE)
        self.git("add", "CLAUDE.md")
        self.git("commit", "-qm", "md")
        self.assertEqual(self.nsit("adopt", "CLAUDE.md:3", stdin="forbid_command: make deploy\n")[0], 0)
        rid = next(r.id for r in store.load(self.project).rules if r.title.startswith("Enforces"))
        self.nsit("breach", rid)
        self.start()
        self.assertEqual(decision(self.pre("make deploy")), "deny")
        (self.project / ".gitignore").write_text("CLAUDE.md\n", encoding="utf-8")
        self.git("rm", "-q", "--cached", "CLAUDE.md")
        opened = []
        real = env.read_nofollow

        def spy(path, *a, **kw):
            if str(path).endswith("CLAUDE.md"):
                opened.append(path)
            return real(path, *a, **kw)
        with mock.patch.object(env, "read_nofollow", spy):
            notice = self.start().get("systemMessage", "")
            after = self.pre("make deploy")
        self.assertIn(rid, notice)
        self.assertEqual(decision(after), "")
        self.assertEqual(opened, [], "a git-ignored instruction file is private: never opened")

    def test_a_deleted_only_instruction_file_unlinks_in_a_repo(self) -> None:
        self.init_repo()
        self.claude_md("# Project", "", AdoptTest.LINE)
        self.assertEqual(self.nsit("adopt", "CLAUDE.md:3", stdin="forbid_command: make deploy\n")[0], 0)
        (self.project / "CLAUDE.md").unlink()
        self.assertIn("nsit adopt", self.start().get("systemMessage", ""))
        self.assertEqual(decision(self.pre("make deploy")), "")

    def test_unclear_evidence_keeps_the_rule_blocking(self) -> None:
        from nsit import expiry
        self.init_repo()
        self.temporary_blocking()
        with mock.patch.object(expiry, "evaluate",
                               return_value=expiry.Outcome(expiry.UNCLEAR, "nothing proves the merge")):
            self.assertEqual(decision(self.pre("npm install")), "deny")

    def test_a_git_failure_or_timeout_in_the_recheck_reminds(self) -> None:
        from nsit import expiry
        self.init_repo()
        self.temporary_blocking()
        with mock.patch.object(expiry, "_refs", return_value=None):
            out = self.pre("npm install")
        self.assertEqual(decision(out), "")
        self.assertIn("couldn't be rechecked", context(out))
        with mock.patch.object(expiry._Git, "late", return_value=True):
            self.assertEqual(decision(self.pre("npm install")), "")

    def test_the_recheck_saves_its_observations(self) -> None:
        from nsit import expiry
        self.init_repo()
        self.git("branch", "feature")
        self.temporary_blocking()
        saved = []
        real = expiry._save

        def spy(root, ours, ended=()):
            saved.append((dict(ours), list(ended)))
            return real(root, ours, ended)
        with mock.patch.object(expiry, "_save", spy):
            self.pre("npm install")
        self.assertTrue(saved and "R-b10c00" in saved[-1][0])

    def test_a_kept_exception_still_denies_when_the_pause_is_not_saved(self) -> None:
        from nsit import deliver
        self.rules(self.BLOCKING + "\n" + block("R-de9105", "Deploy through CI", scope="commands `make *`",
                                                 forbid="commands `make deploy`"))
        self.start()
        self.nsit("allow", "R-b10c00", session=SESSION)
        with mock.patch.object(deliver, "_update", return_value=None):
            out = self.pre("npm install && make deploy")
        self.assertEqual(decision(out), "deny")
        self.assertIn("kept for the retry", reason(out))

    def test_a_removed_source_line_unlinks_with_a_notice(self) -> None:
        self.claude_md("# Project", "", AdoptTest.LINE)
        self.assertEqual(self.nsit("adopt", "CLAUDE.md:3", stdin="forbid_command: make deploy\n")[0], 0)
        self.claude_md("# Project")
        self.assertIn("nsit adopt", self.start().get("systemMessage", ""))
        self.assertEqual(decision(self.pre("make deploy")), "")

    def test_git_ignored_instruction_files_are_never_scanned_or_adopted(self) -> None:
        self.init_repo()
        (self.project / ".gitignore").write_text("private/\n", encoding="utf-8")
        self.claude_md("- " + NEVER_NPM, rel="private/CLAUDE.md")
        self.start()
        self.assertEqual(enforce.derive_written(self.project), [])
        code, text = self.nsit("adopt", "private/CLAUDE.md:1", stdin="forbid_command: npm install\n")
        self.assertEqual(code, 1)
        self.assertIn("private", text)

    def test_adopt_saves_forbid_and_requires_in_one_write(self) -> None:
        self.rules(block("R-c0ffee", "Lint before commit", scope="commands `git commit *`"))
        calls = []
        real = store._write

        def count(root, planner):
            calls.append(1)
            return real(root, planner)
        with mock.patch.object(store, "_write", count):
            code, text = self.nsit("adopt", "R-c0ffee", stdin="forbid_command: git commit --no-verify *\n"
                                                              "requires: make lint\n")
        self.assertEqual(code, 0, text)
        self.assertEqual(len(calls), 1)
        rule = self.loaded("R-c0ffee")
        self.assertEqual((rule.forbid.commands, rule.requires), (("git commit --no-verify *",), ("make lint",)))

    def test_secret_gate_fails_closed_when_the_path_check_fails(self) -> None:
        with mock.patch.object(enforce, "_is_instruction_path", side_effect=RuntimeError("boom")):
            self.assertEqual(decision(self.edit("CLAUDE.md", "Use pnpm.")), "deny")


class StateTest(EnforceCase):
    def test_state_holds_no_free_text(self) -> None:
        self.claude_md("- " + NEVER_NPM)
        self.start()
        self.attempt("npm install")
        self.attempt("npm install")
        for path in (self.mem / ".state").glob("*.json"):
            data = path.read_text(encoding="utf-8")
            self.assertNotIn("use", data.replace("used", ""))
            env._check_fields(json.loads(data), "state")


if __name__ == "__main__":
    import unittest
    unittest.main()
