"""T07: delivery at the right moment: global rules at start, rules by keyword, path and
command, pauses for unseen breaking actions, last-edit tracking and the resume queue."""
from __future__ import annotations

import importlib.util
import json
import os

from support import SOLUTION, ProjectCase, fixture, run_hook

from nsit import deliver, env, sweep

SESSION = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
AGENT = "a0000000000000001"


def load_dispatch():
    spec = importlib.util.spec_from_file_location("nsit_dispatch_t07", str(SOLUTION / "hooks" / "dispatch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dispatch = load_dispatch()


def block(rid: str, title: str, why: str = "", scope: str = "", forbid: str = "", requires: str = "",
          source: str = "", enforce: str = "") -> str:
    lines = ["## %s: %s" % (rid, title)]
    for key, value in (("why", why), ("scope", scope), ("forbid", forbid), ("requires", requires),
                       ("enforce", enforce), ("source", source)):
        if value:
            lines.append("- %s: %s" % (key, value))
    return "\n".join(lines) + "\n"


PNPM = block("R-3f2a9c", "Use pnpm, not npm", why="npm writes a second lockfile",
             scope="commands `npm *`", forbid="commands `npm *`")
API = block("R-a91b00", "Keep the API handlers thin", why="business logic lives in services/",
            scope="paths `api/**`")
LINT = block("R-0b1c2d", "Run `make lint` before committing", why="CI rejects unlinted code",
             scope="commands `git commit *`", requires="`make lint`")


class DeliverCase(ProjectCase):
    session = SESSION

    def setUp(self) -> None:
        super().setUp()
        self.mem = self.project / ".claude" / "project-memory"
        self.mem.mkdir(parents=True)

    def rules(self, permanent: str = "", temporary: str = "") -> None:
        if permanent:
            (self.mem / "permanent.md").write_text("# Permanent rules\n\n" + permanent, encoding="utf-8")
        if temporary:
            (self.mem / "temporary.md").write_text("# Temporary rules\n\n" + temporary, encoding="utf-8")
        sweep.on_session_start({}, self.project)  # as SessionStart does before any tool call (T11)

    def raw(self, name: str, fixture_name: str, **changes) -> str:
        data = fixture(fixture_name)
        data["cwd"] = str(self.project)
        data["session_id"] = self.session
        data.update(changes)
        return dispatch.handle(name, json.dumps(data).encode("utf-8"))

    def out(self, name: str, fixture_name: str, **changes) -> dict:
        text = self.raw(name, fixture_name, **changes)
        return json.loads(text) if text else {}

    def context(self, out: dict) -> str:
        return out.get("hookSpecificOutput", {}).get("additionalContext", "")

    def decision(self, out: dict) -> str:
        return out.get("hookSpecificOutput", {}).get("permissionDecision", "")

    def reason(self, out: dict) -> str:
        return out.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")

    # events
    def start(self, source: str = "startup") -> dict:
        name = {"startup": "session_start_startup.json", "resume": "session_start_resume.json",
                "compact": "session_start_compact.json", "clear": "session_start_clear.json"}[source]
        return self.out("SessionStart", name)

    def prompt(self, text: str) -> dict:
        return self.out("UserPromptSubmit", "user_prompt_submit.json", prompt=text)

    def read(self, rel: str, **changes) -> dict:
        return self.out("PreToolUse", "pre_tool_use_read.json",
                        tool_input={"file_path": str(self.project / rel)}, **changes)

    def write(self, rel: str, **changes) -> dict:
        return self.out("PreToolUse", "pre_tool_use_write.json",
                        tool_input={"file_path": str(self.project / rel), "content": "x\n"}, **changes)

    def bash(self, command: str, **changes) -> dict:
        return self.out("PreToolUse", "pre_tool_use_bash.json", tool_input={"command": command}, **changes)

    def ran(self, command: str, **changes) -> dict:
        return self.out("PostToolUse", "post_tool_use_bash.json", tool_input={"command": command}, **changes)

    def failed(self, command: str, **changes) -> dict:
        return self.out("PostToolUseFailure", "post_tool_use_failure_bash.json",
                        tool_input={"command": command}, error="Exit code 1", **changes)

    def edited(self, rel: str = "src/a.ts", **changes) -> dict:
        return self.out("PostToolUse", "post_tool_use_edit.json",
                        tool_input={"file_path": str(self.project / rel), "old_string": "a", "new_string": "b"},
                        **changes)


# ---------------------------------------------------------------- where rules arrive

class WhereRulesArrive(DeliverCase):
    def test_path_rule_arrives_on_read_only_for_its_paths(self) -> None:
        self.rules(API)
        self.assertNotIn("R-a91b00", self.context(self.start()))
        self.assertEqual(self.read("web/y.ts"), {})
        out = self.read("api/x.ts")
        self.assertIn("R-a91b00", self.context(out))
        self.assertIn("Keep the API handlers thin", self.context(out))
        self.assertIn("business logic lives in services/", self.context(out))
        self.assertEqual(self.decision(out), "")
        self.assertEqual(self.read("api/z.ts"), {}, "shown once per session")

    def test_new_file_under_api_gets_the_rule_with_the_result(self) -> None:
        self.rules(API)
        out = self.write("api/new.ts")
        self.assertEqual(self.decision(out), "")
        self.assertIn("R-a91b00", self.context(out))

    def test_keyword_rule_only_on_matching_prompts(self) -> None:
        self.rules(block("R-c0ffee", "Pin dependency versions", why="reproducible builds",
                         scope="keywords dependency, upgrade"))
        self.assertEqual(self.prompt("Please fix the login page"), {})
        self.assertEqual(self.prompt("Pin it in a dependencyfile"), {}, "whole words only")
        out = self.prompt("Can you add a new Dependency for dates?")
        self.assertIn("R-c0ffee", self.context(out))
        self.assertEqual(self.prompt("another dependency please"), {})

    def test_paths_restrict_keyword_and_command_matches(self) -> None:
        self.rules(block("R-a00001", "Validate api input with zod", why="one validator",
                         scope="paths `api/**`; keywords validation; commands `npm *`"))
        (self.project / "web").mkdir()
        (self.project / "api").mkdir()
        self.assertEqual(self.prompt("improve the validation messages"), {})
        self.assertEqual(self.bash("npm install"), {})
        self.assertEqual(self.bash("cd web && npm install"), {})
        self.assertEqual(self.bash("npm install", cwd=str(self.project / "web")), {})
        out = self.bash("cd api && npm install")
        self.assertIn("R-a00001", self.context(out))
        self.assertEqual(self.decision(out), "")

    def test_keyword_with_path_named_in_prompt(self) -> None:
        self.rules(block("R-a00001", "Validate api input with zod", why="one validator",
                         scope="paths `api/**`; keywords validation"))
        self.assertIn("R-a00001", self.context(self.prompt("add validation to `api/users.ts`, please")))

    def test_path_rule_reaches_bash_by_folder_or_argument(self) -> None:
        self.rules(API)
        self.assertEqual(self.bash("ls web"), {})
        self.assertIn("R-a91b00", self.context(self.bash("cat api/x.ts")))

    def test_hook_says_nothing_without_rules(self) -> None:
        self.assertEqual(self.raw("SessionStart", "session_start_startup.json"), "")
        self.assertEqual(self.raw("UserPromptSubmit", "user_prompt_submit.json", prompt="hello"), "")
        self.assertEqual(self.raw("PreToolUse", "pre_tool_use_bash.json", tool_input={"command": "npm i"}), "")

    def test_instruction_records_are_not_injected(self) -> None:
        from nsit import similar
        line = "- Install dependencies with the workspace tool."  # T09: the source line must exist
        (self.project / "CLAUDE.md").write_text("# Rules\n\n%s\n" % line, encoding="utf-8")
        self.rules(block("R-5c0e00", "Enforces CLAUDE.md:3", source="CLAUDE.md:3 #%s" % similar.line_hash(line),
                         scope="commands `npm *`"))
        self.assertNotIn("R-5c0e00", self.context(self.start()))
        self.assertEqual(self.bash("npm test"), {})


# ---------------------------------------------------------------- SessionStart

class SessionStart(DeliverCase):
    def test_global_rules_temporary_first_with_status(self) -> None:
        self.rules(block("R-000001", "Write commit messages in English", why="shared repo"),
                   block("R-000002", "Leave the checkout page alone", why="redesign in flight",
                         scope="global") + "- until: merged `redesign` -> `main`\n")
        ctx = self.context(self.start())
        self.assertIn("2 rules", ctx)
        self.assertIn("nsit list", ctx)
        self.assertLess(ctx.index("R-000002"), ctx.index("R-000001"))
        self.assertIn("redesign in flight", ctx)

    def test_pending_notices_reach_claude_and_user(self) -> None:
        self.rules(PNPM + "<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> other\n")
        out = self.start()
        self.assertIn("conflict markers", out.get("systemMessage", ""))
        self.assertIn("conflict markers", self.context(out))

    def test_fifty_global_rules_fit(self) -> None:
        many = "".join(block("R-%06x" % k, "Global rule number %d with a fairly long title to fill space" % k,
                             why="because reason %d matters for the whole project and is long" % k)
                       for k in range(50))
        self.rules(many)
        out = self.start()
        ctx = self.context(out)
        self.assertLessEqual(len(ctx), 8000)
        self.assertIn("more", ctx)
        self.assertIn("nsit list", ctx)
        resumed = self.start("resume")
        self.assertLessEqual(len(self.context(resumed)), 8000)
        first = self.prompt("hello")
        self.assertLessEqual(len(self.context(first)), 4000)
        self.assertIn("nsit list", self.context(first))

    def test_global_rules_return_after_compact(self) -> None:
        self.rules(block("R-000001", "Write commit messages in English", why="shared repo"))
        self.assertIn("R-000001", self.context(self.start()))
        self.assertIn("R-000001", self.context(self.start("compact")))

    def test_resume_queues_for_the_first_prompt_only(self) -> None:
        self.rules(block("R-000001", "Write commit messages in English", why="shared repo"))
        self.start()
        self.assertIn("R-000001", self.context(self.start("resume")))
        self.assertIn("R-000001", self.context(self.prompt("hello")))
        self.assertNotIn("R-000001", self.context(self.prompt("hello again")))


# ---------------------------------------------------------------- pauses

class Pauses(DeliverCase):
    def test_npm_install_pauses_once(self) -> None:
        self.rules(PNPM)
        out = self.bash("npm install")
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("R-3f2a9c", self.reason(out))
        self.assertIn("Use pnpm, not npm", self.reason(out))
        self.assertIn("npm *", self.reason(out))
        self.assertEqual(self.bash("npm install"), {})

    def test_shown_rule_never_pauses(self) -> None:
        self.rules(block("R-3f2a9c", "Use pnpm, not npm", scope="keywords install", forbid="commands `npm *`"))
        self.assertIn("R-3f2a9c", self.context(self.prompt("install the deps")))
        self.assertEqual(self.decision(self.bash("npm install")), "")

    def test_global_rule_shown_at_start_does_not_pause(self) -> None:
        self.rules(block("R-3f2a9c", "Use pnpm, not npm", forbid="commands `npm *`"))
        self.start()
        self.assertEqual(self.bash("npm install"), {})

    def test_reason_lists_every_rule_and_what_satisfies_it(self) -> None:
        self.rules(PNPM + "\n" + block("R-1d2e3f", "Don't install packages without asking", why="licences",
                                       scope="commands `npm install*`", forbid="commands `npm install*`"))
        reason = self.reason(self.bash("cd web && npm install"))
        self.assertIn("R-3f2a9c", reason)
        self.assertIn("R-1d2e3f", reason)

    def test_no_pause_on_read_scope_only_or_unparsed(self) -> None:
        self.rules(PNPM + "\n" + block("R-b1b1b1", "Never touch generated files", forbid="paths `gen/**`",
                                       scope="paths `gen/**`") + "\n" + API)
        self.assertEqual(self.decision(self.read("gen/x.ts")), "")
        self.assertEqual(self.decision(self.write("api/x.ts")), "")
        self.assertEqual(self.bash("npm install 'oops"), {})

    def test_edit_of_forbidden_path_pauses(self) -> None:
        self.rules(block("R-b1b1b1", "Never touch generated files", why="they are rebuilt",
                         forbid="paths `gen/**`", scope="paths `gen/**`"))
        out = self.write("gen/x.ts")
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("gen/**", self.reason(out))
        self.assertEqual(self.write("gen/x.ts"), {})

    def test_paths_restrict_breaking_actions(self) -> None:
        self.rules(block("R-a00002", "No npm in api", scope="paths `api/**`", forbid="commands `npm *`"))
        (self.project / "api").mkdir()
        self.assertEqual(self.decision(self.bash("npm install")), "")
        self.assertEqual(self.decision(self.bash("cd api && npm install")), "deny")

    def test_written_rules_cited_not_quoted(self) -> None:
        self.rules(block("R-5c0e00", "Enforces CLAUDE.md:3", source="CLAUDE.md:3 #abcdef12",
                         scope="commands `npm *`", forbid="commands `npm install*`"))
        out = self.bash("npm install")
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("CLAUDE.md:3", self.reason(out))
        self.assertNotIn("#abcdef12", self.reason(out))

    def test_lesson_pauses_once_in_the_next_session(self) -> None:
        self.rules(block("R-1e5500", "Run tests with pnpm", why="npm test fails here",
                         scope="commands `npm test*`", forbid="commands `npm test`", enforce="advisory"))
        self.start()
        self.assertEqual(self.decision(self.bash("npm test")), "deny")
        self.assertEqual(self.bash("npm test"), {})
        self.session = OTHER
        self.start()
        self.assertEqual(self.decision(self.bash("npm test")), "deny")
        self.assertEqual(self.bash("npm test"), {})

    def test_subagent_gets_its_own_pause(self) -> None:
        self.rules(PNPM)
        self.assertEqual(self.decision(self.bash("npm install")), "deny")
        self.assertEqual(self.bash("npm install"), {})
        sub = self.bash("npm install", agent_id=AGENT, agent_type="general-purpose")
        self.assertEqual(self.decision(sub), "deny")
        self.assertEqual(self.bash("npm install", agent_id=AGENT, agent_type="general-purpose"), {})

    def test_parallel_sessions_keep_their_own_record(self) -> None:
        self.rules(PNPM + "\n" + LINT)
        self.assertEqual(self.decision(self.bash("npm install")), "deny")
        self.edited()
        self.session = OTHER
        self.assertEqual(self.decision(self.bash("npm install")), "deny")
        self.assertEqual(self.decision(self.bash("git commit -m x")), "", "no edit in this session")
        self.session = SESSION
        self.assertEqual(self.decision(self.bash("git commit -m x")), "deny")

    def test_odd_payloads_do_not_crash(self) -> None:
        self.rules(PNPM + "\n" + API)
        for tool_input in (None, "npm i", {"command": 3}, {"file_path": None}, {"command": "\udcff npm i"}):
            for handler, name in ((deliver.on_pre_tool, "pre_tool_use_bash.json"),
                                  (deliver.on_pre_tool, "pre_tool_use_read.json"),
                                  (deliver.on_post_tool, "post_tool_use_bash.json"),
                                  (deliver.on_failure, "post_tool_use_failure_bash.json")):
                payload = dict(fixture(name), cwd=str(self.project), tool_input=tool_input)
                handler(payload, self.project)  # raises if a handler can't cope
        done = run_hook("PreToolUse", b"\xff\xfe{")
        self.assertEqual((done.returncode, done.stdout), (0, b""))
        self.raw("UserPromptSubmit", "user_prompt_submit.json", prompt=None)
        self.raw("PreToolUse", "pre_tool_use_bash.json", session_id="../../x", tool_input={"command": "npm i"})


# ---------------------------------------------------------------- last edit and required commands

class LintBeforeCommit(DeliverCase):
    def setUp(self) -> None:
        super().setUp()
        self.rules(LINT)

    def paused(self, command: str = "git commit -m x") -> bool:
        return self.decision(self.bash(command)) == "deny"

    def test_no_edit_and_nothing_staged_no_pause(self) -> None:
        self.start()
        self.assertFalse(self.paused())

    def test_lint_after_last_edit_no_pause(self) -> None:
        self.edited()
        self.ran("make lint")
        self.assertFalse(self.paused())

    def test_edit_after_lint_pauses(self) -> None:
        self.ran("make lint")
        self.edited()
        self.assertTrue(self.paused())

    def test_lint_earlier_in_and_chain(self) -> None:
        self.edited()
        self.assertFalse(self.paused("make lint && git commit -m x"))

    def test_lint_in_if_condition(self) -> None:
        self.edited()
        self.assertFalse(self.paused("if make lint; then git commit -m x; fi"))

    def test_lint_in_while_condition(self) -> None:
        self.edited()
        self.assertFalse(self.paused("while make lint; do git commit -m x; break; done"))

    def test_lint_before_semicolon_pauses(self) -> None:
        self.edited()
        self.assertTrue(self.paused("make lint; git commit -m x"))

    def test_lint_and_chain_proves_lint_after_success(self) -> None:
        self.edited()
        self.ran("make lint && echo ok")
        self.assertFalse(self.paused())

    def test_lint_before_semicolon_proves_nothing(self) -> None:
        self.edited()
        self.ran("make lint; echo ok")
        self.assertTrue(self.paused())

    def test_failed_lint_proves_nothing(self) -> None:
        self.edited()
        self.failed("make lint")
        self.assertTrue(self.paused())

    def test_git_add_counts_as_edit(self) -> None:
        self.ran("make lint")
        self.ran("git add src/a.ts")
        self.assertTrue(self.paused())

    def test_git_add_in_the_same_command_after_lint(self) -> None:
        self.assertTrue(self.paused("make lint && git add . && git commit -m x"))

    def test_git_add_in_the_same_command_before_lint(self) -> None:
        self.ran("make lint")
        self.edited()
        self.assertFalse(self.paused("git add . && make lint && git commit -m y"))

    def test_staged_before_session_counts_as_edit(self) -> None:
        self.init_repo()
        (self.project / "b.txt").write_text("b\n", encoding="utf-8")
        self.git("add", "b.txt")
        self.start()
        self.assertTrue(self.paused())

    def test_repo_with_nothing_staged(self) -> None:
        self.init_repo()
        self.start()
        self.assertFalse(self.paused())

    def test_lint_after_staged_changes(self) -> None:
        self.init_repo()
        (self.project / "b.txt").write_text("b\n", encoding="utf-8")
        self.git("add", "b.txt")
        self.start()
        self.ran("make lint")
        self.assertFalse(self.paused())

    def test_pause_says_what_to_run(self) -> None:
        self.edited()
        reason = self.reason(self.bash("git commit -m x"))
        self.assertIn("make lint", reason)
        self.assertIn("R-0b1c2d", reason)

    def test_state_holds_no_text(self) -> None:
        self.edited()
        self.ran("make lint")
        self.bash("git commit -m 'a message nobody should keep'")
        data = (self.mem / ".state" / ("session-%s.json" % SESSION)).read_text(encoding="utf-8")
        self.assertNotIn("message", data)
        self.assertNotIn("CI rejects", data)
        self.assertIsInstance(env.read_state(self.project, SESSION).get("deliver"), dict)


# ---------------------------------------------------------------- review findings

class ReviewFindings(DeliverCase):
    def test_pause_lists_every_rule_it_marks_shown(self) -> None:
        many = "".join(block("R-%06x" % k, "Rule %d about npm with a long title " % k + "x" * 100,
                             why="why %d " % k + "y" * 120, scope="commands `npm *`",
                             forbid="commands `npm *`") + "\n" for k in range(20))
        self.rules(many)
        reason = self.reason(self.bash("npm i"))
        self.assertLessEqual(len(reason), 4000)
        for k in range(20):
            self.assertIn("R-%06x" % k, reason)
        self.assertEqual(self.bash("npm i"), {})

    def test_pause_too_big_marks_only_listed_rules(self) -> None:
        self.rules("".join(block("R-%06x" % k, "Rule %d" % k, forbid="commands `npm *`") + "\n"
                           for k in range(200)))
        seen = set()
        for _ in range(10):
            out = self.bash("npm i")
            if not out:
                break
            reason = self.reason(out)
            self.assertLessEqual(len(reason), 4000)
            self.assertEqual("more rules also apply" in reason, len(seen) + reason.count("\n- R-") < 200)
            listed = {k for k in range(200) if "R-%06x:" % k in reason or "R-%06x " % k in reason}
            self.assertTrue(listed)
            self.assertFalse(listed & seen, "a rule is listed once")
            seen |= listed
        self.assertEqual(seen, set(range(200)))

    def test_stopped_recovery_notice_shown_once(self) -> None:
        self.rules(PNPM)
        env.update_state(self.project, lambda st: st.update({"recovery_stopped_ids": ["R-3f2a9c"]}))
        self.assertIn("interrupted change", self.start().get("systemMessage", ""))
        self.session = OTHER
        self.assertNotIn("interrupted change", self.start().get("systemMessage", ""))

    def test_stopped_recovery_notice_on_resume_reaches_first_prompt(self) -> None:
        self.rules(PNPM)
        self.start()
        env.update_state(self.project, lambda st: st.update({"recovery_stopped_ids": ["R-3f2a9c"]}))
        self.assertIn("interrupted change", self.context(self.start("resume")))
        self.assertIn("interrupted change", self.context(self.prompt("hello")))
        self.assertNotIn("interrupted change", self.context(self.start("compact")))

    def test_required_command_does_not_pause_itself(self) -> None:
        self.rules(block("R-7e5700", "Test before running npm scripts", scope="commands `npm *`",
                         requires="`npm test`"))
        self.edited()
        self.assertEqual(self.decision(self.bash("npm test")), "")
        self.session = OTHER
        self.edited()
        self.assertEqual(self.decision(self.bash("npm run build")), "deny")

    def test_edit_outside_project_is_not_the_last_edit(self) -> None:
        self.rules(LINT)
        self.ran("make lint")
        self.out("PostToolUse", "post_tool_use_edit.json",
                 tool_input={"file_path": str(self.tmp / "elsewhere.txt"), "old_string": "a", "new_string": "b"})
        self.assertEqual(self.decision(self.bash("git commit -m x")), "")

    def test_long_requires_glob_does_not_lose_the_record(self) -> None:
        self.rules(LINT + "\n" + block("R-10b600", "Odd rule", scope="commands `git commit *`",
                                        requires="`make l" + "*" * 1100 + "t`"))
        self.edited()
        self.ran("make lint")
        # state keys are hashes now, so even a glob too long for state counts once it ran
        self.assertEqual(self.decision(self.bash("git commit -m x")), "")

    def test_non_string_agent_id_is_its_own_agent(self) -> None:
        self.rules(PNPM)
        self.assertEqual(self.decision(self.bash("npm i")), "deny")
        self.assertEqual(self.decision(self.bash("npm i", agent_id=123)), "deny")

    def test_staged_outside_the_project_folder_does_not_count(self) -> None:
        repo = self.tmp / "repo"
        self.init_repo(repo)
        app = repo / "app"
        (app / ".claude" / "project-memory").mkdir(parents=True)
        (app / ".claude" / "project-memory" / "permanent.md").write_text("# Permanent rules\n\n" + LINT,
                                                                         encoding="utf-8")
        (repo / "other.txt").write_text("o\n", encoding="utf-8")
        self.git("add", "other.txt", cwd=repo)
        self.project = app
        os.environ["CLAUDE_PROJECT_DIR"] = str(app)
        self.start()
        self.assertEqual(self.decision(self.bash("git commit -m x")), "")

    def test_long_why_is_not_cut(self) -> None:
        why = "because " + "reason " * 60 + "END"
        self.rules(block("R-000001", "Global rule", why=why))
        self.assertIn("END", self.context(self.start()))

    def test_big_command_without_path_rules_is_fast(self) -> None:
        import time
        self.rules(PNPM)
        command = "echo " + " ".join("arg%d/x.ts" % k for k in range(20000))
        began = time.perf_counter()
        self.bash(command)
        self.assertLess(time.perf_counter() - began, 1.0)

    def test_many_notices_stay_within_the_budget(self) -> None:
        dupes = "".join(block("R-%06x" % k, "Dup %d" % k) + "\n" for k in range(1, 80))
        self.rules(block("R-000000", "Global rule kept", why="w") + "\n" + dupes, dupes)
        out = self.start()
        self.assertLessEqual(len(self.context(out)), 6000)
        self.assertLessEqual(len(out.get("systemMessage", "")), 8000)
        self.assertIn("more notice", self.context(out))
        self.assertIn("R-000000", self.context(out))


# ---------------------------------------------------------------- second review

class SecondReview(DeliverCase):
    def test_long_requires_pause_lifts_on_retry(self) -> None:
        reqs = ", ".join("`make t%d %s`" % (k, "x" * 290) for k in range(10))
        self.rules(block("R-aaaaaa", "Check before push", scope="commands `git push *`", requires=reqs))
        self.edited()
        out = self.bash("git push")
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("R-aaaaaa", self.reason(out))
        self.assertLessEqual(len(self.reason(out)), 4000)
        self.assertEqual(self.bash("git push"), {})

    def test_rule_too_long_to_show_whole_is_shown_once(self) -> None:
        self.rules(block("R-dddddd", "T" + "t" * 999, why="w" * 1100, scope="commands `npm *`")
                   + "- until: date 2099-01-01 " + "u" * 1000 + "\n")
        first = self.context(self.bash("npm i"))
        self.assertIn("R-dddddd", first)
        self.assertIn("nsit list", first)
        self.assertLessEqual(len(first), 4000)
        self.assertEqual(self.bash("npm i"), {})

    def test_secret_in_requires_never_reaches_state(self) -> None:
        tok = "ghp_" + "A1b2C3d4" * 5
        self.rules(block("R-bbbbbb", "Check", scope="commands `git commit *`",
                         requires="`curl -H token:%s https://x/check`" % tok))
        self.edited()
        self.ran("curl -H token:%s https://x/check" % tok)
        self.assertEqual(self.decision(self.bash("git commit -m x")), "", "the required command still counts")
        data = (self.mem / ".state" / ("session-%s.json" % SESSION)).read_text(encoding="utf-8")
        self.assertNotIn(tok, data)
        self.assertNotIn("curl", data)

    def test_required_command_that_never_ran_is_not_credited(self) -> None:
        self.rules(LINT)
        self.edited()
        self.ran("[ -f Makefile ] || exit 0; make lint")
        self.assertEqual(self.decision(self.bash("git commit -m x")), "deny")

    def test_background_or_interrupted_run_is_not_credited(self) -> None:
        self.rules(LINT)
        self.edited()
        self.out("PostToolUse", "post_tool_use_bash.json",
                 tool_input={"command": "make lint", "run_in_background": True})
        self.out("PostToolUse", "post_tool_use_bash.json", tool_input={"command": "make lint"},
                 tool_response={"stdout": "", "stderr": "", "interrupted": True, "isImage": False})
        self.out("PostToolUse", "post_tool_use_bash.json", tool_input={"command": "make lint"},
                 tool_response={"backgroundTaskId": "b1"})
        self.assertEqual(self.decision(self.bash("git commit -m x")), "deny")

    def test_background_git_add_still_counts_as_edit(self) -> None:
        self.rules(LINT)
        self.ran("make lint")
        self.out("PostToolUse", "post_tool_use_bash.json",
                 tool_input={"command": "git add a.txt", "run_in_background": True})
        self.assertEqual(self.decision(self.bash("git commit -m x")), "deny")

    def test_required_command_counts_only_in_the_same_folder(self) -> None:
        self.rules(LINT)
        (self.project / "web").mkdir()
        self.edited()
        self.ran("cd web && make lint")
        self.assertEqual(self.decision(self.bash("git commit -m x")), "deny")

    def test_required_command_in_chain_counts_only_in_the_same_folder(self) -> None:
        self.rules(LINT)
        (self.project / "web").mkdir()
        self.edited()
        self.assertEqual(self.decision(self.bash("cd web && make lint && cd .. && git commit -m x")), "deny")

    def test_required_command_in_the_same_subfolder(self) -> None:
        self.rules(LINT)
        (self.project / "web").mkdir()
        self.edited()
        self.ran("cd web && make lint")
        self.assertEqual(self.decision(self.bash("cd web && git commit -m x")), "")

    def prompt_rule(self) -> None:
        self.rules(block("R-cccccc", "Validate", scope="paths `api/**`; keywords validation"))

    def test_prompt_paths_with_at_mention(self) -> None:
        self.prompt_rule()
        self.assertIn("R-cccccc", self.context(self.prompt("fix validation in @api/x.ts")))

    def test_prompt_absolute_path_under_root_with_spaces(self) -> None:
        self.prompt_rule()
        self.assertIn(" ", str(self.project))
        self.assertIn("R-cccccc", self.context(self.prompt("fix validation in %s/api/x.ts" % self.project)))

    def test_prompt_markdown_link(self) -> None:
        self.prompt_rule()
        self.assertIn("R-cccccc", self.context(self.prompt("validation: see [x](api/x.ts)")))

    def spaced_rule(self) -> None:
        self.rules(block("R-ffffff", "Spaced", scope="paths `api/my file.ts`; keywords validation"))

    def test_prompt_quoted_path_with_space(self) -> None:
        self.spaced_rule()
        self.assertIn("R-ffffff", self.context(self.prompt('validation in "api/my file.ts" please')))

    def test_prompt_backticked_path_with_space(self) -> None:
        self.spaced_rule()
        self.assertIn("R-ffffff", self.context(self.prompt("validation in `api/my file.ts` please")))

    def test_prompt_escaped_space(self) -> None:
        self.spaced_rule()
        self.assertIn("R-ffffff", self.context(self.prompt("validation in api/my\\ file.ts please")))

    def test_multi_word_keyword_across_lines(self) -> None:
        self.rules(block("R-eeeeee", "Errors", scope="keywords error handling"))
        self.assertIn("R-eeeeee", self.context(self.prompt("improve error\n  handling")))

    def test_odd_tool_names_fail_quietly(self) -> None:
        from nsit import deliver
        self.rules(LINT + "\n" + API)
        for name in (["Bash"], {"x": 1}, 3, None):
            payload = {"session_id": SESSION, "cwd": str(self.project), "tool_name": name,
                       "tool_input": {"command": "git add x", "file_path": "api/x.ts"}}
            self.assertIsNone(deliver.on_pre_tool(payload, self.project))
            self.assertIsNone(deliver.on_post_tool(payload, self.project))
            self.assertIsNone(deliver.on_failure(payload, self.project))

    def test_count_wording(self) -> None:
        from nsit import deliver
        self.assertIn("1 more rule also applies:", deliver._more_paused(1))
        self.assertIn("2 more rules also apply:", deliver._more_paused(2))


# ---------------------------------------------------------------- scenario questions

class ScenarioRegressions(DeliverCase):
    def test_pnpm_exec_lint_counts(self) -> None:
        self.rules(block("R-0b1c2d", "Lint before commit", scope="commands `git commit *`",
                         requires="`pnpm exec lint`"))
        self.edited()
        self.ran("pnpm exec lint")
        self.assertEqual(self.decision(self.bash("git commit -m x")), "")

    def test_apostrophes_do_not_hide_a_path(self) -> None:
        self.rules(block("R-cccccc", "Validate", scope="paths `api/**`; keywords validation"))
        self.assertIn("R-cccccc", self.context(self.prompt("Can't fix validation in api/x.ts, what's wrong?")))

    def test_apostrophe_and_quoted_path_together(self) -> None:
        self.rules(block("R-ffffff", "Spaced", scope="paths `api/my file.ts`; keywords validation"))
        self.assertIn("R-ffffff", self.context(self.prompt("validation doesn't work in 'api/my file.ts' at all")))

    def test_git_add_that_did_not_run_is_not_an_edit(self) -> None:
        self.rules(LINT)
        self.ran("make lint")
        self.ran("true || git add .")
        self.assertEqual(self.decision(self.bash("git commit -m x")), "")

    def test_background_git_add_after_or_is_an_edit(self) -> None:
        self.rules(LINT)
        self.ran("make lint")
        self.out("PostToolUse", "post_tool_use_bash.json",
                 tool_input={"command": "true || git add .", "run_in_background": True})
        self.assertEqual(self.decision(self.bash("git commit -m x")), "deny")

    def test_git_add_before_or_true_is_an_edit(self) -> None:
        self.rules(LINT)
        self.ran("make lint")
        self.ran("git add . || true")
        self.assertEqual(self.decision(self.bash("git commit -m x")), "deny")


class WhyEndsItsSentence(DeliverCase):
    """T12 end-to-end: "Why: CI rejects lint errors To keep it: ..." ran two sentences together."""

    def test_why_without_full_stop_gets_one(self) -> None:
        self.rules(block("R-aaaaab", "Lint first", why="CI rejects lint errors",
                         scope="keywords lint", forbid="commands `make deploy`"))
        self.assertIn("Why: CI rejects lint errors. To keep it:", self.context(self.prompt("fix lint")))

    def test_why_with_full_stop_keeps_one(self) -> None:
        self.rules(block("R-aaaaac", "Lint first", why="CI rejects lint errors.", scope="keywords lint"))
        text = self.context(self.prompt("fix lint"))
        self.assertIn("Why: CI rejects lint errors.", text)
        self.assertNotIn("errors..", text)


# ---------------------------------------------------------------- T12: staging files Claude edited

class StagingEditedFiles(DeliverCase):
    """T12 end-to-end: edit, lint, `git add FILE && git commit` was blocked forever, because
    every git add counted as an edit. Staging only files Claude edited with its own tools
    adds nothing new; anything else staged still counts (O4)."""

    def setUp(self) -> None:
        super().setUp()
        self.rules(LINT)
        self.edited("src/a.ts")
        self.ran("make lint")

    def paused(self, command: str) -> bool:
        # a fresh agent each time: a pause shows the rule, and a shown rule pauses no more (D3)
        self.agents = getattr(self, "agents", 0) + 1
        return self.decision(self.bash(command, agent_id="a%d" % self.agents)) == "deny"

    def test_separate_git_add_of_edited_file(self) -> None:
        self.ran("git add src/a.ts")
        self.assertFalse(self.paused("git commit -m x"))

    def test_git_add_of_edited_file_in_the_same_chain(self) -> None:
        self.assertFalse(self.paused("git add src/a.ts && git commit -m x"))

    def test_other_spellings_of_the_edited_file(self) -> None:
        self.ran("git add ./src/a.ts")
        self.ran("git add -- '%s'" % (self.project / "src" / "a.ts"))
        self.ran("cd src && git add a.ts")
        self.assertFalse(self.paused("git commit -m x"))

    def test_file_not_edited_by_claude_still_counts(self) -> None:
        self.assertTrue(self.paused("git add src/a.ts src/b.ts && git commit -m x"))
        self.ran("git add src/b.ts")
        self.assertTrue(self.paused("git commit -m x"))

    def test_broad_or_unclear_adds_still_count(self) -> None:
        for add in ("git add .", "git add -A", "git add -u", "git add src", "git add 'src/*.ts'",
                    "git add -p src/a.ts", "git add $F", "git add"):
            self.assertTrue(self.paused(add + " && git commit -m x"), add)

    def test_edit_after_lint_still_pauses(self) -> None:
        self.edited("src/a.ts")
        self.assertTrue(self.paused("git add src/a.ts && git commit -m x"))

    def test_failed_add_of_edited_file_is_not_an_edit(self) -> None:
        self.failed("git add src/a.ts && git commit -m x")
        self.assertFalse(self.paused("git commit -m x"))

    def test_failed_broad_add_still_counts(self) -> None:
        self.failed("git add . && git commit -m x")
        self.assertTrue(self.paused("git commit -m x"))

    def test_piped_lint_is_not_credited_and_the_reason_says_so(self) -> None:
        self.edited("src/a.ts")
        self.ran("make lint 2>&1 | tail -20")
        reason = self.reason(self.bash("git commit -m x", agent_id="a-pipe"))
        self.assertIn("not piped", reason)

    def test_state_keeps_no_path(self) -> None:
        state = (self.project / ".claude" / "project-memory" / ".state")
        text = "".join(p.read_text(encoding="utf-8") for p in state.glob("*.json"))
        self.assertNotIn("a.ts", text)


if __name__ == "__main__":
    import unittest
    unittest.main()
