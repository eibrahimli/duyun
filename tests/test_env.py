"""T01: project root, git, state and symlink handling in nsit.env."""
from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import textwrap
import time
import unittest
import warnings
from pathlib import Path

from support import LIB, ProjectCase

from nsit import env


def state_dir(root: Path) -> Path:
    return root / ".claude" / "project-memory" / ".state"


class RootTest(ProjectCase):
    def test_hook_root_is_claude_project_dir(self) -> None:
        sub = self.project / "a" / "b"
        sub.mkdir(parents=True)
        self.assertEqual(env.project_root(sub), self.project)

    def test_cli_root_from_subfolder_uses_memory_folder(self) -> None:
        self.init_repo()
        env.prepare(self.project)
        sub = self.project / "src" / "deep"
        sub.mkdir(parents=True)
        os.environ.pop("CLAUDE_PROJECT_DIR")
        self.assertEqual(env.project_root(sub), self.project)

    def test_monorepo_subproject_hook_and_cli_agree(self) -> None:
        repo = self.init_repo(self.tmp / "mono")
        app = repo / "apps" / "web"
        (app / "src").mkdir(parents=True)
        os.environ["CLAUDE_PROJECT_DIR"] = str(app)
        hook_root = env.project_root(app / "src")
        env.prepare(hook_root)
        os.environ.pop("CLAUDE_PROJECT_DIR")
        self.assertEqual(hook_root, app)
        self.assertEqual(env.project_root(app / "src"), app)

    def test_nested_memory_folders_use_the_session_root(self) -> None:
        mono = self.init_repo(self.tmp / "mono")
        web = mono / "apps" / "web"
        (web / "src").mkdir(parents=True)
        env.prepare(mono)
        env.prepare(web)
        os.environ.pop("CLAUDE_PROJECT_DIR")
        os.environ["NSIT_PROJECT_ROOT"] = str(mono)
        self.assertEqual(env.project_root(web / "src"), mono)
        os.environ["NSIT_PROJECT_ROOT"] = str(web)
        self.assertEqual(env.project_root(mono), web)
        os.environ["CLAUDE_PROJECT_DIR"] = str(mono)
        self.assertEqual(env.project_root(web), mono)

    def test_session_root_that_is_gone_is_ignored(self) -> None:
        os.environ.pop("CLAUDE_PROJECT_DIR")
        os.environ["NSIT_PROJECT_ROOT"] = str(self.tmp / "gone")
        env.prepare(self.project)
        self.assertEqual(env.project_root(self.project / ".claude"), self.project)

    def test_export_root_writes_a_line_bash_can_source(self) -> None:
        for name in ("plain", "with space", "it's $HOME `x`"):
            with self.subTest(name=name):
                root = self.tmp / name
                root.mkdir()
                env_file = self.tmp / ("env-" + str(len(name)))
                env_file.write_text("export OTHER=1\n", encoding="utf-8")
                os.environ["CLAUDE_ENV_FILE"] = str(env_file)
                env.export_root(root)
                out = subprocess.run(["bash", "-c", 'source "$1"; printf %s "$NSIT_PROJECT_ROOT"', "-",
                                      str(env_file)], stdout=subprocess.PIPE, check=True).stdout
                self.assertEqual(out.decode("utf-8"), str(root))
                self.assertTrue(env_file.read_text(encoding="utf-8").startswith("export OTHER=1\n"))

    def test_export_root_skips_odd_roots_and_missing_file(self) -> None:
        env.export_root(self.project)  # no CLAUDE_ENV_FILE: nothing to do
        env_file = self.tmp / "envfile"
        os.environ["CLAUDE_ENV_FILE"] = str(env_file)
        env.export_root(self.tmp / "line\nbreak")
        self.assertFalse(env_file.exists())
        target = self.tmp / "target"
        target.write_text("", encoding="utf-8")
        env_file.symlink_to(target)
        env.export_root(self.project)
        self.assertEqual(target.read_text(encoding="utf-8"), "")

    def test_fallback_git_toplevel_then_cwd(self) -> None:
        os.environ.pop("CLAUDE_PROJECT_DIR")
        repo = self.init_repo()
        sub = repo / "x"
        sub.mkdir()
        self.assertEqual(env.project_root(sub), repo)
        plain = self.tmp / "plain" / "y"
        plain.mkdir(parents=True)
        self.assertEqual(env.project_root(plain), plain)

    def test_symlinked_project_folder_gives_same_root(self) -> None:
        link = self.tmp / "link to project"
        link.symlink_to(self.project)
        env.prepare(self.project)
        os.environ["CLAUDE_PROJECT_DIR"] = str(link)
        self.assertEqual(env.project_root(), self.project)
        os.environ.pop("CLAUDE_PROJECT_DIR")
        self.assertEqual(env.project_root(link / ".claude"), self.project)

    def test_symlinked_memory_folder_is_not_a_root(self) -> None:
        os.environ.pop("CLAUDE_PROJECT_DIR")
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (self.project / ".claude").mkdir()
        (self.project / ".claude" / "project-memory").symlink_to(elsewhere)
        sub = self.project / "s"
        sub.mkdir()
        self.assertEqual(env.project_root(sub), sub)


