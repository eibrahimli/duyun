"""T03: glob matching, project-relative paths and command parsing in nsit.globs."""
from __future__ import annotations

import os
import time
import unittest

from support import ProjectCase

from nsit import globs
from nsit.globs import Part


def matches(pattern: str, cmd: str, cwd: str = ".") -> bool:
    parts = globs.command_parts(cmd, cwd)
    return bool(parts) and any(globs.match_command(pattern, p) for p in parts)


class PathGlobs(unittest.TestCase):
    def test_star_stays_in_its_folder(self) -> None:
        self.assertTrue(globs.match_path("src/*.ts", "src/a.ts"))
        self.assertFalse(globs.match_path("src/*.ts", "src/a/b.ts"))
        self.assertFalse(globs.match_path("src/*.ts", "lib/src/a.ts"))
        self.assertFalse(globs.match_path("*.md", "docs/a.md"))
        self.assertTrue(globs.match_path("*.md", "a.md"))

    def test_double_star_crosses_folders(self) -> None:
        for rel in ("src/a.ts", "src/a/b.ts", "src/a/b/c.ts"):
            self.assertTrue(globs.match_path("src/**/*.ts", rel), rel)
        self.assertFalse(globs.match_path("src/**/*.ts", "lib/a.ts"))
        self.assertFalse(globs.match_path("src/**/*.ts", "src/a.tsx"))
        self.assertTrue(globs.match_path("**/*.ts", "a.ts"))
        self.assertTrue(globs.match_path("**/*.ts", "x/y/a.ts"))
        self.assertTrue(globs.match_path("**/migrations/*.sql", "db/migrations/1.sql"))
        self.assertTrue(globs.match_path("**/migrations/*.sql", "migrations/1.sql"))

    def test_trailing_double_star_covers_the_folder(self) -> None:
        for pattern in ("web/**", "web/"):
            for rel in ("web", "web/a", "web/a/b.js"):
                self.assertTrue(globs.match_path(pattern, rel), (pattern, rel))
            self.assertFalse(globs.match_path(pattern, "webapp/a"))
            self.assertFalse(globs.match_path(pattern, "x/web/a"))

    def test_question_mark_is_one_character_not_a_slash(self) -> None:
        self.assertTrue(globs.match_path("a?.md", "ab.md"))
        self.assertFalse(globs.match_path("a?.md", "a/.md"))
        self.assertFalse(globs.match_path("a?.md", "abc.md"))

    def test_other_characters_are_literal(self) -> None:
        self.assertTrue(globs.match_path("docs/(old)+[1].md", "docs/(old)+[1].md"))
        self.assertFalse(globs.match_path("docs/(old)+[1].md", "docs/oldd1.md"))
        self.assertFalse(globs.match_path("a.md", "abmd"))

    def test_pattern_spelling_is_normalised(self) -> None:
        self.assertTrue(globs.match_path("./src/*.ts", "src/a.ts"))
        self.assertTrue(globs.match_path("src//*.ts", "src/a.ts"))
        self.assertTrue(globs.match_path("src/*.ts", "./src/a.ts"))

    def test_bad_input_never_matches(self) -> None:
        self.assertFalse(globs.match_path("src/*.ts", None))  # type: ignore[arg-type]
        self.assertFalse(globs.match_path("src/*.ts", ""))
        self.assertFalse(globs.match_path("src/*.ts", "."))
        self.assertFalse(globs.match_path("", "src/a.ts"))
        self.assertTrue(globs.match_path("src/*.ts", "src/\udcff.ts"))


class PatternErrors(unittest.TestCase):
    def test_path_patterns_need_a_fixed_name(self) -> None:
        for p in ("*", "**", "**/*", "*/*", "?", "**/**", "./*", "*/", ""):
            self.assertIsNotNone(globs.pattern_error("path", p), repr(p))
        for p in ("src/*.ts", "src/**/*.ts", "package.json", "**/*.ts", "web/", "*.md"):
            self.assertIsNone(globs.pattern_error("path", p), p)

    def test_path_patterns_stay_in_the_project(self) -> None:
        for p in ("/etc/*.conf", "../other/*.ts", "src/../../x", "~/x.md", "a\nb", "a\x00b"):
            self.assertIsNotNone(globs.pattern_error("path", p), repr(p))

    def test_command_patterns_need_a_fixed_executable(self) -> None:
        for p in ("*", "* install", "np* install", "?pm", "", "   ", "npm i && rm -rf x",
                  "npm i; ls", "npm i | tee", "sudo npm *", "env npm *", "npm $(x)", "a\nb"):
            self.assertIsNotNone(globs.pattern_error("command", p), repr(p))
        for p in ("npm install*", "npm *", "git push --force*", "make deploy", "/usr/bin/npm *"):
            self.assertIsNone(globs.pattern_error("command", p), p)

    def test_messages_do_not_echo_the_pattern(self) -> None:
        msg = globs.pattern_error("path", "/secret-ish/*")
        self.assertNotIn("secret-ish", msg or "")

    def test_unknown_kind_raises(self) -> None:
        with self.assertRaises(ValueError):
            globs.pattern_error("keyword", "x")


