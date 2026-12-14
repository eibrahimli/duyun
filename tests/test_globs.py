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
        self.assertFalse(globs.match_command("npm *", Part([], None, ".", ())))
        self.assertFalse(globs.match_command("", Part(["npm"], None, ".", ())))
        self.assertFalse(globs.match_command("*", Part(["npm"], None, ".", ())))


class CommandParts(unittest.TestCase):
    def parts(self, cmd: str, cwd: str = ".") -> list:
        parts = globs.command_parts(cmd, cwd)
        self.assertIsNotNone(parts, repr(cmd))
        return parts

    def test_cd_sets_the_folder_and_joiner(self) -> None:
        parts = self.parts("cd web && npm install")
        self.assertEqual(parts[1], Part(["npm", "install"], "&&", "web", (0,)))
        self.assertEqual(parts[0], Part(["cd", "web"], None, ".", ()))

    def test_assignments_before_the_command_are_kept_apart(self) -> None:
        # T12: capture tells `ENV=test make test` from `make test`
        part = globs.command_parts("ENV=test A=1 make test", ".")[0]
        self.assertEqual((part.words, part.env), (["make", "test"], ("ENV=test", "A=1")))
        self.assertEqual(globs.command_parts("make test", ".")[0].env, ())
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

    def test_words_are_unquoted_and_redirects_kept_apart(self) -> None:
        def wr(cmd: str) -> tuple:
            p = self.parts(cmd)[0]
            return p.words, p.redirects
        self.assertEqual(wr("npm test > out.log 2>&1"),
                         (["npm", "test"], ((">", "out.log"), ("2>&", "1"))))
        self.assertEqual(wr("cat >> 'a b' < in"), (["cat"], ((">>", "a b"), ("<", "in"))))
        self.assertEqual(wr("npm >log install"), (["npm", "install"], ((">", "log"),)))
        self.assertEqual(wr("> a A=1 npm 2>b i"), (["npm", "i"], ((">", "a"), ("2>", "b"))))
        self.assertEqual(wr("echo '>' x"), (["echo", ">", "x"], ()))
        self.assertEqual(wr("nsit add <<'EOF'\nbody\nEOF"), (["nsit", "add"], (("<<", "EOF"),)))
        self.assertEqual(wr("cat <<< 'one word' x"), (["cat", "x"], (("<<<", "one word"),)))
        self.assertEqual(self.parts("echo 'a'\"b\"c\\ d \"\"")[0].words, ["echo", "abc d", ""])
        self.assertEqual(self.parts("echo a#b")[0].words, ["echo", "a#b"])
        self.assertEqual(self.parts("echo $'it\\'s'")[0].words, ["echo", "it's"])
        self.assertEqual(Part(["x"], None, ".", ()).redirects, ())

    def test_redirects_never_hide_or_fake_a_match(self) -> None:
        for cmd in ("npm >log install", "npm install >/dev/null 2>&1", "npm 2>err install"):
            self.assertTrue(matches("npm install", cmd), cmd)
        self.assertTrue(matches("cat", "cat <<< 'npm install'"))
        self.assertFalse(matches("npm install*", "cat <<< 'npm install'"))
        self.assertEqual(self.parts("cd web > /dev/null && x")[1].folder, "web")
        for p in ("npm install > log", "cat < in"):
            self.assertIsNotNone(globs.pattern_error("command", p), p)

    def test_group_redirects_reach_the_commands_inside(self) -> None:
        def reds(cmd: str) -> list:
            return [(p.words[0], p.redirects) for p in self.parts(cmd)]
        self.assertEqual(reds("(echo hello) >out"), [("echo", ((">", "out"),))])
        self.assertEqual(reds("{ echo hello; } >>out"), [("echo", ((">>", "out"),))])
        self.assertEqual(reds("{ a > x; b; } 2>err"),
                         [("a", ((">", "x"), ("2>", "err"))), ("b", (("2>", "err"),))])
        self.assertEqual(reds("(a; (b) > in) > out"),
                         [("a", ((">", "out"),)), ("b", ((">", "in"), (">", "out")))])
        self.assertEqual(reds("(echo $(c)) > out"), [("echo", ((">", "out"),)), ("c", ())])
        self.assertEqual(reds("{ cat; } <<EOF\nbody\nEOF"), [("cat", (("<<", "EOF"),))])
        self.assertIsNone(globs.command_parts("(a) b", "."))

    def test_prefixes_are_stripped(self) -> None:
        for cmd in ("A=1 B='x y' npm i", "sudo npm i", "sudo -E -u root npm i", "env -i A=1 npm i",
                    "command npm i", "exec -a x npm i", "time -p npm i", "nohup npm i",
                    "/usr/bin/env npm i", "./node_modules/.bin/npm i", "sudo env A=1 time npm i"):
            self.assertEqual(self.parts(cmd)[0].words, ["npm", "i"], cmd)
        self.assertEqual(self.parts("A=1")[0].words, [])
        self.assertEqual(self.parts("'A=1' x")[0].words, ["A=1", "x"])
        self.assertEqual(self.parts("command -v npm")[0].words, ["command", "-v", "npm"])

    def test_comments_and_continuations(self) -> None:
        self.assertEqual(self.parts("npm test # npm install"), [Part(["npm", "test"], None, ".", ())])
        self.assertEqual(self.parts("# only a comment"), [])
        self.assertEqual(self.parts("npm \\\n  test")[0].words, ["npm", "test"])
        self.assertEqual(self.parts('echo "a\\\nb"')[0].words, ["echo", "ab"])

    def test_heredocs_are_skipped(self) -> None:
        parts = self.parts("cat <<-EOF > f\n\tnpm install\n\tEOF\nnext")
        self.assertEqual([p.words[0] for p in parts], ["cat", "next"])
        parts = self.parts("echo $(cat <<EOF\nnpm install\nEOF\n) && done_it")
        self.assertEqual([p.words[0] for p in parts], ["echo", "done_it", "cat"])
        self.assertEqual(self.parts("cat <<EOF\nEOF")[0][::4], (["cat"], (("<<", "EOF"),)))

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


