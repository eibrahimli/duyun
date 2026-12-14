"""T10: stale references found in memory and instruction files, checked on disk, in
package.json and the Makefile, and against git status; the SessionStart notice."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from support import ProjectCase, fixture, run_hook

from nsit import deliver, env, stale, store, sweep

RULE = """## R-aaaaaa: Keep dates in one helper
- why: one place for time zones
- scope: global
- enforce: remind
- by: Test · 2026-12-01 · commit {commit}
- refs: `{ref}`
"""


class StaleCase(ProjectCase):
    def write(self, rel: str, text: str = "x\n") -> Path:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def commit_all(self, msg: str = "work") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def findings(self):
        memory = store.load(self.project)
        return stale.check_refs(self.project, stale.find_refs(self.project, memory))

    def by_name(self):
        return {f.ref.name: f for f in self.findings()}


class FindRefsTest(StaleCase):
    def test_kinds_from_instruction_lines(self) -> None:
        self.write("CLAUDE.md", "\n".join([
            "- Dates live in `src/utils/date.ts`.",
            "- Run `npm run test:unit` before pushing; `make lint` too.",
            "- Docs: `https://example.invalid/a.html`, globs like `src/**/*.ts` and `pnpm install`.",
            "- Run npm run build in prose.",
            "- make sure prose never counts as a target.",
            "```sh",
            "make deploy",
            "```",
        ]) + "\n")
        refs = {(r.kind, r.name, r.source) for r in stale.find_refs(self.project, store.load(self.project))}
        self.assertEqual(refs, {
            ("path", "src/utils/date.ts", "CLAUDE.md:1"),
            ("script", "test:unit", "CLAUDE.md:2"),
            ("target", "lint", "CLAUDE.md:2"),
            ("script", "build", "CLAUDE.md:4"),
            ("target", "deploy", "CLAUDE.md:7"),
        })

    def test_rule_refs_carry_their_commit(self) -> None:
        self.write(".claude/project-memory/permanent.md", RULE.format(commit="1a2b3c4", ref="src/date.ts"))
        refs = stale.find_refs(self.project, store.load(self.project))
        self.assertEqual([(r.source, r.kind, r.name, r.commit) for r in refs],
                         [("R-aaaaaa", "path", "src/date.ts", "1a2b3c4")])

    def test_prose_and_rule_words_are_not_references(self) -> None:
        self.write("node_modules/.bin/tsc")
        self.write("package.json", json.dumps({"scripts": {"format": "x"}}))
        self.write("CLAUDE.md", "- We use pnpm for everything.\n- Use yarn and not npm.\n"
                                "```sh\n# make sure it builds\n```\n")
        self.write("Makefile", "build:\n\ttrue\n")
        self.write(".claude/project-memory/permanent.md",
                   "## R-bbbbbb: Never leave `console.log` in code\n- why: prefer `logger.debug`\n"
                   "- scope: global\n- enforce: remind\n")
        self.assertEqual(self.findings(), [])

    def test_private_files_are_never_read(self) -> None:
        self.write("CLAUDE.local.md", "- See `src/secret-plan.ts`.\n")
        self.write("sub/claude.local.md", "- See `src/other.ts`.\n")
        self.assertEqual(stale.find_refs(self.project, store.load(self.project)), [])


class ScriptAndTargetTest(StaleCase):
    def test_renamed_script_is_suggested(self) -> None:
        self.write("package.json", json.dumps({"scripts": {"test": "jest", "build": "tsc"}}))
        self.write("CLAUDE.md", "- Run `npm run test:unit` and `npm run build`.\n")
        found = self.by_name()
        self.assertEqual(set(found), {"test:unit"})
        self.assertEqual((found["test:unit"].status, found["test:unit"].suggestion), ("missing", "test"))

    def test_installed_tools_and_own_commands_are_ignored(self) -> None:
        self.write("package.json", json.dumps({"scripts": {"lint": "eslint ."}}))
        self.write("node_modules/.bin/tsc")
        self.write("node_modules/.bin/jest")
        self.write("CLAUDE.md", "- Use `pnpm install`, `pnpm tsc`, `yarn jest`, `pnpm lint`, `yarn add x`.\n"
                                "- Then `pnpm run lnt`.\n")
        found = self.by_name()
        self.assertEqual(set(found), {"lnt"})
        self.assertEqual(found["lnt"].suggestion, "lint")

    def test_without_node_modules_only_npm_run_is_checked(self) -> None:
        self.write("package.json", json.dumps({"scripts": {}}))
        self.write("CLAUDE.md", "- `pnpm tsc`, `yarn jest`, `npm run gone`.\n")
        self.assertEqual(set(self.by_name()), {"gone"})

    def test_nearest_package_json_wins(self) -> None:
        self.write("package.json", json.dumps({"scripts": {"root-only": "x"}}))
        self.write("web/package.json", json.dumps({"scripts": {"dev": "vite"}}))
        self.write("web/CLAUDE.md", "- `npm run dev`, `npm run root-only`.\n")
        self.assertEqual(set(self.by_name()), {"root-only"})

    def test_make_targets(self) -> None:
        self.write("Makefile", "VAR := 1\n.PHONY: lint test\nlint test:\n\techo hi\n")
        self.write("CLAUDE.md", "- `make lint`, `make tests`.\n")
        found = self.by_name()
        self.assertEqual(set(found), {"tests"})
        self.assertEqual(found["tests"].suggestion, "test")

    def test_makefile_with_include_or_pattern_rules_reports_nothing(self) -> None:
        self.write("CLAUDE.md", "- `make gone`.\n")
        self.write("Makefile", "include other.mk\nlint:\n\ttrue\n")
        self.assertEqual(self.findings(), [])
        self.write("Makefile", "%.o: %.c\n\tcc $<\n")
        self.assertEqual(self.findings(), [])

    def test_existing_paths_and_urls_are_ignored(self) -> None:
        self.write("src/a.ts")
        self.write("CLAUDE.md", "- `src/a.ts`, `./src/a.ts`, `https://example.invalid/x.ts`.\n")
        self.assertEqual(self.findings(), [])


class StatusTest(StaleCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_repo()

    def test_staged_rename_suggests_new_path(self) -> None:
        self.write("src/utils/date.ts")
        self.write("CLAUDE.md", "- Dates live in `src/utils/date.ts`.\n")
        self.commit_all()
        (self.project / "src/lib").mkdir()
        self.git("mv", "src/utils/date.ts", "src/lib/date.ts")
        f = self.by_name()["src/utils/date.ts"]
        self.assertEqual((f.status, f.suggestion, f.note), ("renamed", "src/lib/date.ts", "staged"))
        self.assertIn("staged", stale.notice(f))

    def test_unstaged_deletion_is_uncommitted(self) -> None:
        self.write("src/old.ts")
        self.write("CLAUDE.md", "- See `src/old.ts`.\n")
        self.commit_all()
        os.unlink(str(self.project / "src/old.ts"))
        f = self.by_name()["src/old.ts"]
        self.assertEqual((f.status, f.note), ("deleted", "uncommitted"))
        self.assertIn("deleted (uncommitted)", stale.notice(f))

    def test_invalid_utf8_file_name_does_not_break_the_scan(self) -> None:
        import subprocess
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=str(self.project), input=b"x\n",
                              stdout=subprocess.PIPE, check=True).stdout.decode().strip()
        subprocess.run([b"git", b"update-index", b"--add", b"--cacheinfo",
                        b"100644," + blob.encode() + b",src/\xff-old.ts"], cwd=str(self.project), check=True)
        self.write("src/date.ts")
        (self.project / "CLAUDE.md").write_bytes(b"- See `src/date.ts` and `src/gone.ts`, `src/\xff-old.ts`.\n")
        self.commit_all()
        self.git("mv", "src/date.ts", "src/day.ts")
        found = self.by_name()
        self.assertEqual(found["src/date.ts"].suggestion, "src/day.ts")


class NestedTest(StaleCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_repo()
        self.write("web/src/util.ts")
        self.write("web/CLAUDE.md", "- Helpers live in `src/util.ts`.\n")
        self.commit_all()

    def test_path_relative_to_a_nested_claude_md(self) -> None:
        self.git("mv", "web/src/util.ts", "web/src/helpers.ts")
        f = self.by_name()["src/util.ts"]
        self.assertEqual((f.status, f.suggestion, f.note), ("renamed", "web/src/helpers.ts", "staged"))
        self.commit_all("move")
        f = self.by_name()["src/util.ts"]
        self.assertEqual((f.status, f.suggestion), ("renamed", "web/src/helpers.ts"))

    def test_project_in_a_subfolder_of_the_repo(self) -> None:
        sub = self.project / "web"
        self.git("mv", "web/src/util.ts", "web/src/helpers.ts")
        self.commit_all("move")
        f = {x.ref.name: x for x in stale.check_refs(sub, stale.find_refs(sub, store.load(sub)))}["src/util.ts"]
        self.assertEqual((f.status, f.suggestion), ("renamed", "src/helpers.ts"))

    def test_worktree_rename_keeps_status_in_step(self) -> None:
        self.write("web/src/a.ts")
        self.write("web/CLAUDE.md", "- See `src/a.ts` and `src/util.ts`.\n")
        self.commit_all("a")
        os.rename(str(self.project / "web/src/a.ts"), str(self.project / "web/src/b.ts"))
        self.git("add", "-N", "web/src/b.ts")
        os.unlink(str(self.project / "web/src/util.ts"))
        found = self.by_name()
        self.assertEqual((found["src/util.ts"].status, found["src/util.ts"].note), ("deleted", "uncommitted"))


class CacheTest(StaleCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_repo()
        self.write("src/a.ts")
        self.write("CLAUDE.md", "- See `src/a.ts`.\n")
        self.commit_all()
        self.git("rm", "-q", "src/a.ts")
        self.git("commit", "-q", "-m", "drop a")

    def test_repeat_run_makes_no_git_calls(self) -> None:
        refs = stale.find_refs(self.project, store.load(self.project))
        first = stale.check_refs(self.project, refs)
        self.assertEqual([f.status for f in first], ["deleted"])
        with mock.patch.object(env, "run_git", side_effect=AssertionError("git called")):
            self.assertEqual(stale.check_refs(self.project, refs), first)

    def test_new_commit_invalidates_the_cache(self) -> None:
        refs = stale.find_refs(self.project, store.load(self.project))
        stale.check_refs(self.project, refs)
        self.write("src/a.ts")
        self.commit_all("bring a back")
        self.assertEqual(stale.check_refs(self.project, refs), [])

    def test_cache_holds_no_secret(self) -> None:
        fake = "sk-ant-" + "x" * 24
        self.write("CLAUDE.md", "- See `src/a.ts` and `%s/key.ts`.\n" % fake)
        self.commit_all("secret ref")
        stale.check_refs(self.project, stale.find_refs(self.project, store.load(self.project)))
        state = (self.project / ".claude/project-memory/.state/state.json")
        self.assertNotIn(fake, state.read_text("utf-8") if state.exists() else "")


class NoticeTest(StaleCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_repo()
        self.write("src/a.ts")
        self.write("CLAUDE.md", "- See `src/a.ts`.\n")
        self.commit_all()
        self.git("rm", "-q", "src/a.ts")
        self.git("commit", "-q", "-m", "drop a")

    def payload(self, name: str) -> dict:
        p = fixture(name)
        p["cwd"] = str(self.project)
        return p

    def test_shown_once_per_session_asking_to_replace(self) -> None:
        start = self.payload("session_start_startup.json")
        out = stale.on_session_start(start, self.project)
        self.assertIn("`CLAUDE.md:1` references `src/a.ts`, deleted in", out["context"])
        self.assertIn("replac", out["context"])
        self.assertIsNone(stale.on_session_start(start, self.project))

    def test_resume_shows_it_again_at_the_first_prompt(self) -> None:
        resume = self.payload("session_start_resume.json")
        deliver.on_session_start(resume, self.project)
        stale.on_session_start(resume, self.project)
        prompt = self.payload("user_prompt_submit.json")
        prompt["session_id"] = resume["session_id"]
        out = deliver.on_prompt(prompt, self.project)
        self.assertIn("references `src/a.ts`", out["context"])
        again = deliver.on_prompt(prompt, self.project)
        self.assertNotIn("src/a.ts", (again or {}).get("context", ""))

    def test_resume_prompt_stays_within_the_limit(self) -> None:
        refs = "".join("- See `gone/f%d.ts`.\n" % i for i in range(40))
        rules = "".join("## R-%06x: Global rule number %d with a longer title to fill space\n- why: %s\n"
                        "- scope: global\n- enforce: remind\n\n" % (i, i, "w" * 60) for i in range(30))
        rules += "".join("## R-%06x: Keyword rule number %d about pnpm with a longer title\n- why: %s\n"
                         "- scope: keywords pnpm\n- enforce: remind\n\n" % (100 + i, i, "k" * 60)
                         for i in range(15))
        self.write(".claude/project-memory/permanent.md", rules)
        for i in range(40):
            self.write("gone/f%d.ts" % i)
        self.write("CLAUDE.md", refs)
        self.commit_all("refs")
        self.git("rm", "-q", "-r", "gone")
        self.commit_all("drop")
        resume = self.payload("session_start_resume.json")
        sweep.on_session_start(resume, self.project)  # dispatch runs it first (T11)
        deliver.on_session_start(resume, self.project)
        stale.on_session_start(resume, self.project)
        prompt = self.payload("user_prompt_submit.json")
        prompt["session_id"] = resume["session_id"]
        out = deliver.on_prompt(prompt, self.project)
        self.assertLessEqual(len(out["context"]), 3700)
        self.assertIn("Global project rules", out["context"])

    def test_through_dispatch(self) -> None:
        start = self.payload("session_start_startup.json")
        proc = run_hook("SessionStart", json.dumps(start).encode())
        self.assertEqual(proc.returncode, 0)
        ctx = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("`CLAUDE.md:1` references `src/a.ts`, deleted in", ctx)


if __name__ == "__main__":
    unittest.main()