class RelPath(ProjectCase):
    """RF2: the same file, spelled differently, gives the same relative path."""

    def setUp(self) -> None:
        super().setUp()
        (self.project / "src" / "sub dir").mkdir(parents=True)
        (self.project / "src" / "a.ts").write_text("x", encoding="utf-8")
        (self.project / "src" / "sub dir" / "b c.ts").write_text("x", encoding="utf-8")
        self.link = self.tmp / "link to project"
        os.symlink(str(self.project), str(self.link))

    def test_spellings_agree(self) -> None:
        spellings = [
            "src/a.ts", "./src/a.ts", "src/./a.ts", "src/sub dir/../a.ts", "src//a.ts",
            str(self.project / "src" / "a.ts"), str(self.link / "src" / "a.ts"),
        ]
        for root in (self.project, self.link, str(self.project) + "/"):
            for s in spellings:
                rel = globs.rel_path(root, s)
                self.assertEqual(rel, "src/a.ts", (root, s))
                self.assertTrue(globs.match_path("src/*.ts", rel))

    def test_spaces_and_new_files(self) -> None:
        self.assertEqual(globs.rel_path(self.link, "src/sub dir/b c.ts"), "src/sub dir/b c.ts")
        self.assertTrue(globs.match_path("src/**/*.ts", "src/sub dir/b c.ts"))
        self.assertEqual(globs.rel_path(self.project, str(self.link / "new" / "f.py")), "new/f.py")

    def test_root_itself(self) -> None:
        self.assertEqual(globs.rel_path(self.project, str(self.link)), ".")
        self.assertEqual(globs.rel_path(self.link, "."), ".")

    def test_outside_is_none(self) -> None:
        outside = self.tmp / "outside"
        outside.mkdir()
        os.symlink(str(outside), str(self.project / "escape"))
        for p in ("../outside/x", str(outside / "x"), "escape/x", "/", "src/../../x",
                  str(self.tmp / "projectx" / "a")):
            self.assertIsNone(globs.rel_path(self.project, p), p)

    def test_odd_input_is_none_or_safe(self) -> None:
        self.assertIsNone(globs.rel_path(self.project, "a\x00b"))
        self.assertIsNone(globs.rel_path(self.project, ""))
        self.assertIsNone(globs.rel_path(self.project, None))  # type: ignore[arg-type]
        self.assertEqual(globs.rel_path(self.project, "src/\udcff.ts"), "src/\udcff.ts")


class CommandMatching(unittest.TestCase):
    def test_finds_the_command_wherever_it_runs(self) -> None:
        for cmd in (
            "npm install", "cd web && npm install", 'echo "$(npm install)"', "echo `npm install`",
            "bash -c 'npm install'", "eval 'npm install'", "(cd web; npm install)",
            "sh -c \"npm install lodash\"", "bash -lc 'npm install'", "{ cd web; npm install; }",
            "x=$(npm install)", 'echo "a `npm install` b"', "diff <(npm install) b",
            "npm test | npm install", "npm test\nnpm install", "false || npm install",
            "npm \\\ninstall", "FOO=1 sudo -u bob env BAR=2 /usr/local/bin/npm install",
            "time npm install", "nohup npm install &", "command npm install", "exec npm install",
            "if true; then npm install; fi", "! npm install", "> log npm install",
            "echo $(echo $(echo $(npm install)))", "cat <<EOF\nx\nEOF\nnpm install",
        ):
            self.assertTrue(matches("npm install*", cmd), repr(cmd))

    def test_ignores_text_that_is_not_run(self) -> None:
        for cmd in (
            'git commit -m "npm install"', "echo '$(npm install)'", "# npm install",
            "echo hi # npm install", "nsit add <<'EOF'\ntitle: npm install\nEOF",
            "cat <<EOF\nnpm install\nEOF", 'cat <<"EOF"\nnpm install\nEOF',
            "cat <<-EOF\n\tnpm install\n\tEOF", "cat << EOF\nnpm install\nEOF\necho done",
            "cat <<< npm install", "echo npm install", "command -v npm install",
            "echo '`npm install`'", "echo \\$(npm install)", "npx install", "npm installer",
            "cat <<A <<B\nnpm install\nA\nnpm install\nB",
        ):
            self.assertFalse(matches("npm install", cmd), repr(cmd))
        self.assertFalse(matches("npm install*", 'git commit -m "npm install"'))

    def test_pattern_forms(self) -> None:
        self.assertTrue(matches("npm *", "npm"))
        self.assertTrue(matches("npm *", "npm ci --force"))
        self.assertFalse(matches("npm *", "npmx ci"))
        self.assertTrue(matches("git push --force*", "git push --force-with-lease origin"))
        self.assertTrue(matches("/usr/bin/npm install*", "npm install"))
        self.assertTrue(matches("make deploy", "make   deploy"))
        self.assertFalse(matches("make deploy", "make deploy-prod"))
        self.assertTrue(matches("rm -rf *", "rm -rf build"))
        self.assertTrue(matches("git commit*", 'git commit -m "two\nlines"'))

    def test_bad_patterns_or_parts_never_match(self) -> None:
        self.assertFalse(globs.match_command("npm *", None))  # type: ignore[arg-type]
        self.assertFalse(globs.match_command("npm *", Part([], None, ".")))
        self.assertFalse(globs.match_command("", Part(["npm"], None, ".")))
        self.assertFalse(globs.match_command("*", Part(["npm"], None, ".")))