class GitTest(ProjectCase):
    def test_not_a_repo(self) -> None:
        info = env.repo_info(self.project)
        self.assertEqual(info, env.RepoInfo(False, False, None))
        self.assertIsNone(env.run_git(self.project, "rev-parse", "HEAD"))

    def test_repo_head_and_shallow_clone(self) -> None:
        src = self.init_repo()
        (src / "two.txt").write_text("2\n", encoding="utf-8")
        self.git("add", "two.txt")
        self.git("commit", "-q", "-m", "second")
        head = self.git("rev-parse", "HEAD").strip()
        info = env.repo_info(src)
        self.assertEqual(info, env.RepoInfo(True, False, head))
        clone = self.tmp / "clone"
        self.git("clone", "-q", "--depth", "1", "file://" + str(src), str(clone))
        self.assertEqual(env.repo_info(clone), env.RepoInfo(True, True, head))

    def test_unborn_head(self) -> None:
        self.git("init", "-q", "-b", "main")
        self.assertEqual(env.repo_info(self.project), env.RepoInfo(True, False, None))

    def test_sha256_repository_gives_64_char_ids(self) -> None:
        self.init_repo(sha256=True)
        head = env.repo_info(self.project).head
        self.assertIsNotNone(head)
        self.assertEqual(len(head), 64)

    def test_no_index_lock_needed_or_created(self) -> None:
        self.init_repo()
        readme = self.project / "README.txt"
        readme.write_text("same", encoding="utf-8")
        self.git("add", "README.txt")
        self.git("commit", "-q", "-m", "same")
        os.utime(str(readme), (1_000_000_000, 1_000_000_000))  # stat-dirty: plain status would refresh the index
        index = self.project / ".git" / "index"
        before = os.stat(str(index))
        self.assertIsNotNone(env.run_git(self.project, "status", "--porcelain"))
        self.assertTrue(env.repo_info(self.project).is_repo)
        env.project_root(self.project)
        env.prepare(self.project)
        env.update_state(self.project, lambda s: {"head_commit": "abc123"})
        after = os.stat(str(index))
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertFalse((self.project / ".git" / "index.lock").exists())

    def test_refuses_output_options(self) -> None:
        self.init_repo()
        for args in (("log", "--output=out.txt", "-1"), ("diff", "--output", "out.txt"),
                     ("show", "--output=out.txt")):
            with self.assertRaises(ValueError):
                env.run_git(self.project, *args)
        self.assertFalse((self.project / "out.txt").exists())

    def test_refuses_commands_that_change_or_fetch(self) -> None:
        for sub in ("fetch", "pull", "push", "commit", "add", "checkout", "gc"):
            with self.assertRaises(ValueError):
                env.run_git(self.project, sub)

    def _stub_git(self, body: str) -> None:
        stub = self.tmp / "stubbin"
        stub.mkdir()
        script = stub / "git"
        script.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        script.chmod(0o755)
        os.environ["PATH"] = str(stub)

    def test_git_gets_only_the_variables_it_needs(self) -> None:
        os.environ["NSIT_FAKE_TOKEN"] = "not-for-git"
        os.environ["GIT_DIR"] = str(self.tmp / "elsewhere")
        try:
            self._stub_git("exec /usr/bin/env")
            out = env.run_git(self.project, "version")
        finally:
            os.environ.pop("NSIT_FAKE_TOKEN")
        names = {line.split("=", 1)[0] for line in out.splitlines() if "=" in line}
        shell_added = {"PWD", "SHLVL", "_", "OLDPWD"}
        self.assertLessEqual(names - shell_added, set(env.GIT_ENV_KEEP) | {"GIT_OPTIONAL_LOCKS", "GIT_TERMINAL_PROMPT"})
        self.assertNotIn("NSIT_FAKE_TOKEN", names)
        self.assertNotIn("GIT_DIR", names)
        self.assertIn("GIT_CONFIG_GLOBAL", names)

    def test_git_dir_in_environment_does_not_redirect(self) -> None:
        other = self.init_repo(self.tmp / "other")
        (other / "x.txt").write_text("x", encoding="utf-8")
        self.git("add", "x.txt", cwd=other)
        self.git("commit", "-q", "-m", "x", cwd=other)
        self.init_repo()
        head = self.git("rev-parse", "HEAD").strip()
        os.environ["GIT_DIR"] = str(other / ".git")
        self.assertEqual(env.repo_info(self.project).head, head)

    def test_timeout_returns_none(self) -> None:
        self._stub_git("sleep 5")
        start = time.monotonic()
        self.assertIsNone(env.run_git(self.project, "rev-parse", "HEAD", timeout=0.3))
        self.assertLess(time.monotonic() - start, 3)

    def test_missing_git_returns_none(self) -> None:
        empty = self.tmp / "empty"
        empty.mkdir()
        os.environ["PATH"] = str(empty)
        self.assertIsNone(env.run_git(self.project, "rev-parse", "HEAD"))
        self.assertEqual(env.repo_info(self.project), env.RepoInfo(False, False, None))

    def test_invalid_utf8_output_does_not_crash(self) -> None:
        self._stub_git(r"printf 'br\377anch\n'")
        out = env.run_git(self.project, "rev-parse", "--abbrev-ref", "HEAD")
        self.assertEqual(out.encode("utf-8", "surrogateescape"), b"br\xffanch\n")


