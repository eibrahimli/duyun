"""T08: temporary rules and expiry: merged, exists, missing, date, session and manual,
observations, partial-evidence notices with `nsit keep`, and session file cleanup."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import time
from pathlib import Path
from unittest import mock

from support import SOLUTION, ProjectCase, fixture

from nsit import cli, env, expiry, secrets, store

SESSION = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"
DAY = 86400.0


def load_dispatch():
    spec = importlib.util.spec_from_file_location("nsit_dispatch_t08", str(SOLUTION / "hooks" / "dispatch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dispatch = load_dispatch()


def day(text: str) -> float:
    """Noon, local time, on the given YYYY-MM-DD."""
    return time.mktime(time.strptime(text + " 12:00", "%Y-%m-%d %H:%M"))


class ExpiryCase(ProjectCase):
    def setUp(self) -> None:
        super().setUp()
        self._session_saved = os.environ.get(expiry.SESSION_VAR)
        os.environ.pop(expiry.SESSION_VAR, None)
        self.mem = self.project / ".claude" / "project-memory"

    def tearDown(self) -> None:
        if self._session_saved is None:
            os.environ.pop(expiry.SESSION_VAR, None)
        else:
            os.environ[expiry.SESSION_VAR] = self._session_saved
        super().tearDown()

    # git helpers

    def commit(self, name: str, text: str = "x\n", **dates: str) -> str:
        path = self.project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.git("add", name)
        with mock.patch.dict(os.environ, dates):
            self.git("commit", "-q", "-m", "change " + name)
        return self.head()

    def head(self, ref: str = "HEAD") -> str:
        return self.git("rev-parse", ref).strip()

    def branch_with_work(self, name: str = "redesign", files: int = 1) -> str:
        """A branch off main with commits of its own; back on main afterwards."""
        self.git("switch", "-q", "-c", name)
        for i in range(files):
            self.commit("%s-%d.txt" % (name, i))
        tip = self.head()
        self.git("switch", "-q", "main")
        return tip

    # rules

    def run_cli(self, *args: str, stdin: str = ""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args), stdin=io.BytesIO(stdin.encode("utf-8")))
        return code, out.getvalue() + err.getvalue()

    def add(self, until: str, title: str = "Leave the checkout page alone") -> str:
        code, out = self.run_cli("add", stdin="title: %s\nwhy: the redesign rewrites it\npath: web/checkout/**\n"
                                              "until: %s\n" % (title, until))
        self.assertEqual(code, 0, out)
        return out.split("saved ")[1].split(" ")[0]

    def hand_rule(self, rid: str, until: str, title: str = "Leave the checkout page alone",
                  scope: str = "paths `web/checkout/**`") -> None:
        self.mem.mkdir(parents=True, exist_ok=True)
        (self.mem / "temporary.md").write_text(
            "# Temporary rules\n\n## %s: %s\n- scope: %s\n- until: %s\n" % (rid, title, scope, until),
            encoding="utf-8")

    def rule(self, rid: str):
        return next((r for r in store.load(self.project).rules if r.id == rid), None)

    def history(self) -> str:
        path = self.mem / "history.md"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def evaluate(self, rid: str, **kw):
        return expiry.evaluate(self.project, self.rule(rid), env.read_state(self.project), **kw)

    def use_project(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        self.project = path
        self.mem = path / ".claude" / "project-memory"
        os.environ["CLAUDE_PROJECT_DIR"] = str(path)

    def forget_state(self) -> None:
        (self.mem / ".state" / "state.json").unlink()

    # hooks

    def hook(self, event: str, fixture_name: str, session: str = SESSION, **changes) -> dict:
        data = fixture(fixture_name)
        data["cwd"] = str(self.project)
        data["session_id"] = session
        data.update(changes)
        text = dispatch.handle(event, json.dumps(data).encode("utf-8"))
        return json.loads(text) if text else {}

    def start(self, session: str = SESSION, source: str = "startup") -> str:
        out = self.hook("SessionStart", "session_start_startup.json", session=session, source=source)
        return out.get("hookSpecificOutput", {}).get("additionalContext", "")

    def end_session(self, session: str = SESSION, reason: str = "prompt_input_exit") -> dict:
        return self.hook("SessionEnd", "session_end.json", session=session, reason=reason)

    def bash(self, command: str, session: str = SESSION) -> str:
        out = self.hook("PostToolUse", "post_tool_use_bash.json", session=session,
                        tool_input={"command": command, "description": "git"})
        return out.get("hookSpecificOutput", {}).get("additionalContext", "")


class MergedTest(ExpiryCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_repo()

    def test_add_records_the_target_commit_and_observes_the_branch(self):
        tip = self.branch_with_work()
        main = self.head("main")
        rid = self.add("merged redesign")
        self.assertEqual(self.rule(rid).until, "merged redesign -> main (main at %s)" % main[:12])
        obs = env.read_state(self.project)["expiry"]["obs_by_rule"][rid]
        self.assertEqual(obs["tip_commit_by_branch"], {"redesign": tip})
        self.assertEqual(obs["outside_commit_by_branch"], {"redesign": tip})
        self.assertEqual(obs["target_commits"], [main])

    def test_until_input_with_a_recorded_commit_is_refused(self):
        code, out = self.run_cli("add", stdin="title: Leave it\npath: web/**\nuntil: merged a -> main (main at abcd)\n")
        self.assertEqual(code, 1, out)

    def test_a_merge_commit_after_the_rule_expires_it_citing_the_merge(self):
        self.branch_with_work()
        rid = self.add("merged redesign -> main")
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        merge = self.head()
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.EXPIRED)
        self.assertIn(merge[:12], outcome.evidence)

    def test_the_merge_is_proven_from_the_rule_line_alone(self):
        """State is per machine and git-ignored: the until line's commit is enough."""
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.forget_state()
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        self.assertEqual(self.evaluate(rid).status, expiry.EXPIRED)

    def test_a_merge_between_sessions_is_found_at_session_start(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        merge = self.head()
        context = self.start()
        self.assertIn(rid, context)
        self.assertIn(merge[:12], context)
        self.assertIsNone(self.rule(rid))
        self.assertIn("## %s: Leave the checkout page alone" % rid, self.history())
        self.assertIn(merge[:12], self.history())
        self.assertNotIn(rid, env.read_state(self.project).get("expiry", {}).get("obs_by_rule", {}))

    def test_a_merge_after_a_git_command_ends_the_rule_in_the_session(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.start()
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        self.assertEqual(self.bash("ls -la"), "")
        self.assertIsNotNone(self.rule(rid))
        context = self.bash("git merge --no-ff redesign")
        self.assertIn(rid, context)
        self.assertIsNone(self.rule(rid))

    def test_sha256_repository(self):
        self.use_project(self.tmp / "sha256")
        self.init_repo(sha256=True)
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.assertRegex(self.rule(rid).until, r"main at [0-9a-f]{12}\)\Z")
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        merge = self.head()
        self.assertEqual(len(merge), 64)
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.EXPIRED)
        self.assertIn(merge[:12], outcome.evidence)

    def test_an_observed_branch_later_fast_forwarded_expires_it(self):
        self.branch_with_work()
        rid = self.add("merged redesign")  # observes redesign outside main
        self.git("switch", "-q", "redesign")
        self.commit("more.txt")  # more commits after the observation
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--ff-only", "redesign")
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.EXPIRED, outcome)

    def test_a_merge_on_the_remote_counts_once_fetched(self):
        upstream = self.project
        clone = self.tmp / "clone"
        self.branch_with_work()
        self.git("clone", "-q", str(upstream), str(clone), cwd=self.tmp)
        self.use_project(clone)
        rid = self.add("merged redesign")
        self.assertIn("-> main (main at", self.rule(rid).until)
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign", cwd=upstream)
        self.assertNotEqual(self.evaluate(rid).status, expiry.EXPIRED)
        self.git("fetch", "-q", "origin")
        self.assertEqual(self.evaluate(rid).status, expiry.EXPIRED)

    def test_the_target_defaults_to_origin_head(self):
        self.git("branch", "-m", "main", "trunk")
        clone = self.tmp / "clone"
        self.git("clone", "-q", str(self.project), str(clone), cwd=self.tmp)
        self.use_project(clone)
        rid = self.add("merged redesign")
        self.assertIn("-> trunk (trunk at", self.rule(rid).until)

    # stays active

    def test_a_branch_with_commits_after_its_merge_stays(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        self.git("switch", "-q", "redesign")
        self.commit("later.txt")
        self.git("switch", "-q", "main")
        self.assertEqual(self.evaluate(rid).status, expiry.ACTIVE)
        self.assertNotIn(rid, self.start())
        self.assertIsNotNone(self.rule(rid))

    def test_a_new_empty_branch_stays(self):
        rid = self.add("merged redesign")
        self.git("branch", "redesign")
        self.commit("main-moves.txt")
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.UNCLEAR)
        self.assertIsNotNone(self.rule(rid))

    def test_a_squash_merge_stays(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.git("merge", "-q", "--squash", "redesign")
        self.git("commit", "-q", "-m", "squashed")
        self.assertEqual(self.evaluate(rid).status, expiry.ACTIVE)

    def test_an_uncommitted_merge_stays(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.git("merge", "-q", "--no-ff", "--no-commit", "redesign")
        self.assertEqual(self.evaluate(rid).status, expiry.UNCLEAR)
        self.start()
        self.assertIsNotNone(self.rule(rid))

    def test_a_fast_forward_never_observed_stays(self):
        rid = self.add("merged redesign")  # no redesign branch yet
        self.branch_with_work()
        self.git("merge", "-q", "--ff-only", "redesign")
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.UNCLEAR)
        self.assertIn("redesign", outcome.evidence)

    def test_a_merge_made_before_the_rule_does_not_count(self):
        self.branch_with_work()
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        rid = self.add("merged redesign")
        self.assertEqual(self.evaluate(rid).status, expiry.UNCLEAR)

    def test_commit_dates_change_nothing(self):
        old = {"GIT_AUTHOR_DATE": "2001-01-01T00:00:00", "GIT_COMMITTER_DATE": "2001-01-01T00:00:00"}
        future = {"GIT_AUTHOR_DATE": "2099-01-01T00:00:00", "GIT_COMMITTER_DATE": "2099-01-01T00:00:00"}
        self.git("switch", "-q", "-c", "redesign")
        self.commit("r.txt", **future)
        self.git("switch", "-q", "main")
        rid = self.add("merged redesign")
        with mock.patch.dict(os.environ, old):
            self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        self.assertEqual(self.evaluate(rid).status, expiry.EXPIRED)
        self.git("switch", "-q", "redesign")
        self.commit("r2.txt", **old)
        self.git("switch", "-q", "main")
        self.assertEqual(self.evaluate(rid).status, expiry.ACTIVE)

    def test_every_matching_branch_must_be_merged(self):
        self.branch_with_work("feature/a")
        self.branch_with_work("feature/b")
        rid = self.add("merged feature/* -> main")
        self.git("merge", "-q", "--no-ff", "-m", "merge a", "feature/a")
        self.assertEqual(self.evaluate(rid).status, expiry.ACTIVE)
        self.git("merge", "-q", "--no-ff", "-m", "merge b", "feature/b")
        self.assertEqual(self.evaluate(rid).status, expiry.EXPIRED)

    def test_a_deleted_branch_counts_by_its_last_tip(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        self.git("branch", "-q", "-d", "redesign")
        self.assertEqual(self.evaluate(rid).status, expiry.EXPIRED)

    def test_no_repo_is_unclear(self):
        self.use_project(self.tmp / "plain")
        self.hand_rule("R-aaaaaa", "merged redesign -> main")
        self.assertEqual(self.evaluate("R-aaaaaa").status, expiry.UNCLEAR)
        self.assertIsNone(self.evaluate("R-aaaaaa").evidence)

    def test_a_hand_written_rule_is_observed_from_its_first_check(self):
        self.branch_with_work()
        self.hand_rule("R-aaaaaa", "merged redesign -> main")
        expiry.check(self.project)
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        self.assertEqual(self.evaluate("R-aaaaaa").status, expiry.EXPIRED)


class NoticeTest(ExpiryCase):
    """Partial evidence: one notice per session, silenced by `nsit keep` until it changes."""

    def setUp(self) -> None:
        super().setUp()
        self.init_repo()

    def test_a_tip_in_the_target_without_proof_notices_once_per_session(self):
        rid = self.add("merged redesign")
        self.branch_with_work()
        self.git("merge", "-q", "--ff-only", "redesign")
        first = self.start()
        self.assertIn(rid, first)
        self.assertIn("nsit keep %s" % rid, first)
        self.assertIn("nsit end %s" % rid, first)
        self.assertNotIn(rid, self.start(source="compact"))
        self.assertIn(rid, self.start(OTHER))
        self.assertIsNotNone(self.rule(rid))

    def test_a_deleted_unmerged_branch_notices(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.git("merge", "-q", "--squash", "redesign")
        self.git("commit", "-q", "-m", "squashed")
        self.assertNotIn(rid, self.start())
        self.git("branch", "-q", "-D", "redesign")
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.UNCLEAR)
        self.assertIn("deleted", outcome.evidence)
        self.assertIn(rid, self.start(OTHER))

    def test_keep_silences_the_notice_until_the_evidence_changes(self):
        rid = self.add("merged redesign")
        self.git("branch", "redesign")
        self.assertIn(rid, self.start())
        code, out = self.run_cli("keep", rid)
        self.assertEqual(code, 0, out)
        self.assertNotIn(rid, self.start(OTHER))
        self.git("branch", "-q", "-D", "redesign")  # the evidence changes
        self.assertIn(rid, self.start("00000000-0000-4000-8000-000000000003"))

    def test_keep_without_a_notice_is_refused(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        code, out = self.run_cli("keep", rid)
        self.assertEqual(code, 1, out)
        code, out = self.run_cli("keep", "R-ffffff")
        self.assertEqual(code, 1, out)
        code, out = self.run_cli("keep")
        self.assertEqual(code, 2, out)


class PathTest(ExpiryCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_repo()

    def test_exists_follows_the_index(self):
        rid = self.add("exists docs/new.md")
        self.assertEqual(self.evaluate(rid).status, expiry.ACTIVE)
        (self.project / "docs").mkdir()
        (self.project / "docs" / "new.md").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.evaluate(rid).status, expiry.UNCLEAR)  # untracked
        self.git("add", "docs/new.md")
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.EXPIRED)
        self.assertIn("docs/new.md", outcome.evidence)

    def test_missing_follows_the_index(self):
        self.commit("old.txt")
        rid = self.add("missing old.txt")
        self.assertEqual(self.evaluate(rid).status, expiry.ACTIVE)
        (self.project / "old.txt").unlink()
        self.assertEqual(self.evaluate(rid).status, expiry.UNCLEAR)  # unstaged deletion
        self.git("rm", "-q", "--cached", "old.txt")
        self.assertEqual(self.evaluate(rid).status, expiry.EXPIRED)

    def test_without_git_the_disk_decides(self):
        self.use_project(self.tmp / "plain")
        self.hand_rule("R-aaaaaa", "exists `build/out.txt`")
        self.assertEqual(self.evaluate("R-aaaaaa").status, expiry.ACTIVE)
        (self.project / "build").mkdir()
        (self.project / "build" / "out.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self.evaluate("R-aaaaaa").status, expiry.EXPIRED)

    def test_a_path_outside_the_project_is_unclear(self):
        self.hand_rule("R-aaaaaa", "exists ../outside.txt")
        (self.tmp / "outside.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self.evaluate("R-aaaaaa").status, expiry.UNCLEAR)


class DateAndManualTest(ExpiryCase):
    def test_a_past_date_expires_the_rule(self):
        self.hand_rule("R-aaaaaa", "date 2026-03-01")
        self.assertEqual(self.evaluate("R-aaaaaa", now=day("2026-03-01")).status, expiry.ACTIVE)
        outcome = self.evaluate("R-aaaaaa", now=day("2026-03-02"))
        self.assertEqual(outcome.status, expiry.EXPIRED)
        self.assertIn("2026-03-01", outcome.evidence)
        ended, partial = expiry.check(self.project, now=day("2026-03-02"))
        self.assertEqual([r.id for r, _ in ended], ["R-aaaaaa"])
        self.assertIsNone(self.rule("R-aaaaaa"))
        self.assertIn("R-aaaaaa", self.history())

    def test_manual_and_unknown_conditions_never_expire(self):
        self.hand_rule("R-aaaaaa", "manual")
        self.assertEqual(self.evaluate("R-aaaaaa", now=day("2099-01-01")).status, expiry.ACTIVE)
        self.hand_rule("R-aaaaaa", "the redesign lands")
        self.assertEqual(self.evaluate("R-aaaaaa").status, expiry.UNCLEAR)

    def test_a_secret_in_an_expired_rule_leaves_only_its_id(self):
        secret = "sk-ant-" + "x" * 24
        self.hand_rule("R-aaaaaa", "date 2026-03-01", title="Deploy with key %s" % secret)
        expiry.check(self.project, now=day("2026-03-02"))
        self.assertIsNone(self.rule("R-aaaaaa"))
        self.assertIn("R-aaaaaa", self.history())
        self.assertNotIn(secret, self.history())

    def test_a_failed_secret_check_keeps_the_rule_for_the_next_check(self):
        self.hand_rule("R-aaaaaa", "date 2026-03-01")
        failed = secrets.Verdict(secrets.FAILED, ())
        with mock.patch.object(secrets, "check", return_value=failed):
            ended, _ = expiry.check(self.project, now=day("2026-03-02"))
        self.assertEqual(ended, [])
        self.assertIsNotNone(self.rule("R-aaaaaa"))
        ended, _ = expiry.check(self.project, now=day("2026-03-02"))
        self.assertEqual([r.id for r, _ in ended], ["R-aaaaaa"])


class SessionRuleTest(ExpiryCase):
    def global_session_rule(self, session: str = SESSION) -> str:
        os.environ[expiry.SESSION_VAR] = session
        code, out = self.run_cli("add", stdin="title: Skip the slow tests today\nglobal: yes\nuntil: session\n")
        self.assertEqual(code, 0, out)
        return out.split("saved ")[1].split(" ")[0]

    def test_add_carries_the_session_id(self):
        rid = self.global_session_rule()
        self.assertEqual(self.rule(rid).until, "session " + SESSION)

    def test_add_outside_a_session_is_refused(self):
        code, out = self.run_cli("add", stdin="title: Skip the slow tests\nglobal: yes\nuntil: session\n")
        self.assertEqual(code, 1, out)
        os.environ[expiry.SESSION_VAR] = SESSION
        code, out = self.run_cli("add", stdin="title: Skip the slow tests\nglobal: yes\nuntil: session %s\n" % OTHER)
        self.assertEqual(code, 1, out)

    def test_session_start_exports_the_session_id(self):
        env_file = self.tmp / "env file.sh"
        os.environ["CLAUDE_ENV_FILE"] = str(env_file)
        self.start()
        self.assertIn("export %s=%s\n" % (expiry.SESSION_VAR, SESSION), env_file.read_text(encoding="utf-8"))

    def test_a_session_rule_shows_only_in_its_session(self):
        self.start(SESSION)
        rid = self.global_session_rule()
        self.assertIn(rid, self.start(SESSION, source="compact"))
        self.assertNotIn(rid, self.start(OTHER))
        self.assertIsNotNone(self.rule(rid))  # its session is still running

    def test_session_end_ends_the_rule_and_deletes_only_that_session_file(self):
        self.start(SESSION)
        self.start(OTHER)
        rid = self.global_session_rule()
        sd = self.mem / ".state"
        self.assertTrue((sd / ("session-%s.json" % SESSION)).exists())
        self.assertEqual(self.end_session(SESSION), {})
        self.assertIsNone(self.rule(rid))
        self.assertIn(rid, self.history())
        self.assertFalse((sd / ("session-%s.json" % SESSION)).exists())
        self.assertTrue((sd / ("session-%s.json" % OTHER)).exists())

    def test_clear_ends_the_rule(self):
        self.start(SESSION)
        rid = self.global_session_rule()
        self.end_session(SESSION, reason="clear")
        self.assertIsNone(self.rule(rid))
        self.assertNotIn(rid, self.start(OTHER, source="clear"))

    def test_a_rule_whose_session_file_was_purged_expires(self):
        self.start(SESSION)
        rid = self.global_session_rule()
        path = self.mem / ".state" / ("session-%s.json" % SESSION)
        old = time.time() - 8 * DAY
        os.utime(str(path), (old, old))
        self.start(OTHER)  # the purge removes the file, then expiry ends the rule
        self.assertIsNone(self.rule(rid))

    def test_a_resume_without_a_session_end_keeps_its_rule(self):
        self.start(SESSION)
        rid = self.global_session_rule()
        self.assertIn(rid, self.start(SESSION, source="resume"))
        self.assertIsNotNone(self.rule(rid))

    def test_session_end_removes_a_symlinked_session_file_as_a_link(self):
        self.start(OTHER)
        victim = self.tmp / "victim.json"
        victim.write_text("{}", encoding="utf-8")
        link = self.mem / ".state" / ("session-%s.json" % SESSION)
        link.symlink_to(victim)
        self.end_session(SESSION)
        self.assertFalse(os.path.lexists(str(link)))
        self.assertEqual(victim.read_text(encoding="utf-8"), "{}")

    def test_session_end_without_state_does_nothing(self):
        self.assertEqual(self.end_session(SESSION), {})
        self.assertFalse(self.mem.exists())


class PostToolTest(ExpiryCase):
    def test_git_commands_that_move_refs(self):
        for command, moves in (("git merge x", True), ("cd web && git -C . pull --rebase", True),
                               ("git status", False), ("git log --oneline", False), ("echo git merge", False),
                               ("git commit -m 'x'", True), ("git switch main", True), ("ls", False)):
            self.assertEqual(expiry.moves_refs(command, str(self.project)), moves, command)


class ReviewFindingsTest(ExpiryCase):
    """Regressions for the T08 review."""

    def setUp(self) -> None:
        super().setUp()
        self.init_repo()

    def test_a_merge_only_in_a_newer_remote_target_before_the_rule_does_not_count(self):
        upstream = self.project
        self.branch_with_work("feature")
        clone = self.tmp / "clone"
        self.git("clone", "-q", str(upstream), str(clone), cwd=self.tmp)
        self.git("merge", "-q", "--no-ff", "-m", "merge feature", "feature", cwd=upstream)
        self.use_project(clone)
        self.git("fetch", "-q", "origin")  # origin/main has the merge; local main is behind
        rid = self.add("merged feature")
        self.forget_state()  # a teammate's clone: only the until line
        self.assertNotEqual(self.evaluate(rid).status, expiry.EXPIRED)

    def test_a_session_rule_keeps_its_session_file(self):
        os.environ[expiry.SESSION_VAR] = SESSION
        code, out = self.run_cli("add", stdin="title: Skip slow tests\nglobal: yes\nuntil: session\n")
        self.assertEqual(code, 0, out)
        rid = out.split("saved ")[1].split(" ")[0]
        self.assertTrue((self.mem / ".state" / ("session-%s.json" % SESSION)).exists())
        self.assertNotEqual(self.evaluate(rid, session=OTHER).status, expiry.EXPIRED)

    def test_a_git_failure_is_not_a_missing_repo(self):
        rid = self.add("exists new.txt")
        (self.project / "new.txt").write_text("x", encoding="utf-8")
        real = env.run_git
        with mock.patch.object(env, "run_git", lambda root, *a, **k: None if a[:1] == ("rev-parse",)
                               else real(root, *a, **k)):
            self.assertEqual(self.evaluate(rid).status, expiry.UNCLEAR)

    def test_another_branch_seen_outside_proves_nothing(self):
        self.branch_with_work("feature/a")
        rid = self.add("merged feature/* -> main")  # sees feature/a outside main
        self.git("merge", "-q", "--ff-only", "feature/a")
        self.git("branch", "-q", "-d", "feature/a")
        self.git("branch", "feature/b")  # new and empty, never seen outside
        self.assertNotEqual(self.evaluate(rid).status, expiry.EXPIRED)

    def test_damaged_expiry_state_does_not_crash(self):
        rid = self.add("merged redesign")
        for bad in ({"expiry": [1]}, {"expiry": {"obs_by_rule": {rid: 5}}}):
            env.update_state(self.project, lambda s, bad=bad: bad)
            expiry.check(self.project)
            self.assertIsNotNone(self.rule(rid))
            self.assertEqual(self.evaluate(rid).status, expiry.UNCLEAR)

    def test_a_session_rule_of_another_session_is_no_duplicate(self):
        self.start(SESSION)
        self.start(OTHER)
        for sid in (SESSION, OTHER):
            os.environ[expiry.SESSION_VAR] = sid
            code, out = self.run_cli("add", stdin="title: Skip slow tests\nglobal: yes\nuntil: session\n")
            self.assertEqual(code, 0, out)

    def test_list_and_similar_hide_another_sessions_rules(self):
        # T12: delivery hid them, but `nsit list` and `nsit similar` showed them
        self.start(SESSION)
        self.start(OTHER)
        os.environ[expiry.SESSION_VAR] = SESSION
        code, out = self.run_cli("add", stdin="title: Use port 4000 for the dev server\nkeyword: port\nuntil: session\n")
        self.assertEqual(code, 0, out)
        rid = out.split()[2]
        self.assertIn(rid, self.run_cli("list")[1])
        self.assertIn(rid, self.run_cli("similar", "use port 4000 for the dev server")[1])
        os.environ[expiry.SESSION_VAR] = OTHER
        self.assertNotIn(rid, self.run_cli("list")[1])
        self.assertNotIn(rid, self.run_cli("similar", "use port 4000 for the dev server")[1])
        os.environ.pop(expiry.SESSION_VAR)  # the user's own terminal sees every rule
        self.assertIn(rid, self.run_cli("list")[1])

    def test_an_invalid_date_is_unclear(self):
        self.hand_rule("R-aaaaaa", "date 2026-13-45")
        self.assertEqual(self.evaluate("R-aaaaaa", now=day("2027-01-01")).status, expiry.UNCLEAR)

    def test_a_pruned_deleted_branch_gives_a_notice(self):
        self.branch_with_work()
        rid = self.add("merged redesign")
        self.git("branch", "-q", "-D", "redesign")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("gc", "-q", "--prune=now")
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.UNCLEAR)
        self.assertIn("deleted", outcome.evidence or "")

    def test_a_recorded_commit_of_another_target_is_ignored(self):
        self.git("branch", "release")
        self.branch_with_work()
        self.git("switch", "-q", "release")
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        self.git("switch", "-q", "main")
        main = self.head("main")
        self.hand_rule("R-aaaaaa", "merged redesign -> release (main at %s)" % main[:12])
        self.assertNotEqual(self.evaluate("R-aaaaaa").status, expiry.EXPIRED)

    def test_a_path_keeps_its_spaces(self):
        (self.project / "a  b.txt").write_text("x", encoding="utf-8")
        self.git("add", "a  b.txt")
        self.git("commit", "-q", "-m", "spaces")
        self.hand_rule("R-aaaaaa", "missing `a  b.txt`")
        self.assertEqual(self.evaluate("R-aaaaaa").status, expiry.ACTIVE)

    def test_a_branch_name_with_invalid_utf8_stays_out_of_the_text(self):
        self.git("switch", "-q", "-c", "redesign-x")
        tip = self.commit("r.txt")
        self.git("switch", "-q", "main")
        packed = self.project / ".git" / "packed-refs"
        with open(str(packed), "ab") as f:  # APFS refuses such file names, packed-refs doesn't
            if f.tell() == 0:
                f.write(b"# pack-refs with: peeled fully-peeled sorted \n")
            f.write(self.head("main").encode() + b" refs/heads/redesign-\xff\n")  # empty: unproven
        rid = self.add("merged redesign-*")
        self.git("merge", "-q", "--ff-only", "redesign-x")
        self.git("branch", "-q", "-D", "redesign-x")
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.UNCLEAR)
        outcome.evidence.encode("utf-8")  # no lone surrogates
        context = self.start()
        context.encode("utf-8")
        self.assertIn(rid, context)


class SecondReviewTest(ExpiryCase):
    """Regressions for the second T08 review."""

    def setUp(self) -> None:
        super().setUp()
        self.init_repo()

    def test_a_git_failure_on_a_deleted_tip_never_counts_as_seen_outside(self):
        self.branch_with_work()
        self.git("merge", "-q", "--ff-only", "redesign")
        rid = self.add("merged redesign")  # in main already: unclear for good
        self.git("branch", "-q", "-D", "redesign")
        real = env.run_git
        with mock.patch.object(env, "run_git", lambda root, *a, **k: None if a[:1] in (("rev-list",), ("cat-file",))
                               else real(root, *a, **k)):
            expiry.check(self.project)
        self.assertNotEqual(self.evaluate(rid).status, expiry.EXPIRED)
        expiry.check(self.project)
        self.assertIsNotNone(self.rule(rid))

    def test_add_refuses_a_path_it_would_change(self):
        for until in ("missing a  b.txt", "exists a\tb.txt"):
            code, out = self.run_cli("add", stdin="title: Leave it\npath: web/**\nuntil: %s\n" % until)
            self.assertEqual(code, 1, out)
        self.assertFalse(self.mem.exists())

    def test_a_refused_session_rule_changes_no_state(self):
        os.environ[expiry.SESSION_VAR] = SESSION
        with mock.patch.object(store, "add", side_effect=store.Refused("nsit: refused")):
            code, out = self.run_cli("add", stdin="title: Skip slow tests\nglobal: yes\nuntil: session\n")
        self.assertEqual(code, 1, out)
        self.assertFalse(self.mem.exists())

    def test_past_the_budget_nothing_ends_and_nothing_is_noticed(self):
        self.branch_with_work()
        merged = self.add("merged redesign")
        self.git("merge", "-q", "--no-ff", "-m", "merge redesign", "redesign")
        self.git("branch", "empty")
        unproven = self.add("merged empty", title="Pin the payment SDK version")
        path = self.add("missing README.txt", title="Translate release notes into Azerbaijani")
        (self.project / "README.txt").unlink()
        self.git("rm", "-q", "--cached", "README.txt")
        ended, partial = expiry.check(self.project, budget=0.0)
        self.assertEqual((ended, partial), ([], []))
        for rid in (merged, unproven, path):
            self.assertIsNotNone(self.rule(rid))
        ended, partial = expiry.check(self.project)
        self.assertEqual(sorted(r.id for r, _ in ended), sorted([merged, path]))
        self.assertEqual([r.id for r, _ in partial], [unproven])

    def test_a_branch_with_commits_never_seen_outside_is_unproven(self):
        self.branch_with_work("feature/a")
        rid = self.add("merged feature/* -> main")
        self.git("merge", "-q", "--ff-only", "feature/a")
        self.git("switch", "-q", "-c", "feature/b")
        self.commit("b.txt")
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--ff-only", "feature/b")  # feature/b was never observed outside
        outcome = self.evaluate(rid)
        self.assertEqual(outcome.status, expiry.UNCLEAR)
        self.assertIn("feature/b", outcome.evidence)


class ManyRulesTest(ExpiryCase):
    """A project with many global and temporary rules."""

    def setUp(self) -> None:
        super().setUp()
        self.init_repo()

    def many(self, n_global: int, n_unproven: int) -> list:
        main = self.head("main")
        perm = ["# Permanent rules", ""]
        for i in range(n_global):
            perm += ["## R-%06x: Follow house rule number %d" % (0x100000 + i, i), "- scope: global", ""]
        temp = ["# Temporary rules", ""]
        ids = []
        for i in range(n_unproven):
            self.git("branch", "work-%d" % i)  # at main: in the target, no proof
            rid = "R-%06x" % (0x200000 + i)
            ids.append(rid)
            temp += ["## %s: Leave module %d alone" % (rid, i), "- scope: paths `mod%d/**`" % i,
                     "- until: merged work-%d -> main (main at %s)" % (i, main[:12]), ""]
        self.mem.mkdir(parents=True, exist_ok=True)
        (self.mem / "permanent.md").write_text("\n".join(perm), encoding="utf-8")
        (self.mem / "temporary.md").write_text("\n".join(temp), encoding="utf-8")
        return ids

    def test_notices_never_crowd_out_the_global_rules(self):
        ids = self.many(10, 40)
        context = self.start()
        self.assertIn("[nsit] never-say-it-twice project memory", context)
        self.assertEqual(context.count("Follow house rule number"), 10)
        shown = [rid for rid in ids if rid in context]
        self.assertTrue(shown)
        self.assertLess(len(shown), 40)
        self.assertIn("nsit list", context)
        later = self.start(source="compact")  # notices cut off before are still due
        self.assertTrue(any(rid in later for rid in ids if rid not in shown))
        self.assertFalse(any(rid in later for rid in shown))

    def test_a_check_makes_few_git_calls(self):
        self.many(0, 30)
        calls = []
        real = env.run_git

        def counting(root, *args, **kw):
            calls.append(args[0])
            return real(root, *args, **kw)
        with mock.patch.object(env, "run_git", counting):
            ended, partial = expiry.check(self.project)
        self.assertEqual(len(partial), 30)
        self.assertLess(len(calls), 15, calls)