class ReviewRegressions(ProjectCase):
    """Findings from the T03 review, each reproduced before its fix."""

    def test_deep_parameter_nesting_gives_none(self) -> None:
        self.assertIsNone(globs.command_parts("echo " + "${" * 3000 + "}" * 3000, "."))
        self.assertIsNone(globs.command_parts('echo "' + '${X:-"' * 2000 + '"}' * 2000 + '"', "."))

    def test_long_prefixes_are_linear(self) -> None:
        for unit in ("> a ", "A=1 ", "! "):
            start = time.perf_counter()
            parts = globs.command_parts(unit * 40000 + "npm i", ".")
            self.assertLess(time.perf_counter() - start, 0.5, unit)
            self.assertEqual(parts[0].words[-2:], ["npm", "i"])

    def test_command_globs_do_not_backtrack(self) -> None:
        cases = (("npm install****x", "npm install " + "y" * 100000),
                 ("git commit -m *a*a*a*b", "git commit -m " + "a" * 100000))
        for pattern, cmd in cases:
            start = time.perf_counter()
            self.assertFalse(globs.match_command(pattern, Part(cmd.split(" "), None, ".", ())))
            self.assertLess(time.perf_counter() - start, 0.5, pattern)
        self.assertTrue(matches("git commit -m *a*b", "git commit -m xaxb"))
        self.assertTrue(matches("npm i? *", "npm ix d"))
        self.assertFalse(matches("npm i?", "npm i"))

    def test_substituted_text_is_not_part_of_the_word(self) -> None:
        cmd = "git commit -m \"$(cat <<'EOF'\nwhy we never use --no-verify\nEOF\n)\""
        parts = self.parts_of(cmd)
        self.assertFalse(globs.match_command("git commit *--no-verify*", parts[0]))
        self.assertTrue(globs.match_command("git commit -m *", parts[0]))
        words = [p.words for p in self.parts_of('eval "$(ssh-agent -s)"')]
        self.assertEqual(words, [["eval", globs.SUBSTITUTED], ["ssh-agent", "-s"], [globs.SUBSTITUTED]])
        self.assertEqual([p.words for p in self.parts_of('bash -c "echo $(npm install)"')][1:],
                         [["npm", "install"], ["echo", globs.SUBSTITUTED]])
        self.assertEqual(self.parts_of("cd $(git rev-parse --show-toplevel) && x")[1].folder, None)

    def parts_of(self, cmd: str) -> list:
        parts = globs.command_parts(cmd, ".")
        self.assertIsNotNone(parts, repr(cmd))
        return parts

    def folding(self) -> bool:
        return os.path.exists(str(self.project).upper()) and str(self.project).upper() != str(self.project)

    def test_letter_case_on_a_case_insensitive_disk(self) -> None:
        (self.project / "Src").mkdir()
        (self.project / "Src" / "a.ts").write_text("x", encoding="utf-8")
        if not self.folding():
            self.skipTest("this disk tells letter case apart")
        upper = str(self.project).upper()
        for root in (self.project, upper):
            for p in ("SRC/A.TS", "src/A.ts", upper + "/sRC/new.ts", str(self.project / "Src" / "a.ts")):
                rel = globs.rel_path(root, p)
                self.assertIsNotNone(rel, (root, p))
                for pattern in ("src/*.ts", "Src/**", "SRC/*.TS"):
                    self.assertTrue(globs.match_path(pattern, rel), (pattern, rel))
        self.assertEqual(globs.rel_path(upper, str(self.project)), ".")

    def test_accents_spelled_two_ways_on_a_folding_disk(self) -> None:
        nfd = self.tmp / "cafe\u0301"
        nfd.mkdir()
        if not self.folding() or not os.path.exists(str(self.tmp / "caf\u00e9")):
            self.skipTest("this disk tells spellings apart")
        rel = globs.rel_path(nfd, str(self.tmp / "caf\u00e9" / "d\u00e9j\u00e0" / "a.md"))
        self.assertIsNotNone(rel)
        self.assertTrue(globs.match_path("de\u0301ja\u0300/*.md", rel))

    def test_fold_can_be_chosen(self) -> None:
        self.assertTrue(globs.match_path("src/*.ts", "SRC/A.TS", fold=True))
        self.assertFalse(globs.match_path("src/*.ts", "SRC/A.TS", fold=False))
        self.assertTrue(globs.match_path("caf\u00e9/*.md", "cafe\u0301/a.md", fold=True))
        self.assertFalse(globs.match_path("caf\u00e9/*.md", "cafe\u0301/a.md", fold=False))

    def test_rel_path_is_cheap_in_a_big_folder(self) -> None:
        big = self.project / "big"
        big.mkdir()
        for k in range(3000):
            (big / ("f%d" % k)).touch()
        start = time.perf_counter()
        for _ in range(100):
            globs.rel_path(self.project, "big/F2999")
        self.assertLess((time.perf_counter() - start) / 100, 0.002)

    def test_second_review_parser_cases(self) -> None:
        def folders(cmd: str) -> list:
            return [p.folder for p in self.parts_of(cmd)]
        self.assertEqual(folders("cd web && npm i & npm test"), [".", "web", "."])
        self.assertEqual(folders("cd web || true & npm test"), [".", ".", "."])
        self.assertEqual(folders("cd web; npm i & npm test"), [".", "web", "web"])
        for cmd in ("env --split-string='npm i'", "env -S \"'npm' i\"", "env -S '-i npm i'",
                    "echo $(( $(npm i) + 1 ))", "echo $(( `npm i` ))"):
            self.assertTrue(matches("npm i", cmd), cmd)
        self.assertIsNotNone(globs.pattern_error("command", "npm test # x"))

    def test_background_and_piped_cd_do_not_carry_over(self) -> None:
        def folders(cmd: str) -> list:
            return [p.folder for p in self.parts_of(cmd)]
        self.assertEqual(folders("cd web & npm i"), [".", "."])
        self.assertEqual(folders("{ cd web; } | cat; npm i"), [".", ".", "."])
        self.assertEqual(folders("x | { cd a; y; } && z"), [".", ".", "a", "."])
        self.assertEqual(folders("{ cd a; y; } & z"), [".", "a", "."])

    def test_groups_after_keywords(self) -> None:
        for cmd in ("if true; then { npm install; }; fi", "! { npm install; }", "time (npm install)",
                    "if (npm install); then x; fi", "while { npm install; }; do x; done"):
            self.assertTrue(matches("npm install*", cmd), cmd)

    def test_patterns_that_could_never_match_are_refused(self) -> None:
        for p in ('git commit -m "wip"*', "git commit -m 'wip'", "FOO=1 npm *", "(npm install)",
                  "/usr/bin/", "{ npm", "npm\\ i"):
            self.assertIsNotNone(globs.pattern_error("command", p), p)
        for p in ("**/*.*", "*.*", "**/.*"):
            self.assertIsNotNone(globs.pattern_error("path", p), p)
        for p in ("**/*.md", ".env*", "src/*.*"):
            self.assertIsNone(globs.pattern_error("path", p), p)

    def test_wrapper_option_clusters(self) -> None:
        for cmd in ("sudo -Eu root npm i", "sudo -iu root npm i", "sudo -uroot npm i",
                    "env -S 'npm i'", "env -iS 'npm i'", "bash -O extglob -c 'npm i'",
                    "sudo -- npm i", "exec -cl npm i"):
            self.assertTrue(matches("npm i", cmd), cmd)