class StateTest(ProjectCase):
    def test_prepare_creates_ignored_state_folder(self) -> None:
        self.init_repo()
        self.assertIsNone(env.prepare(self.project))
        sd = state_dir(self.project)
        self.assertTrue(sd.is_dir())
        self.assertEqual((sd / ".gitignore").read_text(encoding="utf-8"), "*\n")
        env.update_state(self.project, lambda s: {"count": 1})
        env.update_state(self.project, lambda s: {"count": 2}, session="s1")
        for name in ("state.json", "session-s1.json", "lock", ".gitignore"):
            rel = ".claude/project-memory/.state/" + name
            res = subprocess.run(["git", "check-ignore", "-q", rel], cwd=str(self.project))
            self.assertEqual(res.returncode, 0, name)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")

    def test_round_trip_allowed_kinds(self) -> None:
        state = {
            "violation_count_by_id": {"R-3f2a9c": 2},
            "head_commit": "a" * 64,
            "base_branch": "feature/redesign-2",
            "last_edit_path": "src/my file.ts",
            "scope_globs": ["npm *", "src/**/*.py"],
            "sig": "0123456789abcdef",
            "file_hashes": ["sha256:" + "b" * 64],
            "source": "CLAUDE.md:12 #a1b2c3d4",
            "commit_by_branch": {"main": "9f8e7d6"},
            "shown_ids_by_agent": {"main": ["R-3f2a9c"], "agent-1": []},
            "keep": True,
            "nested": {"seen_at": 1765600000.5, "flags": [True, None, 3]},
        }
        out = env.update_state(self.project, lambda s: state)
        self.assertEqual(out, state)
        self.assertEqual(env.read_state(self.project), state)

    def test_fn_may_mutate_in_place(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1})

        def bump(s: dict) -> None:
            s["count"] += 1

        self.assertEqual(env.update_state(self.project, bump), {"count": 2})

    def test_free_text_is_refused(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1})
        before = (state_dir(self.project) / "state.json").read_bytes()
        bad = [
            {"note": "the staging password is hunter2"},
            {"prompt": "use pnpm"},
            {"title_path": "line one\nline two"},
            {"rule_id": "has space"},
            {"head_commit": "not a commit"},
            {"Bad Key": 1},
            {"count_by_id": {"free text key": 1}},
            {"items": ["loose string"]},
            {"base_branch": "a..b"},
            {"source": "CLAUDE.md line twelve"},
        ]
        for value in bad:
            with self.subTest(value=list(value)):
                with self.assertRaises(ValueError) as cm:
                    env.update_state(self.project, lambda s, v=value: v)
                self.assertNotIn("hunter2", str(cm.exception))
        self.assertEqual((state_dir(self.project) / "state.json").read_bytes(), before)

    def test_corrupt_state_recovers(self) -> None:
        env.prepare(self.project)
        path = state_dir(self.project) / "state.json"
        junk_list = (b"{not json", b"\xff\xfe\x00", b"[1, 2]", b'{"note": "free text here"}',
                     b"[" * 100000, b'{"a": ' * 600 + b"1" + b"}" * 600, b'{"count": NaN}',
                     b'{"count": Infinity}')
        for junk in junk_list:
            with self.subTest(junk=junk[:20]):
                path.write_bytes(junk)
                self.assertEqual(env.read_state(self.project), {})
                self.assertEqual(env.update_state(self.project, lambda s: dict(s, count=1)), {"count": 1})
                self.assertEqual(json.loads(path.read_bytes()), {"count": 1})

    def test_sessions_are_separate(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1}, session="aaa-1")
        env.update_state(self.project, lambda s: {"count": 2}, session="bbb-2")
        self.assertEqual(env.read_state(self.project, session="aaa-1"), {"count": 1})
        self.assertEqual(env.read_state(self.project, session="bbb-2"), {"count": 2})
        self.assertEqual(env.read_state(self.project, session="ccc-3"), {})
        self.assertEqual(env.read_state(self.project), {})

    def test_session_id_cannot_escape(self) -> None:
        for bad in ("../state", "a/b", "", ".hidden", "x" * 200):
            with self.assertRaises(ValueError):
                env.read_state(self.project, session=bad)
            with self.assertRaises(ValueError):
                env.update_state(self.project, lambda s: {}, session=bad)

    def test_old_session_files_are_removed(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1}, session="old")
        env.update_state(self.project, lambda s: {"count": 1}, session="new")
        sd = state_dir(self.project)
        now = 2_000_000_000.0
        os.utime(str(sd / "session-old.json"), (now - 8 * 86400, now - 8 * 86400))
        os.utime(str(sd / "session-new.json"), (now - 6 * 86400, now - 6 * 86400))
        env.prepare(self.project, now=now)
        self.assertFalse((sd / "session-old.json").exists())
        self.assertTrue((sd / "session-new.json").exists())

    def test_parallel_writers_never_corrupt(self) -> None:
        env.prepare(self.project)
        script = textwrap.dedent("""
            import sys
            sys.path.insert(0, sys.argv[1])
            from pathlib import Path
            from nsit import env
            root = Path(sys.argv[2])
            def bump(s):
                s["count"] = s.get("count", 0) + 1
            for _ in range(int(sys.argv[3])):
                env.update_state(root, bump)
                env.update_state(root, bump, session=sys.argv[4])
                assert isinstance(env.read_state(root), dict)
        """)
        procs = [
            subprocess.Popen([sys.executable, "-I", "-c", script, str(LIB), str(self.project), "60", "s%d" % i])
            for i in range(4)
        ]
        for p in procs:
            self.assertEqual(p.wait(timeout=120), 0)
        self.assertEqual(env.read_state(self.project), {"count": 240})
        for i in range(4):
            self.assertEqual(env.read_state(self.project, session="s%d" % i), {"count": 60})
        leftovers = [p.name for p in state_dir(self.project).iterdir() if p.name.startswith("nsit-tmp-")]
        self.assertEqual(leftovers, [])

    def test_nested_update_does_not_deadlock(self) -> None:
        def outer(s: dict) -> dict:
            env.update_state(self.project, lambda t: {"count": 7}, session="inner")
            return {"count": 1}

        env.update_state(self.project, outer)
        self.assertEqual(env.read_state(self.project, session="inner"), {"count": 7})

    def test_nested_update_through_another_spelling_does_not_deadlock(self) -> None:
        link = self.tmp / "link"
        link.symlink_to(self.project)
        script = textwrap.dedent("""
            import sys
            sys.path.insert(0, sys.argv[1])
            from pathlib import Path
            from nsit import env
            def outer(s):
                env.update_state(Path(sys.argv[3]), lambda t: {"count": 7}, session="inner")
                return {"count": 1}
            env.update_state(Path(sys.argv[2]), outer)
        """)
        res = subprocess.run([sys.executable, "-I", "-c", script, str(LIB), str(self.project), str(link)],
                             timeout=20)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(env.read_state(self.project, session="inner"), {"count": 7})

    def test_nested_update_of_the_same_file_is_refused(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1})
        before = (state_dir(self.project) / "state.json").read_bytes()

        def outer(s: dict) -> dict:
            env.update_state(self.project, lambda t: dict(t, inner_count=5))
            return {"count": 2}

        with self.assertRaises(RuntimeError):
            env.update_state(self.project, outer)
        self.assertEqual((state_dir(self.project) / "state.json").read_bytes(), before)
        self.assertEqual(env.update_state(self.project, lambda s: dict(s, count=3)), {"count": 3})

    def test_state_folder_deleted_meanwhile_is_recreated(self) -> None:
        env.prepare(self.project)
        import shutil
        shutil.rmtree(str(state_dir(self.project)))
        self.assertEqual(env.update_state(self.project, lambda s: {"count": 1}), {"count": 1})
        self.assertTrue((state_dir(self.project) / ".gitignore").is_file())


