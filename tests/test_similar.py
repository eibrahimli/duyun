"""T05: similar wording, exact duplicates and instruction files."""
from __future__ import annotations

import os

from support import ProjectCase

from nsit import similar, store

Scope = store.Scope


def rule(title: str, scope: Scope = Scope(True), **kw) -> store.Rule:
    return store.Rule(title=title, scope=scope, **kw)


class SimilarCase(ProjectCase):
    def add(self, title: str, scope: Scope = Scope(True), **kw) -> store.Rule:
        return store.add(self.project, rule(title, scope, by="Ana", **kw))

    def write(self, rel: str, text: str) -> None:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def sources(self, text: str, scope: Scope = Scope(True), **kw) -> list:
        return [c.source for c in similar.find(self.project, text, scope, **kw)]

    def labels(self, text: str, scope: Scope = Scope(True)) -> list:
        found = similar.find(self.project, text, scope)
        self.assertEqual(len(found), 1, found)
        return found[0].labels


class LabelTests(SimilarCase):
    def test_different_scope(self) -> None:
        self.add("Use npm in `frontend/`", Scope(False, ("frontend/**",)))
        labels = self.labels("use pnpm in `backend/`", Scope(False, ("backend/**",)))
        self.assertIn("different scope", labels)
        self.assertNotIn("same scope", labels)

    def test_same_scope(self) -> None:
        self.add("Use npm in `frontend/`", Scope(False, ("frontend/**",)))
        labels = self.labels("Use pnpm in `frontend/`", Scope(False, ("frontend/src/**",)))
        self.assertIn("same scope", labels)

    def test_global_overlaps_everything(self) -> None:
        self.add("Run tests before commit", Scope(False, (), ("git commit *",)))
        self.assertIn("same scope", self.labels("Run the tests before a commit"))

    def test_opposite(self) -> None:
        self.add("Always run tests before commit")
        labels = self.labels("never run tests before commit")
        self.assertIn("opposite", labels)
        self.assertIn("same scope", labels)

    def test_not_opposite_when_both_negate(self) -> None:
        self.add("Never run tests before commit")
        self.assertNotIn("opposite", self.labels("Don't run tests before commit"))

    def test_different_values(self) -> None:
        self.add("Max line length 80")
        labels = self.labels("max line length 120")
        self.assertIn("different values", labels)
        self.assertNotIn("opposite", labels)

    def test_same_values(self) -> None:
        self.add("Max line length 80")
        self.assertNotIn("different values", self.labels("The max line length is 80"))

    def test_flags_and_paths_are_values(self) -> None:
        self.add("Run `npm ci --omit=dev` in CI")
        self.assertIn("different values", self.labels("Run `npm ci` in CI"))

    def test_unrelated_text_is_not_a_candidate(self) -> None:
        self.add("Use pnpm, not npm")
        self.add("Run `make lint` before committing")
        self.assertEqual(self.sources("Never edit generated files in `dist/`"), [])

    def test_limit_and_order(self) -> None:
        for n in range(8):
            self.add("Keep the line length at %d characters" % (80 + n))
        found = similar.find(self.project, "Keep the line length at 80 characters", Scope(True), limit=3)
        self.assertEqual(len(found), 3)
        scores = [c.score for c in found]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_ignore_skips_ids_case_insensitively(self) -> None:
        r = self.add("Always run tests before commit")
        self.assertEqual(self.sources("never run tests before commit"), [r.id])
        self.assertEqual(self.sources("never run tests before commit", ignore=[r.id.upper()]), [])

    def test_no_memory_and_no_files(self) -> None:
        self.assertEqual(similar.find(self.project, "anything at all here", Scope(True)), [])