class MergeChecks(ProjectCase):
    """Cases checked before merging T03, and the needs field (gating through && chains)."""

    def parts_of(self, cmd: str) -> list:
        parts = globs.command_parts(cmd, ".")
        self.assertIsNotNone(parts, repr(cmd))
        return parts

    def test_or_branch_after_cd_runs_where_cd_failed(self) -> None:
        def folders(cmd: str) -> list:
            return [p.folder for p in self.parts_of(cmd)]
        self.assertEqual(folders("cd web || npm install"), [".", "."])
        self.assertEqual(folders("cd web || exit 1; npm install"), [".", ".", "web"])
        self.assertEqual(folders("cd web && npm i || npm ci"), [".", "web", None])
        self.assertEqual(folders("cd a || cd b; x"), [".", ".", None])

    def test_sudo_that_runs_nothing(self) -> None:
        for cmd in ("sudo -l npm install", "sudo -lU bob npm install", "sudo --list npm install",
                    "sudo -e npm install", "sudo -v"):
            self.assertFalse(matches("npm install*", cmd), cmd)
        self.assertTrue(matches("npm install*", "sudo -E npm install"))

    def test_negation_and_leading_redirects(self) -> None:
        self.assertTrue(matches("make lint", "! make lint"))
        for cmd in ("> log npm install", "2>/dev/null npm install", "&>log npm install",
                    "<in npm install", '>"$LOG" npm install', "A=1 >log npm install"):
            self.assertEqual(self.parts_of(cmd)[0].words, ["npm", "install"], cmd)

    def test_repeated_wildcards_in_path_globs(self) -> None:
        self.assertTrue(globs.match_path("src/***.ts", "src/a.ts", fold=False))
        self.assertFalse(globs.match_path("src/***.ts", "src/a/b.ts", fold=False))
        self.assertTrue(globs.match_path("**/**/*.ts", "a/b/c.ts", fold=False))
        self.assertTrue(globs.match_path("src/**/**/x.ts", "src/x.ts", fold=False))
        self.assertTrue(globs.match_path("a/**b/*.ts", "a/xb/c.ts", fold=False))
        self.assertFalse(globs.match_path("a/**b/*.ts", "a/x/yb/c.ts", fold=False))
        self.assertFalse(globs.match_path("**/*/**/*.ts", "a.ts", fold=False))
        self.assertTrue(globs.match_path("**/*/**/*.ts", "a/b.ts", fold=False))
        deep = "/".join(["d"] * 60) + "/y.ts"
        for pattern, rel in (("*a*a*a*a*a*a*b", "a" * 255), ("x/*a*a*a*a*a*a*a*a*b/**", "x/" + "a" * 255),
                             ("**/" * 20 + "x/*.ts", deep), ("**/d/" * 10 + "z.ts", deep)):
            for fold in (False, True):
                start = time.perf_counter()
                self.assertFalse(globs.match_path(pattern, rel, fold=fold))
                self.assertLess(time.perf_counter() - start, 0.05, pattern)

    def test_needs(self) -> None:
        def needs(cmd: str) -> list:
            return [p.needs for p in self.parts_of(cmd)]
        self.assertEqual(needs("a && b"), [(), (0,)])
        self.assertEqual(needs("a; b"), [(), ()])
        self.assertEqual(needs("a && b && c"), [(), (0,), (0, 1)])
        self.assertEqual(needs("a && b || c"), [(), (0,), ()])
        self.assertEqual(needs("a || b && c"), [(), (), ()])
        self.assertEqual(needs("a && b || c && d"), [(), (0,), (), ()])
        self.assertEqual(needs("a | b && c"), [(), (), (1,)])
        self.assertEqual(needs("a && b | c && d"), [(), (0,), (0,), (0, 2)])
        self.assertEqual(needs("! a && b"), [(), ()])
        self.assertEqual(needs("a & b"), [(), ()])
        self.assertEqual(needs("npm test && (cd web; deploy)"), [(), (0,), (0,)])
        self.assertEqual(needs("npm test && { npm run build && deploy; }"), [(), (0,), (0, 1)])
        self.assertEqual(needs("(a && b) && c"), [(), (0,), (0, 1)])
        self.assertEqual(needs("a && echo $(b && c)"), [(), (0,), (0,), (0, 2)])
        self.assertEqual(needs("a && bash -c 'b && c'"), [(), (0,), (0,), (0, 2)])


    def test_third_review_cases(self) -> None:
        def needs(cmd: str) -> list:
            return [p.needs for p in self.parts_of(cmd)]
        def folders(cmd: str) -> list:
            return [p.folder for p in self.parts_of(cmd)]
        self.assertEqual(needs("! { a; } && b"), [(), ()])
        self.assertEqual(needs("! (a) && b"), [(), ()])
        self.assertEqual(needs("! a | b && c"), [(), (), ()])
        self.assertEqual(needs("{ a && b & } && c"), [(), (0,), ()])
        self.assertEqual(needs("(a &) && c"), [(), ()])
        self.assertEqual(folders("cd sub && make || echo fail"), [".", "sub", None])
        self.assertEqual(folders("{ cd x && a; } || b"), [".", "x", None])
        self.assertEqual(folders("cd x && a || b | c"), [".", "x", None, None])
        self.assertEqual(folders("cd x || b | c"), [".", ".", "."])
        self.assertEqual(folders("cd a || cd b || x"), [".", ".", "."])