class SymlinkTest(ProjectCase):
    def setUp(self) -> None:
        super().setUp()
        self.target = self.tmp / "target"
        self.target.mkdir()
        self.victim = self.target / "victim.json"
        self.victim.write_bytes(b'{"count": 99}')

    def assert_update_refused(self, session: str | None = None) -> None:
        with self.assertRaises(env.Unsafe) as cm:
            env.update_state(self.project, lambda s: {"count": 1}, session=session)
        self.assertTrue(cm.exception.notice.startswith("nsit: project memory is off"))

    def assert_untouched(self) -> None:
        self.assertEqual(self.victim.read_bytes(), b'{"count": 99}')

    def test_symlinked_state_json(self) -> None:
        env.prepare(self.project)
        link = state_dir(self.project) / "state.json"
        link.symlink_to(self.victim)
        self.assertEqual(env.read_state(self.project), {})
        self.assert_update_refused()
        self.assertTrue(link.is_symlink())
        self.assert_untouched()
        self.assertIn("state.json", env.prepare(self.project) or "")

    def test_symlinked_session_file(self) -> None:
        env.prepare(self.project)
        (state_dir(self.project) / "session-s1.json").symlink_to(self.victim)
        self.assertEqual(env.read_state(self.project, session="s1"), {})
        self.assert_update_refused(session="s1")
        self.assert_untouched()

    def test_symlinked_lock(self) -> None:
        env.prepare(self.project)
        (state_dir(self.project) / "lock").unlink()
        (state_dir(self.project) / "lock").symlink_to(self.victim)
        self.assert_update_refused()
        self.assertEqual(env.read_state(self.project), {})
        self.assertFalse((state_dir(self.project) / "state.json").exists())
        self.assert_untouched()
        self.assertIn("lock", env.prepare(self.project) or "")

    def test_symlinked_state_folder(self) -> None:
        mem = self.project / ".claude" / "project-memory"
        mem.mkdir(parents=True)
        (mem / ".state").symlink_to(self.target)
        notice = env.prepare(self.project)
        self.assertIn(".state", notice or "")
        self.assert_update_refused()
        self.assertEqual(env.read_state(self.project), {})
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), ["victim.json"])
        self.assert_untouched()

    def test_symlinked_memory_folder(self) -> None:
        (self.project / ".claude").mkdir()
        (self.project / ".claude" / "project-memory").symlink_to(self.target)
        self.assertIsNotNone(env.prepare(self.project))
        self.assert_update_refused()
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), ["victim.json"])

    def test_symlinked_claude_folder(self) -> None:
        (self.project / ".claude").symlink_to(self.target)
        self.assertIsNotNone(env.prepare(self.project))
        self.assert_update_refused()
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), ["victim.json"])

    def test_unreadable_state_is_not_overwritten(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can read anything")
        env.update_state(self.project, lambda s: {"count": 5})
        path = state_dir(self.project) / "state.json"
        path.chmod(0)
        try:
            self.assert_update_refused()
        finally:
            path.chmod(0o644)
        self.assertEqual(json.loads(path.read_bytes()), {"count": 5})

    def test_read_nofollow(self) -> None:
        real = self.project / "real.txt"
        real.write_bytes(b"ok\xff")
        link = self.project / "link.txt"
        link.symlink_to(real)
        self.assertEqual(env.read_nofollow(real), b"ok\xff")
        self.assertIsNone(env.read_nofollow(link))
        self.assertIsNone(env.read_nofollow(self.project / "missing"))
        self.assertIsNone(env.read_nofollow(self.project))
        fifo = self.project / "fifo"
        os.mkfifo(str(fifo))
        self.assertIsNone(env.read_nofollow(fifo))


class SizeLimitTest(ProjectCase):
    """State files over MAX_READ are never overwritten, and never written."""

    def setUp(self) -> None:
        super().setUp()
        self._limit = env.MAX_READ
        env.MAX_READ = 1000

    def tearDown(self) -> None:
        env.MAX_READ = self._limit
        super().tearDown()

    def test_oversized_state_file_is_kept(self) -> None:
        for session in (None, "s1"):
            with self.subTest(session=session):
                env.prepare(self.project)
                name = "state.json" if session is None else "session-s1.json"
                path = state_dir(self.project) / name
                big = b'{"count": 1, "pad": [' + b"0, " * 600 + b"0]}"
                path.write_bytes(big)
                with self.assertRaises(env.Unsafe) as cm:
                    env.update_state(self.project, lambda s: {"count": 2}, session=session)
                self.assertIn(name, cm.exception.notice)
                self.assertIn("limit", cm.exception.notice)
                self.assertEqual(path.read_bytes(), big)
                self.assertEqual(env.read_state(self.project, session=session), {})
                self.assertEqual(path.read_bytes(), big)

    def test_prepare_reports_oversized_state(self) -> None:
        env.prepare(self.project)
        path = state_dir(self.project) / "state.json"
        path.write_bytes(b"x" * 1001)
        self.assertIn("state.json", env.prepare(self.project) or "")
        self.assertEqual(path.read_bytes(), b"x" * 1001)

    def test_state_at_the_limit_is_read(self) -> None:
        env.prepare(self.project)
        data = b'{"count": 1}' + b" " * (1000 - 12)
        (state_dir(self.project) / "state.json").write_bytes(data)
        self.assertEqual(env.read_state(self.project), {"count": 1})

    def test_write_over_the_limit_is_refused(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1})
        path = state_dir(self.project) / "state.json"
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            env.update_state(self.project, lambda s: {"pad": [0] * 600})
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaises(ValueError):
            env.update_state(self.project, lambda s: {"pad": [0] * 600}, session="new")
        self.assertFalse((state_dir(self.project) / "session-new.json").exists())
        self.assertEqual([p.name for p in state_dir(self.project).iterdir() if p.name.startswith("nsit-tmp-")], [])