class DuplicateTests(SimilarCase):
    def same(self, a: str, b: str, **kw) -> bool:
        return similar.is_duplicate(rule(a, **kw), rule(b, **kw))

    def test_case_spacing_and_punctuation(self) -> None:
        self.assertTrue(self.same("Use pnpm, not npm.", "use  PNPM not npm"))
        self.assertTrue(self.same("Run `npm ci --omit=dev`", "run npm ci --omit=dev!"))
        self.assertTrue(self.same("Lint `src/*.ts` first", "lint src/*.ts first."))

    def test_meaningful_differences(self) -> None:
        pairs = [
            ("Run `make test` before `git push`", "Run `git push` before `make test`"),
            ("Use `npm ci`", "Use `npm ci --omit=dev`"),
            ("Run npm ci --omit=dev", "run npm ci"),
            ("Run `npm test`", "Run `pnpm test`"),
            ("Lint `src/*.ts`", "Lint `src/**/*.ts`"),
            ("lint src/*.ts", "lint src/**/*.ts"),
            ("Run `pytest -x`", "Run `pytest -X`"),
            ("Use npm in `frontend/`", "use pnpm in `backend/`"),
            ("Always run tests before commit", "never run tests before commit"),
            ("Max line length 80", "max line length 120"),
        ]
        for a, b in pairs:
            with self.subTest(a=a, b=b):
                self.assertFalse(self.same(a, b))

    def test_scope_forbid_and_requires_must_match(self) -> None:
        t = "Run make lint before commit"
        base = rule(t, Scope(False, (), ("git commit *",)), requires=("make lint",))
        self.assertTrue(similar.is_duplicate(base, rule(t, Scope(False, (), ("git commit *",)),
                                                         requires=("make lint",))))
        self.assertFalse(similar.is_duplicate(base, rule(t, Scope(False, (), ("git commit *",)))))
        self.assertFalse(similar.is_duplicate(base, rule(t, Scope(False, (), ("git commit -m *",)),
                                                          requires=("make lint",))))
        self.assertFalse(similar.is_duplicate(
            base, rule(t, Scope(False, (), ("git commit *",)), requires=("make lint",),
                       forbid=Scope(False, (), ("git commit *",)))))

    def test_duplicate_of_finds_memory_rules(self) -> None:
        r = self.add("Use pnpm, not npm", Scope(False, (), (), ("install",)))
        self.assertEqual(similar.duplicate_of(self.project, rule("use pnpm not npm.", Scope(False, (), (), ("Install",)))),
                         r.id)
        self.assertIsNone(similar.duplicate_of(self.project, rule("use pnpm not npm", Scope(True))))
        self.assertIsNone(similar.duplicate_of(self.project, rule("use pnpm not npm.", Scope(False, (), (), ("install",))),
                                               ignore=[r.id]))