class CommandParts(unittest.TestCase):
    def parts(self, cmd: str, cwd: str = ".") -> list:
        parts = globs.command_parts(cmd, cwd)
        self.assertIsNotNone(parts, repr(cmd))
        return parts

    def test_cd_sets_the_folder_and_joiner(self) -> None:
        parts = self.parts("cd web && npm install")
        self.assertEqual(parts[1], Part(["npm", "install"], "&&", "web"))
        self.assertEqual(parts[0], Part(["cd", "web"], None, "."))
        abs_parts = self.parts("cd web && npm install", "/p/root")
        self.assertEqual(abs_parts[1].folder, "/p/root/web")

    def test_joiners(self) -> None:
        parts = self.parts("a || b; c | d && e\nf & g |& h")
        self.assertEqual([p.joiner for p in parts], [None, "||", ";", "|", "&&", ";", ";", "|"])
        self.assertEqual([p.words[0] for p in parts], list("abcdefgh"))
        self.assertEqual([p.joiner for p in self.parts("a &&\n  b")], [None, "&&"])
        self.assertEqual(len(self.parts("a;\n\n;b;")), 2)

    def test_folders_follow_cd_through_chains_and_groups(self) -> None:
        def folders(cmd: str) -> list:
            return [p.folder for p in self.parts(cmd)]
        self.assertEqual(folders("cd a; cd b && x"), [".", "a", "a/b"])
        self.assertEqual(folders("(cd web; npm i); npm t"), [".", "web", "."])
        self.assertEqual(folders("{ cd web; npm i; }; npm t"), [".", "web", "web"])
        self.assertEqual(folders("cd /abs && x"), [".", "/abs"])
        self.assertEqual(folders("cd web/.. && x"), [".", "."])
        self.assertEqual(folders("cd -- 'my dir' && x"), [".", "my dir"])
        self.assertEqual(folders("cd $DIR && x"), [".", None])
        self.assertEqual(folders("cd && x"), [".", None])
        self.assertEqual(folders("cd - && x"), [".", None])
        self.assertEqual(folders("cd ~/x && x"), [".", None])
        self.assertEqual(folders("cd $DIR && cd /abs && x"), [".", None, "/abs"])
        self.assertEqual(folders("cd a | x; y"), [".", ".", "."])
        self.assertEqual(folders("pushd a && x"), [".", "a"])
        self.assertEqual(folders("echo $(cd a; x); y"), [".", ".", ".", "a"])

    def test_group_parts_take_the_group_joiner(self) -> None:
        parts = self.parts("npm test && (cd web; npm i)")
        self.assertEqual([p.joiner for p in parts], [None, "&&", ";"])

    def test_substitutions_come_after_their_command(self) -> None:
        parts = self.parts('a && echo "$(b)"')
        self.assertEqual([(p.words[0], p.joiner) for p in parts], [("a", None), ("echo", "&&"), ("b", None)])

    def test_words_are_unquoted_and_redirects_kept(self) -> None:
        self.assertEqual(self.parts("npm test > out.log 2>&1")[0].words,
                         ["npm", "test", ">", "out.log", "2>&", "1"])
        self.assertEqual(self.parts("cat >> 'a b' < in")[0].words, ["cat", ">>", "a b", "<", "in"])
        self.assertEqual(self.parts("echo 'a'\"b\"c\\ d \"\"")[0].words, ["echo", "abc d", ""])
        self.assertEqual(self.parts("echo a#b")[0].words, ["echo", "a#b"])
        self.assertEqual(self.parts("echo $'it\\'s'")[0].words, ["echo", "it's"])
        self.assertEqual(self.parts("nsit add <<'EOF'\nbody\nEOF")[0].words, ["nsit", "add", "<<", "EOF"])
        self.assertEqual(self.parts("cat <<< 'one word' x")[0].words, ["cat", "<<<", "one word", "x"])

    def test_prefixes_are_stripped(self) -> None:
        for cmd in ("A=1 B='x y' npm i", "sudo npm i", "sudo -E -u root npm i", "env -i A=1 npm i",
                    "command npm i", "exec -a x npm i", "time -p npm i", "nohup npm i",
                    "/usr/bin/env npm i", "./node_modules/.bin/npm i", "sudo env A=1 time npm i"):
            self.assertEqual(self.parts(cmd)[0].words, ["npm", "i"], cmd)
        self.assertEqual(self.parts("A=1")[0].words, [])
        self.assertEqual(self.parts("'A=1' x")[0].words, ["A=1", "x"])
        self.assertEqual(self.parts("command -v npm")[0].words, ["command", "-v", "npm"])

    def test_comments_and_continuations(self) -> None:
        self.assertEqual(self.parts("npm test # npm install"), [Part(["npm", "test"], None, ".")])
        self.assertEqual(self.parts("# only a comment"), [])
        self.assertEqual(self.parts("npm \\\n  test")[0].words, ["npm", "test"])
        self.assertEqual(self.parts('echo "a\\\nb"')[0].words, ["echo", "ab"])

    def test_heredocs_are_skipped(self) -> None:
        parts = self.parts("cat <<-EOF > f\n\tnpm install\n\tEOF\nnext")
        self.assertEqual([p.words[0] for p in parts], ["cat", "next"])
        parts = self.parts("echo $(cat <<EOF\nnpm install\nEOF\n) && done_it")
        self.assertEqual([p.words[0] for p in parts], ["echo", "done_it", "cat"])
        self.assertEqual(self.parts("cat <<EOF\nEOF")[0].words, ["cat", "<<", "EOF"])

    def test_arithmetic_and_parameters_do_not_break_parsing(self) -> None:
        self.assertEqual(self.parts("echo $((1 + (2)))")[0].words, ["echo", "$((1 + (2)))"])
        parts = self.parts('echo "${X:-$(npm i)}" ${Y}')
        self.assertEqual([p.words[0] for p in parts], ["echo", "npm"])

    def test_unparseable_gives_none(self) -> None:
        for cmd in ('echo "abc', "echo 'abc", "cat <<EOF\nabc", "cat <<'EOF'\nabc\nEOFX",
                    "echo $(npm i", "(cd web; npm i", "a &&", "a |", "&& a", "a && && b",
                    "echo `x", "echo )", "f() { x; }", "a=(1 2)", "cat <<", "{ a; ",
                    "echo $(echo $(echo $(echo $(npm i))))",
                    "bash -c 'echo \"unclosed'", "eval 'a &&'", "echo ${X"):
            self.assertIsNone(globs.command_parts(cmd, "."), repr(cmd))

    def test_three_levels_of_nesting(self) -> None:
        cmd = "bash -c \"sh -c 'eval npm\\\\ install'\""
        self.assertTrue(matches("npm install", cmd))
        self.assertIsNone(globs.command_parts("bash -c \"sh -c 'eval \\\"bash -c ls\\\"'\"", "."))

    def test_odd_input_does_not_crash(self) -> None:
        self.assertEqual(self.parts("")[0:], [])
        self.assertEqual(self.parts("echo \udcff")[0].words, ["echo", "\udcff"])
        self.assertIsNone(globs.command_parts(None, "."))  # type: ignore[arg-type]
        self.assertIsNone(globs.command_parts("x" * (globs.MAX_COMMAND + 1), "."))

    def test_large_heredoc_is_fast(self) -> None:
        body = "\n".join("line %d with npm install and $(x) 'quotes" % i for i in range(20000))
        cmd = "nsit add <<'EOF'\n" + body + "\nEOF\nnpm test"
        start = time.perf_counter()
        parts = self.parts(cmd)
        self.assertLess(time.perf_counter() - start, 0.5)
        self.assertEqual([p.words[0] for p in parts], ["nsit", "npm"])


if __name__ == "__main__":
    unittest.main()