@unittest.skipIf(os.geteuid() == 0, "root ignores file permissions")
class PermissionTest(ProjectCase):
    """Permission errors anywhere on the state path become env.Unsafe: prepare gives a
    notice, read_state gives {}, update_state raises Unsafe and writes nothing."""

    def setUp(self) -> None:
        super().setUp()
        self._modes = []

    def tearDown(self) -> None:
        for path, mode in reversed(self._modes):
            os.chmod(str(path), mode)
        super().tearDown()

    def chmod(self, path: Path, mode: int) -> None:
        self._modes.append((path, os.stat(str(path)).st_mode & 0o7777))
        os.chmod(str(path), mode)

    def assert_all_refused(self, session: str | None = None) -> None:
        notice = env.prepare(self.project)
        self.assertIsNotNone(notice)
        self.assertTrue(notice.startswith("nsit: project memory is off"))
        self.assertEqual(env.read_state(self.project, session=session), {})
        with self.assertRaises(env.Unsafe) as cm:
            env.update_state(self.project, lambda s: {"count": 2}, session=session)
        self.assertTrue(cm.exception.notice.startswith("nsit: project memory is off"))

    def test_state_folder_not_writable(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1})
        sd = state_dir(self.project)
        before = (sd / "state.json").read_bytes()
        self.chmod(sd, 0o500)
        with self.assertRaises(env.Unsafe):
            env.update_state(self.project, lambda s: {"count": 2})
        with self.assertRaises(env.Unsafe):
            env.update_state(self.project, lambda s: {"count": 2}, session="s1")
        self.assertEqual((sd / "state.json").read_bytes(), before)
        self.assertEqual([p.name for p in sd.iterdir() if p.name.startswith("nsit-tmp-")], [])

    def test_old_session_file_that_cannot_be_purged(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1}, session="old")
        sd = state_dir(self.project)
        os.utime(str(sd / "session-old.json"), (1_000_000, 1_000_000))
        self.chmod(sd, 0o500)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            notice = env.prepare(self.project, now=2_000_000_000.0)
            gc.collect()
        self.assertIn(".state", notice or "")
        self.assertEqual([str(w.message) for w in caught if w.category is ResourceWarning], [])

    def test_memory_folder_not_writable(self) -> None:
        mem = self.project / ".claude" / "project-memory"
        mem.mkdir(parents=True)
        self.chmod(mem, 0o500)
        self.assert_all_refused()
        self.assertFalse((mem / ".state").exists())

    def test_claude_folder_not_searchable(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1})
        self.chmod(self.project / ".claude", 0o000)
        self.assert_all_refused()
        self.assert_all_refused(session="s1")

    def test_state_folder_not_searchable(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1})
        self.chmod(state_dir(self.project), 0o000)
        self.assert_all_refused()

    def test_lock_not_writable(self) -> None:
        env.update_state(self.project, lambda s: {"count": 1})
        self.chmod(state_dir(self.project) / "lock", 0o400)
        self.assert_all_refused()

    def test_state_file_not_readable(self) -> None:
        env.update_state(self.project, lambda s: {"count": 5})
        path = state_dir(self.project) / "state.json"
        self.chmod(path, 0o000)
        with self.assertRaises(env.Unsafe) as cm:
            env.update_state(self.project, lambda s: {"count": 1})
        self.assertIn("state.json", cm.exception.notice)
        self.assertEqual(env.read_state(self.project), {})
        os.chmod(str(path), 0o644)
        self.assertEqual(json.loads(path.read_bytes()), {"count": 5})