class ConditionNeeds(unittest.TestCase):
    """T07: the body of if/while needs its condition; succeeded() gives what exit 0 proves."""

    def needs(self, cmd: str) -> list:
        parts = globs.command_parts(cmd, ".")
        self.assertIsNotNone(parts, repr(cmd))
        return [p.needs for p in parts]

    def test_if_and_while_bodies_need_the_condition(self) -> None:
        self.assertEqual(self.needs("if a; then b; fi"), [(), (0,), ()])
        self.assertEqual(self.needs("if a && b; then c; d; fi"), [(), (0,), (0, 1), (0, 1), ()])
        self.assertEqual(self.needs("if a; then b; else c; fi"), [(), (0,), (), ()])
        self.assertEqual(self.needs("if a; then b; elif c; then d; fi"), [(), (0,), (), (2,), ()])
        self.assertEqual(self.needs("while a; do b; done"), [(), (0,), ()])
        self.assertEqual(self.needs("while a; do b && c; done"), [(), (0,), (0, 1), ()])
        self.assertEqual(self.needs("if a; then { b; c; }; fi"), [(), (0,), (0,), ()])
        self.assertEqual(self.needs("if a; then (b); fi"), [(), (0,), ()])

    def test_what_the_condition_does_not_prove(self) -> None:
        self.assertEqual(self.needs("until a; do b; done"), [(), (), ()])
        self.assertEqual(self.needs("if ! a; then b; fi"), [(), (), ()])
        self.assertEqual(self.needs("if a; b; then c; fi"), [(), (), (1,), ()])
        self.assertEqual(self.needs("fi; then b"), [(), ()])

    def test_outer_chain_and_after_the_statement(self) -> None:
        self.assertEqual(self.needs("x && if a; then b; fi; y"), [(), (0,), (0, 1), (0,), ()])
        self.assertEqual(self.needs("if a; then if b; then c; fi; d; fi"),
                         [(), (0,), (0, 1), (0,), (0,), ()])

    def test_succeeded(self) -> None:
        def ok(cmd: str) -> list:
            found = globs.succeeded(cmd, ".")
            self.assertIsNotNone(found, repr(cmd))
            parts, done = found
            return sorted(" ".join(parts[i].words) for i in done)
        self.assertEqual(ok("make lint && git commit"), ["git commit", "make lint"])
        self.assertEqual(ok("make lint; git commit"), ["git commit"])
        self.assertEqual(ok("make lint || true"), [])
        self.assertEqual(ok("make lint | tee log"), ["tee log"])
        self.assertEqual(ok("if make lint; then git commit; fi"), ["fi"])
        self.assertEqual(ok("make lint &"), [])
        self.assertIsNone(globs.succeeded("echo 'x", "."))

    def test_nothing_is_proven_when_the_shell_may_end_early(self) -> None:
        for cmd in ("[ -f Makefile ] || exit 0; make lint", "cd api || exit 0; make lint",
                    "exec true; make lint", "trap 'exit 0' ERR; make lint", "f() { return 0; }; make lint",
                    "kill -9 $$; make lint", "logout; make lint"):
            found = globs.succeeded(cmd, ".")
            self.assertTrue(found is None or found[1] == frozenset(), cmd)
        self.assertEqual(len(globs.succeeded("make lint && echo exited", ".")[1]), 2)

    def test_exec_as_an_argument_is_not_the_shell_exec(self) -> None:
        self.assertEqual(globs.succeeded("pnpm exec lint", ".")[1], frozenset({0}))
        self.assertEqual(len(globs.succeeded("pnpm exec lint && git commit -m x", ".")[1]), 2)
        self.assertEqual(len(globs.succeeded("docker compose exec web make lint", ".")[1]), 1)
        for cmd in ("VAR=1 exec true; make lint", "make a && exec true; make lint", "(exec true); make lint"):
            self.assertEqual(globs.succeeded(cmd, ".")[1], frozenset(), cmd)


if __name__ == "__main__":
    unittest.main()