class InstructionFileTests(SimilarCase):
    def test_claude_md_lines_are_candidates(self) -> None:
        self.write("CLAUDE.md", "# Project\n\nIntro text.\n\n- Always run tests before commit\n")
        found = similar.find(self.project, "never run tests before commit", Scope(True))
        self.assertEqual([c.source for c in found], ["CLAUDE.md:5"])
        self.assertEqual(found[0].text, "Always run tests before commit")
        self.assertIn("opposite", found[0].labels)

    def test_all_instruction_locations(self) -> None:
        line = "- Always run tests before commit\n"
        for rel in ("CLAUDE.md", ".claude/CLAUDE.md", ".claude/rules/testing.md", ".claude/rules/a/b.md",
                    "web/CLAUDE.md"):
            self.write(rel, line)
        self.write("docs/notes.md", line)
        self.assertEqual(sorted(self.sources("never run tests before commit")),
                         [".claude/CLAUDE.md:1", ".claude/rules/a/b.md:1", ".claude/rules/testing.md:1",
                          "CLAUDE.md:1", "web/CLAUDE.md:1"])

    def test_nested_claude_md_is_scoped_to_its_folder(self) -> None:
        self.write("web/CLAUDE.md", "- Use npm for installs here\n")
        found = similar.find(self.project, "Use pnpm for installs here", Scope(False, ("api/**",)))
        self.assertIn("different scope", found[0].labels)
        found = similar.find(self.project, "Use pnpm for installs here", Scope(False, ("web/src/**",)))
        self.assertIn("same scope", found[0].labels)

    def test_code_blocks_and_frontmatter_are_skipped(self) -> None:
        self.write("CLAUDE.md", "```\nAlways run tests before commit\n```\n")
        self.write(".claude/rules/x.md", "---\ndescription: Always run tests before commit\n---\n")
        self.assertEqual(self.sources("never run tests before commit"), [])

    def test_private_files_are_never_read(self) -> None:
        line = "- Always run tests before commit\n"
        self.write("CLAUDE.local.md", line)
        self.write("sub/claude.local.md", line)
        self.write(".claude/rules/CLAUDE.LOCAL.md", line)
        self.write("private/CLAUDE.local.md", line)
        os.symlink(str(self.project / "private" / "CLAUDE.local.md"), str(self.project / "CLAUDE.md"))
        self.assertEqual(self.sources("never run tests before commit"), [])
        self.assertTrue(similar.is_private(self.project, "CLAUDE.md"))
        self.assertTrue(similar.is_private(self.project, "sub/claude.local.md"))

    def test_symlink_outside_the_project_is_private(self) -> None:
        user = self.home / ".claude"
        user.mkdir()
        (user / "CLAUDE.md").write_text("- Always run tests before commit\n", encoding="utf-8")
        os.symlink(str(user / "CLAUDE.md"), str(self.project / "CLAUDE.md"))
        self.assertTrue(similar.is_private(self.project, "CLAUDE.md"))
        self.assertEqual(self.sources("never run tests before commit"), [])

    def test_symlink_inside_the_project_is_read(self) -> None:
        self.write("docs/shared.md", "- Always run tests before commit\n")
        os.symlink("docs/shared.md", str(self.project / "CLAUDE.md"))
        self.assertFalse(similar.is_private(self.project, "CLAUDE.md"))
        self.assertEqual(self.sources("never run tests before commit"), ["CLAUDE.md:1"])

    def test_git_ignored_instruction_files_are_private(self) -> None:
        self.init_repo()
        self.write(".gitignore", "web/CLAUDE.md\n")
        self.write("web/CLAUDE.md", "- Always run tests before commit\n")
        self.write("CLAUDE.md", "- Always run tests before a commit\n")
        self.assertTrue(similar.is_private(self.project, "web/CLAUDE.md"))
        self.assertFalse(similar.is_private(self.project, "CLAUDE.md"))
        self.assertEqual(self.sources("never run tests before commit"), ["CLAUDE.md:1"])

    def test_memory_folder_is_not_an_instruction_file(self) -> None:
        self.write(".claude/project-memory/CLAUDE.md", "- Always run tests before commit\n")
        self.assertEqual(similar.instruction_files(self.project), [])

    def test_invalid_utf8_does_not_crash(self) -> None:
        (self.project / "CLAUDE.md").write_bytes(b"- Always run tests \xff\xfe before commit\n")
        self.assertEqual(self.sources("never run tests before commit"), ["CLAUDE.md:1"])

    def test_instruction_line_and_hash(self) -> None:
        self.write("CLAUDE.md", "# T\n\n-   Always run   tests before commit\n")
        self.assertEqual(similar.instruction_line(self.project, "CLAUDE.md", 3),
                         "-   Always run   tests before commit")
        self.assertIsNone(similar.instruction_line(self.project, "CLAUDE.md", 9))
        self.assertIsNone(similar.instruction_line(self.project, "README.md", 1))
        h = similar.line_hash("-   Always run   tests before commit")
        self.assertEqual(h, similar.line_hash("- Always run tests before commit"))
        self.assertRegex(h, r"\A[0-9a-f]{8}\Z")

    def test_ignore_instruction_line_by_hash(self) -> None:
        self.write("CLAUDE.md", "# T\n\n- Always run tests before commit\n")
        h = similar.line_hash("- Always run tests before commit")
        self.write("CLAUDE.md", "# T\n\nmoved down\n\n- Always run tests before commit\n")
        self.assertEqual(self.sources("never run tests before commit", ignore=["CLAUDE.md:3 #" + h]), [])
        self.assertEqual(self.sources("never run tests before commit", ignore=["CLAUDE.md:3 #00000000"]),
                         ["CLAUDE.md:5"])


class ReviewRegressionTests(SimilarCase):
    def test_rules_frontmatter_paths_scope_the_file(self) -> None:
        self.write(".claude/rules/api.md", '---\npaths:\n  - "api/**"\n---\n- Use npm for installs here\n')
        found = similar.find(self.project, "Use pnpm for installs here", Scope(False, ("web/**",)))
        self.assertIn("different scope", found[0].labels)

    def test_nested_dot_claude_folder_scopes_its_parent(self) -> None:
        self.write("pkg/.claude/CLAUDE.md", "- Use npm for installs here\n")
        found = similar.find(self.project, "Use pnpm for installs here", Scope(False, ("pkg/src/**",)))
        self.assertEqual(found[0].source, "pkg/.claude/CLAUDE.md:1")
        self.assertIn("same scope", found[0].labels)

    def test_frontmatter_brace_globs(self) -> None:
        self.write(".claude/rules/ts.md", '---\npaths: "{src,lib}/**/*.ts"\n---\n- Use npm for installs here\n')
        found = similar.find(self.project, "Use pnpm for installs here", Scope(False, ("src/**",)))
        self.assertIn("same scope", found[0].labels)
        self.write(".claude/rules/ts.md", '---\npaths: ["src/**/*.{ts,tsx}", "lib/**"]\n---\n- Use npm for installs here\n')
        found = similar.find(self.project, "Use pnpm for installs here", Scope(False, ("web/**",)))
        self.assertIn("different scope", found[0].labels)

    def test_unnormalised_path_counts_as_private(self) -> None:
        self.write("CLAUDE.md", "- x y\n")
        self.assertTrue(similar.is_private(self.project, "./CLAUDE.md"))
        self.assertTrue(similar.is_private(self.project, "a/../CLAUDE.md"))
        self.assertFalse(similar.is_private(self.project, "CLAUDE.md"))

    def test_normalize_rel(self) -> None:
        self.assertEqual(similar.normalize_rel("./CLAUDE.md"), "CLAUDE.md")
        self.assertEqual(similar.normalize_rel("a//b/CLAUDE.md"), "a/b/CLAUDE.md")
        for bad in ("../CLAUDE.md", "a/../../CLAUDE.md", "/etc/CLAUDE.md", "~/CLAUDE.md", "", "a/\x00"):
            self.assertIsNone(similar.normalize_rel(bad))


class SecondReviewRegressionTests(SimilarCase):
    def test_symlink_to_history_is_private(self) -> None:
        self.add("Always run tests before commit")
        store.end(self.project, store.load(self.project).rules[0].id, "old", "Ana")
        rules = self.project / ".claude" / "rules"
        rules.mkdir(parents=True)
        os.symlink("../project-memory/history.md", str(rules / "old.md"))
        self.assertTrue(similar.is_private(self.project, ".claude/rules/old.md"))
        self.assertEqual(self.sources("never run tests before commit"), [])

    def test_glob_character_is_not_sentence_punctuation(self) -> None:
        self.assertFalse(similar.is_duplicate(rule("Lint `src/file?`"), rule("Lint `src/file`")))
        self.assertFalse(similar.is_duplicate(rule("Lint src/file?"), rule("Lint src/file")))
        self.assertTrue(similar.is_duplicate(rule("Is it the file?"), rule("is it the file")))

    def test_brace_globs_overlap_only_their_folders(self) -> None:
        braces = Scope(False, ("{src,lib}/**/*.ts",))
        self.assertFalse(similar.scopes_overlap(braces, Scope(False, ("web/**",))))
        self.assertTrue(similar.scopes_overlap(braces, Scope(False, ("lib/a/**",))))
        self.assertTrue(similar.scopes_overlap(braces, Scope(False, ("src/x.ts",))))
        self.assertTrue(similar.scopes_overlap(Scope(False, ("*/{a,b}/**",)), Scope(False, ("web/**",))))


class BraceLimitTests(SimilarCase):
    def test_expansion_never_passes_the_limit(self) -> None:
        many = "{%s}/x/**" % ",".join("d%d" % n for n in range(90))
        self.assertLessEqual(len(similar._expand(many)), similar.MAX_ALTERNATIVES)
        nested = "{a,b,c,d,e,f,g,h}/{a,b,c,d,e,f,g,h}/{a,b,c}/**"
        self.assertLessEqual(len(similar._expand(nested)), similar.MAX_ALTERNATIVES)
        # past the limit the group stays unexpanded, so it overlaps conservatively
        self.assertTrue(similar.scopes_overlap(Scope(False, (many,)), Scope(False, ("web/**",))))
