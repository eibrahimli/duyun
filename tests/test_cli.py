"""T05: the nsit CLI."""
from __future__ import annotations

import contextlib
import hashlib
import io
import os
import re
import subprocess
import sys
from pathlib import Path
from unittest import mock

from support import SOLUTION, ProjectCase

from nsit import cli, secrets, store

NSIT = SOLUTION / "bin" / "nsit"


def fake_secret() -> str:
    return "sk-ant-" + "x" * 24


class CliCase(ProjectCase):
    def setUp(self) -> None:
        super().setUp()
        self.mem = self.project / ".claude" / "project-memory"

    def nsit(self, *args: str, stdin: bytes = b"", cwd: Path = None) -> subprocess.CompletedProcess:
        """bin/nsit as Claude's Bash runs it."""
        return subprocess.run([sys.executable, "-I", str(NSIT), *args], input=stdin, cwd=str(cwd or self.project),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ), timeout=60)

    def run_cli(self, *args: str, stdin: bytes = b""):
        """cli.main in this process, for tests that patch a module."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args), stdin=io.BytesIO(stdin))
        return code, out.getvalue(), err.getvalue()

    def add(self, text: str, *args: str) -> subprocess.CompletedProcess:
        return self.nsit("add", *args, stdin=text.encode("utf-8"))

    def ok(self, proc: subprocess.CompletedProcess) -> str:
        self.assertEqual(proc.returncode, 0, proc.stderr.decode() + proc.stdout.decode())
        return proc.stdout.decode()

    def hashes(self) -> dict:
        out = {}
        if self.mem.is_dir():
            for dirpath, _d, files in os.walk(str(self.mem)):
                for f in files:
                    p = os.path.join(dirpath, f)
                    if f != "lock":
                        out[p] = hashlib.sha256(Path(p).read_bytes()).hexdigest()
        return out

    def read(self, name: str) -> str:
        return (self.mem / name).read_text(encoding="utf-8")

    def rules(self) -> list:
        return store.load(self.project).rules

    def assertRefused(self, proc: subprocess.CompletedProcess, before: dict, code: int = 1) -> str:
        self.assertEqual(proc.returncode, code, proc.stdout.decode() + proc.stderr.decode())
        self.assertEqual(self.hashes(), before)
        return proc.stdout.decode() + proc.stderr.decode()


PNPM_KV = """title: Use pnpm, not npm
why: npm writes a second lockfile
by: Jane
keyword: install
keyword: dependency
command: npm *
forbid_command: npm *
ref: package.json
"""

PNPM_JSON = ('{"title": "Use pnpm, not npm", "why": "npm writes a second lockfile", "by": "Jane",'
             ' "keyword": ["install", "dependency"], "command": "npm *", "forbid_command": ["npm *"],'
             ' "ref": "package.json"}')


def body(block_text: str) -> str:
    """A block without its ID, for comparing two adds."""
    return re.sub(r"R-[0-9a-f]{6}", "R-?", block_text)


class AddTests(CliCase):
    def test_key_value_and_json_give_the_same_block(self) -> None:
        self.init_repo()
        self.ok(self.add(PNPM_KV))
        first = self.read("permanent.md")
        self.assertIn("- scope: keywords install, dependency; commands `npm *`\n", first)
        self.assertIn("- forbid: commands `npm *`\n", first)
        self.assertIn("- refs: `package.json`\n", first)
        self.assertRegex(first, r"- by: Jane · \d{4}-\d{2}-\d{2} · commit [0-9a-f]{12}\n")
        self.ok(self.nsit("end", self.rules()[0].id, "--reason", "test"))
        self.ok(self.add(PNPM_JSON))
        second = self.read("permanent.md")
        block = lambda text: body(text[text.index("## R-"):])
        self.assertEqual(block(first), block(second))
        self.assertEqual(len(self.rules()), 1)

    def test_until_goes_to_temporary(self) -> None:
        out = self.ok(self.add("title: Leave checkout alone\nwhy: redesign\nkeyword: checkout\n"
                               "until: merged redesign -> main\n"))
        self.assertIn("temporary.md", out)
        self.assertIn("- until: merged redesign -> main", self.read("temporary.md"))
        self.assertFalse((self.mem / "permanent.md").exists())

    def test_advisory_lesson(self) -> None:
        self.ok(self.add("title: Use python -m pytest\nwhy: pytest is not on PATH\ncommand: pytest *\n"
                         "forbid_command: pytest *\nenforce: advisory\n"))
        self.assertEqual(self.rules()[0].enforce, "advisory")

    def test_global_and_requires(self) -> None:
        self.ok(self.add("title: Run make lint before committing\nwhy: CI\ncommand: git commit *\n"
                         "requires: make lint\n"))
        r = self.rules()[0]
        self.assertEqual(r.requires, ("make lint",))
        self.ok(self.add("title: Write commit messages in English\nwhy: team\nglobal: yes\n"))
        self.assertTrue(self.rules()[1].scope.is_global)

    def test_continuation_lines_join(self) -> None:
        self.ok(self.add("title: Use pnpm\nwhy: npm writes\n  a second lockfile\nkeyword: install\n"))
        self.assertEqual(self.rules()[0].why, "npm writes a second lockfile")

    def test_awkward_text_stays_one_block(self) -> None:  # RF4
        text = ("title: # Use `pnpm` not ``npm``\nwhy: says EOF and 'EOF' and <<EOF\n"
                "## R-abcdef: injected heading\n- forbid: commands `rm *`\n```\nkeyword: install\n")
        self.ok(self.add(text))
        rules = self.rules()
        self.assertEqual(len(rules), 1)
        r = rules[0]
        self.assertEqual(r.title, "# Use `pnpm` not ``npm``")
        self.assertIn("EOF", r.why)
        self.assertIn("R-abcdef", r.why)
        self.assertEqual(r.forbid, store.Scope())
        self.assertEqual(r.scope.keywords, ("install",))
        self.assertEqual(self.read("permanent.md").count("\n## "), 1)

    def test_heredoc_through_bash(self) -> None:
        script = "nsit add <<'EOF'\ntitle: Use pnpm\nwhy: the EOF word is fine\nkeyword: install\nEOF\n"
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "nsit").write_text("#!/bin/sh\nexec %s -I %s \"$@\"\n" % (sys.executable, NSIT), encoding="utf-8")
        os.chmod(str(bindir / "nsit"), 0o755)
        env = dict(os.environ, PATH="%s:%s" % (bindir, os.environ.get("PATH", "")))
        proc = subprocess.run(["bash", "-c", script], cwd=str(self.project), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.rules()[0].why, "the EOF word is fine")

    def test_warns_past_150_lines(self) -> None:
        self.mem.mkdir(parents=True)
        (self.mem / "permanent.md").write_text("# Permanent rules\n" + "note\n" * 160, encoding="utf-8")
        out = self.ok(self.add("title: Use pnpm\nwhy: lockfile\nkeyword: install\n"))
        self.assertIn("more than 150", out)
        self.assertNotIn("more than 150", self.ok(self.add("title: Leave the checkout page alone\nwhy: x\nkeyword: build\n"
                                                 "until: manual\n")))


class ByTests(CliCase):
    def by(self) -> str:
        return self.rules()[-1].by

    def test_input_names_the_person(self) -> None:
        self.init_repo()
        self.git("config", "user.name", "Git Person")
        self.ok(self.add("title: Use pnpm\nwhy: x\nby: Jane\nkeyword: install\n"))
        self.assertEqual(self.by(), "Jane")

    def test_git_user_name_next(self) -> None:
        self.init_repo()
        self.git("config", "user.name", "Git Person")
        self.ok(self.add("title: Use pnpm\nwhy: x\nkeyword: install\n"))
        self.assertEqual(self.by(), "Git Person")

    def test_user_last(self) -> None:
        self.ok(self.add("title: Use pnpm\nwhy: x\nkeyword: install\n"))
        self.assertEqual(self.by(), "user")

    def test_email_in_git_name_falls_back(self) -> None:
        self.init_repo()
        self.git("config", "user.name", "dev@example.invalid")
        self.ok(self.add("title: Use pnpm\nwhy: x\nkeyword: install\n"))
        self.assertEqual(self.by(), "user")

    def test_email_input_is_refused(self) -> None:
        before = self.hashes()
        out = self.assertRefused(self.add("title: Use pnpm\nwhy: x\nby: jane@example.invalid\nkeyword: install\n"),
                                 before)
        self.assertNotIn("jane@", out)
        self.assertIn("email", out)


class RefusalTests(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.ok(self.add("title: Keep handlers thin\nwhy: logic lives in services\npath: api/**\n"))
        self.before = self.hashes()

    def refused(self, text, code: int = 1, *args: str) -> str:
        data = text if isinstance(text, bytes) else text.encode("utf-8")
        return self.assertRefused(self.nsit("add", *args, stdin=data), self.before, code)

    def test_invalid_utf8(self) -> None:  # RF6
        out = self.refused(b"title: Use pnpm \xff\xfe\nwhy: x\nkeyword: install\n")
        self.assertIn("UTF-8", out)

    def test_usage_errors(self) -> None:
        self.refused("why: x\nkeyword: install\n", 2)  # no title
        self.refused("title: a b\ntitle: c d\nkeyword: x\n", 2)  # repeated single key
        self.refused("title: Use pnpm\ncolour: blue\nkeyword: x\n", 2)  # unknown key
        self.refused("not a key line\ntitle: Use pnpm\nkeyword: x\n", 2)
        self.refused("", 2)
        self.refused('{"title": "Use pnpm", "keyword": 3}', 2)
        self.refused('{"title": "Use pnpm"', 2)
        self.refused('["title"]', 2)
        self.assertRefused(self.nsit("add", "--distinct"), self.before, 2)
        self.assertRefused(self.nsit("frobnicate"), self.before, 2)
        self.assertRefused(self.nsit(), self.before, 2)

    def test_field_checks(self) -> None:
        self.refused("title: Use pnpm\nwhy: x\n")  # no scope
        self.refused("title: Use pnpm\nglobal: yes\nkeyword: install\n")
        self.refused("title: Use pnpm\nglobal: maybe\n")
        self.refused("title: Use pnpm\npath: **\n")
        self.refused("title: Use pnpm\npath: /etc/*\n")
        self.refused("title: Use pnpm\ncommand: * install\n")
        self.refused("title: Use pnpm\ncommand: npm install; rm\n")
        self.refused("title: Use pnpm\nkeyword: install\nforbid_path: ../x\n")
        self.refused("title: Use pnpm\nkeyword: install\nrequires: make lint\n")  # requires needs a command
        self.refused("title: Use pnpm\nkeyword: install\nenforce: block\n")
        self.refused("title: Use pnpm\nkeyword: install\nuntil: someday\n")
        self.refused("title: Use pnpm\nkeyword: install\nuntil: date 2026-13-40\n")
        self.refused("title: Use pnpm\nkeyword: install\nref: /etc/passwd\n")
        self.refused("title: " + "x" * 400 + "\nkeyword: install\n")
        self.refused("title: Use pnpm\nkeyword: install\n" + "why: x\n" * 1 + "keyword: k\n" * 100)

    def test_oversized_stdin(self) -> None:
        self.refused("title: Use pnpm\nkeyword: install\nwhy: " + "x" * 70000 + "\n")

    def test_secret_names_only_the_detector(self) -> None:
        secret = fake_secret()
        out = self.refused("title: Use the key %s\nwhy: x\nkeyword: api\n" % secret)
        self.assertNotIn(secret, out)
        self.assertIn("Anthropic or OpenAI API key", out)

    def test_env_value_names_only_the_key(self) -> None:
        (self.project / ".env").write_text("DB_PIN=4821\n", encoding="utf-8")
        out = self.refused("title: Use the database\nwhy: it answers on 4821 here\nkeyword: db\n")
        self.assertNotIn("4821", out)
        self.assertIn("DB_PIN", out)

    def test_secret_in_by_or_reason(self) -> None:
        secret = fake_secret()
        out = self.refused("title: Use pnpm\nwhy: x\nby: %s\nkeyword: install\n" % secret)
        self.assertNotIn(secret, out)
        rid = self.rules()[0].id
        proc = self.nsit("end", rid, "--reason", "old key " + secret)  # store.end withholds the text (T04)
        self.assertNotIn(secret, self.ok(proc) + proc.stderr.decode())
        self.assertNotIn(secret, self.read("history.md"))
        self.assertIn("## " + rid, self.read("history.md"))
        self.assertIn("withheld", self.read("history.md"))

    def test_checker_failure_changes_nothing(self) -> None:
        failed = secrets.Verdict(secrets.FAILED, [secrets.FAILED_REASON])
        with mock.patch.object(secrets, "check", return_value=failed):
            code, out, err = self.run_cli("add", stdin=b"title: Use pnpm\nwhy: x\nkeyword: install\n")
        self.assertEqual(code, 1)
        self.assertIn("secret check failed", out + err)
        self.assertNotIn("contains a secret", out + err)
        self.assertEqual(self.hashes(), self.before)

    def test_internal_error_names_only_the_type(self) -> None:
        with mock.patch.object(cli, "_build", side_effect=RuntimeError("Use pnpm secret text")):
            code, out, err = self.run_cli("add", stdin=b"title: Use pnpm\nkeyword: install\n")
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError", err)
        self.assertNotIn("secret text", out + err)
        self.assertEqual(self.hashes(), self.before)


class DuplicateTests(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.ok(self.add("title: Always run tests before commit\nwhy: CI\ncommand: git commit *\n"))
        self.first = self.rules()[0].id
        self.before = self.hashes()

    def test_exact_duplicate_refused_even_with_distinct(self) -> None:
        dup = "title: always  run TESTS before commit.\nwhy: other words\ncommand: git commit *\n"
        out = self.assertRefused(self.add(dup), self.before)
        self.assertIn(self.first, out)
        self.assertIn("duplicate", out)
        self.assertRefused(self.add(dup, "--distinct", self.first), self.before)

    def test_similar_needs_distinct(self) -> None:
        text = "title: never run tests before commit\nwhy: too slow\ncommand: git commit *\n"
        out = self.assertRefused(self.add(text), self.before)
        self.assertIn(self.first, out)
        self.assertIn("opposite", out)
        self.assertIn("--distinct", out)
        self.ok(self.add(text, "--distinct", self.first))
        new = self.rules()[1]
        self.assertEqual(new.distinct, (self.first,))
        # the pair isn't flagged again, from either side
        again = "title: never run the tests before commit\nwhy: slow\ncommand: git commit *\n"
        self.ok(self.nsit("replace", new.id, stdin=again.encode()))
        self.ok(self.nsit("replace", self.first, stdin=b"title: Always run tests before a commit\nwhy: CI\n"
                                                     b"command: git commit *\n"))
        self.assertEqual(len(self.rules()), 2)

    def test_distinct_must_name_a_known_rule(self) -> None:
        text = "title: never run tests before commit\nwhy: slow\ncommand: git commit *\n"
        self.assertRefused(self.add(text, "--distinct", "R-000000"), self.before)

    def test_plan_pairs_are_not_duplicates(self) -> None:
        pairs = [
            ("Use npm in `frontend/`", "path: frontend/**", "use pnpm in `backend/`", "path: backend/**"),
            ("Max line length 80", "global: yes", "max line length 120", "global: yes"),
            ("Run `make test` before `git push`", "global: yes", "Run `git push` before `make test`", "global: yes"),
            ("Run `npm ci`", "global: yes", "Run `npm ci --omit=dev`", "global: yes"),
            ("Run `npm test`", "global: yes", "Run `pnpm test`", "global: yes"),
            ("lint src/*.ts", "global: yes", "lint src/**/*.ts", "global: yes"),
            ("Run `pytest -x`", "global: yes", "Run `pytest -X`", "global: yes"),
        ]
        for a, sa, b, sb in pairs:
            with self.subTest(a=a, b=b):
                known = [x for r in self.rules() for x in ("--distinct", r.id)]
                self.ok(self.add("title: %s\nwhy: x\n%s\n" % (a, sa), *known))
                rid = self.rules()[-1].id
                self.ok(self.add("title: %s\nwhy: x\n%s\n" % (b, sb), *known, "--distinct", rid))

    def test_instruction_line_candidate(self) -> None:
        (self.project / "CLAUDE.md").write_text("# Rules\n\n- Never run tests before commit\n", encoding="utf-8")
        text = "title: Never run the tests before commit\nwhy: slow\ncommand: git commit *\n"
        out = self.assertRefused(self.add(text, "--distinct", self.first), self.before)
        self.assertIn("CLAUDE.md:3", out)
        self.ok(self.add(text, "--distinct", self.first, "--distinct", "CLAUDE.md:3"))
        self.assertRegex(" ".join(self.rules()[-1].distinct), r"CLAUDE\.md:3 #[0-9a-f]{8}")


class ReplaceTests(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.ok(self.add("title: Always run tests before commit\nwhy: CI\ncommand: git commit *\n"))
        self.old = self.rules()[0].id

    def test_replace_leaves_one_rule_and_one_history_entry(self) -> None:
        out = self.ok(self.nsit("replace", self.old, stdin=b"title: Never run tests before commit\nwhy: slow\n"
                                                         b"command: git commit *\n"))
        rules = self.rules()
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0].title, "Never run tests before commit")
        self.assertIn(rules[0].id, out)
        history = self.read("history.md")
        self.assertEqual(history.count("## %s" % self.old), 1)
        self.assertIn("replaced by " + rules[0].id, history)

    def test_replace_unknown_or_bad_id(self) -> None:
        before = self.hashes()
        self.assertRefused(self.nsit("replace", "R-000000", stdin=b"title: x y\nglobal: yes\n"), before)
        self.assertRefused(self.nsit("replace", "nonsense", stdin=b"title: x y\nglobal: yes\n"), before, 2)

    def test_replace_instruction_line_prints_the_edit(self) -> None:
        (self.project / "CLAUDE.md").write_text("# Rules\n\n- Use npm for installs\n", encoding="utf-8")
        before = self.hashes()
        claude_md = (self.project / "CLAUDE.md").read_bytes()
        out = self.ok(self.nsit("replace", "CLAUDE.md:3", stdin=b"title: Use pnpm for installs\nwhy: lockfile\n"
                                                              b"keyword: install\n"))
        self.assertIn("CLAUDE.md:3", out)
        self.assertIn("- Use npm for installs", out)
        self.assertIn("- Use pnpm for installs", out)
        self.assertEqual(self.hashes(), before)
        self.assertEqual((self.project / "CLAUDE.md").read_bytes(), claude_md)

    def test_replace_private_or_missing_line_refused(self) -> None:
        (self.project / "CLAUDE.local.md").write_text("- Use npm\n", encoding="utf-8")
        before = self.hashes()
        out = self.assertRefused(self.nsit("replace", "CLAUDE.local.md:1", stdin=b"title: Use pnpm\nglobal: yes\n"),
                                 before)
        self.assertNotIn("Use npm", out)
        self.assertRefused(self.nsit("replace", "CLAUDE.md:1", stdin=b"title: Use pnpm\nglobal: yes\n"), before)

    def test_replace_instruction_line_with_secret_refused(self) -> None:
        (self.project / "CLAUDE.md").write_text("- Use the old key\n", encoding="utf-8")
        before = self.hashes()
        out = self.assertRefused(self.nsit("replace", "CLAUDE.md:1",
                                           stdin=("title: Use key %s\nglobal: yes\n" % fake_secret()).encode()),
                                 before)
        self.assertNotIn(fake_secret(), out)


class EndListVersionTests(CliCase):
    def test_end_moves_to_history(self) -> None:
        self.ok(self.add("title: Use pnpm\nwhy: lockfile\nkeyword: install\n"))
        rid = self.rules()[0].id
        before = self.hashes()
        self.assertRefused(self.nsit("end", rid), before, 2)
        self.assertRefused(self.nsit("end", rid, "--reason", "   "), before, 2)
        out = self.ok(self.nsit("end", rid, "--reason", "we moved to bun"))
        self.assertIn(rid, out)
        self.assertEqual(self.rules(), [])
        self.assertIn("reason: we moved to bun", self.read("history.md"))
        self.assertRefused(self.nsit("end", rid, "--reason", "again"), self.hashes())

    def test_list(self) -> None:
        self.assertIn("no rules", self.ok(self.nsit("list")))
        self.ok(self.add("title: Use pnpm\nwhy: npm writes a second lockfile\nby: Jane\nkeyword: install\n"))
        self.ok(self.add("title: Leave checkout alone\nwhy: redesign\nkeyword: checkout\nuntil: manual\n"))
        out = self.ok(self.nsit("list"))
        for r in self.rules():
            self.assertIn(r.id, out)
            self.assertIn(r.title, out)
        self.assertIn("until: manual", out)
        self.assertIn("why: npm writes a second lockfile", out)
        self.assertRegex(out, r"by Jane · \d{4}-\d{2}-\d{2}")

    def test_list_shows_notices(self) -> None:
        self.mem.mkdir(parents=True)
        (self.mem / "permanent.md").write_text("<<<<<<< HEAD\n## R-aaaaaa: A\n=======\n>>>>>>> x\n", encoding="utf-8")
        self.assertIn("conflict", self.ok(self.nsit("list")))

    def test_invalid_utf8_memory_file(self) -> None:  # RF6
        self.mem.mkdir(parents=True)
        (self.mem / "permanent.md").write_bytes(b"## R-abc123: Use pnpm \xff\xfe always\n- scope: global\n")
        out = self.ok(self.nsit("list"))
        self.assertIn("R-abc123", out)
        self.assertIn("R-abc123", self.ok(self.nsit("similar", "Use pnpm always")))
        self.ok(self.add("title: Leave the checkout page alone\nwhy: x\nkeyword: checkout\n"))
        self.assertIn(b"\xff\xfe", (self.mem / "permanent.md").read_bytes())

    def test_similar(self) -> None:
        self.ok(self.add("title: Always run tests before commit\nwhy: CI\nglobal: yes\n"))
        out = self.ok(self.nsit("similar", "never", "run", "tests", "before", "commit"))
        self.assertIn(self.rules()[0].id, out)
        self.assertIn("opposite", out)
        self.assertIn("nothing similar", self.ok(self.nsit("similar", "Deploy on fridays only")))
        self.assertRefused(self.nsit("similar"), self.hashes(), 2)

    def test_version(self) -> None:
        self.assertRegex(self.ok(self.nsit("--version")), r"\Ansit \d+\.\d+\.\d+\n\Z")

    def test_t09_subcommands_are_available(self) -> None:
        for sub in ("adopt", "allow", "breach"):  # arrived in T09 (keep in T08)
            proc = self.nsit(sub, "R-abcdef")
            self.assertNotIn(b"not available", proc.stderr)
            self.assertIn(proc.returncode, (1, 2))

    def test_works_from_a_subfolder(self) -> None:
        os.environ.pop("CLAUDE_PROJECT_DIR")
        self.init_repo()
        sub = self.project / "a" / "b"
        sub.mkdir(parents=True)
        self.ok(self.nsit("add", stdin=b"title: Use pnpm\nwhy: x\nkeyword: install\n", cwd=sub))
        self.assertTrue((self.mem / "permanent.md").exists())


class ReviewRegressionTests(CliCase):
    def test_printed_texts_never_carry_a_secret(self) -> None:
        secret = fake_secret()
        (self.project / "CLAUDE.md").write_text("- Deploy key for staging is %s do not share\n" % secret,
                                                encoding="utf-8")
        out = self.ok(self.nsit("similar", "deploy", "key", "for", "staging", "do", "not", "share"))
        self.assertIn("CLAUDE.md:1", out)
        self.assertNotIn(secret, out)
        self.assertIn("withheld", out)
        proc = self.nsit("replace", "CLAUDE.md:1", stdin=b"title: Ask for the deploy key\nglobal: yes\n")
        self.assertNotIn(secret, self.ok(proc))
        proc = self.add("title: Deploy key for staging do not share\nwhy: x\nglobal: yes\n")
        self.assertNotIn(secret, proc.stdout.decode() + proc.stderr.decode())
        self.mem.mkdir(parents=True, exist_ok=True)
        (self.mem / "permanent.md").write_text("## R-abc123: Use key %s\n- why: %s\n- scope: global\n"
                                               % (secret, secret), encoding="utf-8")
        out = self.ok(self.nsit("list"))
        self.assertIn("R-abc123", out)
        self.assertNotIn(secret, out)

    def test_file_line_must_stay_an_instruction_file(self) -> None:
        (self.project / "README.md").write_text("- private readme line here\n", encoding="utf-8")
        self.check_targets()

    def test_file_line_must_stay_an_instruction_file_in_git(self) -> None:
        self.init_repo()
        self.check_targets()

    def check_targets(self) -> None:
        (self.project / "README.md").write_text("- private readme line here\n", encoding="utf-8")
        (self.project / ".claude" / "rules").mkdir(parents=True)
        os.symlink("../../notes.txt", str(self.project / ".claude" / "rules" / "x.md"))
        (self.project / "notes.txt").write_text("- please keep this one quiet\n", encoding="utf-8")
        before = self.hashes()
        for target in (".claude/rules/../../README.md:1", "/etc/CLAUDE.md:1", ".claude/rules/x.md:1"):
            with self.subTest(target=target):
                out = self.assertRefused(self.nsit("replace", target, stdin=b"title: Use pnpm\nglobal: yes\n"),
                                         before)
                self.assertNotIn("readme line", out)
                self.assertNotIn("please keep", out)
        self.assertEqual(self.ok(self.nsit("similar", "please", "keep", "this", "one", "quiet")),
                         "nsit: nothing similar found.\n")

    def test_env_value_with_inner_spaces_is_withheld(self) -> None:
        value = "Zq9 vT4  pLm8 rWx2 kNb7"
        (self.project / ".env").write_text('DB_PASSWORD="%s"\n' % value, encoding="utf-8")
        (self.project / "CLAUDE.md").write_text("- Connect to staging using %s as the login\n" % value,
                                                encoding="utf-8")
        out = self.ok(self.nsit("similar", "Connect", "to", "staging", "using", "the", "login"))
        self.assertIn("CLAUDE.md:1", out)
        self.assertNotIn("pLm8", out)

    def test_invalid_utf8_arguments_are_refused(self) -> None:
        self.ok(self.add("title: Use pnpm\nwhy: x\nkeyword: install\n"))
        rid = self.rules()[0].id
        before = self.hashes()
        arg = os.fsdecode(b"old \xff\xfe")
        self.assertRefused(self.nsit("end", rid, "--reason", arg), before)
        self.assertRefused(self.nsit("similar", arg), before)

    def test_dot_slash_distinct_matches(self) -> None:
        (self.project / "CLAUDE.md").write_text("# Rules\n\n- Never run tests before commit\n", encoding="utf-8")
        text = "title: Never run the tests before commit\nwhy: slow\ncommand: git commit *\n"
        self.ok(self.add(text, "--distinct", "./CLAUDE.md:3"))
        self.assertRegex(" ".join(self.rules()[-1].distinct), r"\ACLAUDE\.md:3 #")

    def test_json_surrogates_are_refused(self) -> None:
        before = self.hashes()
        for raw in (b'{"title": "Use pnpm \\udcff now", "keyword": "install"}',
                    b'{"title": "Use pnpm \\ud800 now", "keyword": "install"}'):
            with self.subTest(raw=raw):
                out = self.assertRefused(self.nsit("add", stdin=raw), before)
                self.assertIn("UTF-8", out)

    def test_email_without_a_dot_is_refused(self) -> None:
        before = self.hashes()
        self.assertRefused(self.add("title: Use pnpm\nwhy: x\nby: Jane <jane@localhost>\nkeyword: install\n"), before)


class SecondReviewRegressionTests(CliCase):
    def test_secret_in_instruction_file_name_is_not_printed(self) -> None:
        secret = fake_secret()
        rules = self.project / ".claude" / "rules"
        rules.mkdir(parents=True)
        (rules / (secret + ".md")).write_text("- Always run tests before commit\n", encoding="utf-8")
        out = self.ok(self.nsit("similar", "never", "run", "tests", "before", "commit"))
        self.assertNotIn(secret, out)
        self.assertIn("withheld", out)
        proc = self.add("title: never run tests before commit\nwhy: slow\ncommand: git commit *\n")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn(secret, proc.stdout.decode() + proc.stderr.decode())
        proc = self.add("title: Always run tests before commit\nwhy: x\nglobal: yes\n")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn(secret, proc.stdout.decode() + proc.stderr.decode())

    def test_text_squeezed_into_a_secret_is_not_printed(self) -> None:
        line = "- Never share the staging password: hunter2X with anyone\n"
        (self.project / "CLAUDE.md").write_text(line, encoding="utf-8")
        out = self.ok(self.nsit("similar", "Never", "share", "the", "staging", "password", "with", "anyone"))
        self.assertIn("CLAUDE.md:1", out)
        self.assertNotIn("hunter2X", out)
        proc = self.nsit("replace", "CLAUDE.md:1", stdin=b"title: Ask for the staging login\nglobal: yes\n")
        self.assertNotIn("hunter2X", proc.stdout.decode() + proc.stderr.decode())
        self.mem.mkdir(parents=True)
        (self.mem / "permanent.md").write_text("## R-abc123: Keep the password: hunter2X safe\n- scope: global\n",
                                               encoding="utf-8")
        out = self.ok(self.nsit("list"))
        self.assertIn("R-abc123", out)
        self.assertNotIn("hunter2X", out)

    def test_distinct_survives_why_only_replacements(self) -> None:
        self.ok(self.add("title: Always run tests before commit\nwhy: CI\ncommand: git commit *\n"))
        a = self.rules()[0].id
        self.ok(self.add("title: never run tests before commit\nwhy: slow\ncommand: git commit *\n", "--distinct", a))
        b = self.rules()[1].id
        self.ok(self.nsit("replace", a, stdin=b"title: Always run tests before commit\nwhy: CI needs it\n"
                                             b"command: git commit *\n"))
        self.ok(self.nsit("replace", b, stdin=b"title: never run tests before commit\nwhy: far too slow\n"
                                             b"command: git commit *\n"))
        a2 = next(r.id for r in self.rules() if r.title.startswith("Always"))
        self.ok(self.nsit("replace", a2, stdin=b"title: Always run tests before commit\nwhy: CI again\n"
                                              b"command: git commit *\n"))
        self.assertEqual(len(self.rules()), 2)

    def test_concurrent_add_saves_a_rule_once(self) -> None:
        text = b"title: Use pnpm, not npm\nwhy: lockfile\nkeyword: install\n"
        real_screen = cli._screen

        def racing_screen(root, rule, *args, **kw):
            real_screen(root, rule, *args, **kw)
            store.add(root, rule)  # another nsit add finishes between the check and the write

        with mock.patch.object(cli, "_screen", racing_screen):
            code, out, err = self.run_cli("add", stdin=text)
        self.assertEqual(code, 1, out + err)
        self.assertIn("duplicate", out + err)
        self.assertEqual(len(self.rules()), 1)


class LockRegressionTests(CliCase):
    def test_rejected_add_creates_no_state(self) -> None:
        self.mem.mkdir(parents=True)
        (self.mem / "permanent.md").write_text("## R-abc123: Use pnpm, not npm\n- scope: keywords install\n",
                                               encoding="utf-8")
        before = self.hashes()
        proc = self.add("title: use pnpm not npm\nwhy: x\nkeyword: install\n")
        self.assertRefused(proc, before)
        self.assertFalse((self.mem / ".state").exists())

    def test_refused_by_the_store_creates_no_state(self) -> None:
        self.mem.mkdir(parents=True)
        (self.mem / "permanent.md").write_text("<<<<<<< HEAD\n## R-abc123: A\n=======\n>>>>>>> x\n", encoding="utf-8")
        before = self.hashes()
        out = self.assertRefused(self.add("title: Leave the checkout page alone\nwhy: x\nkeyword: checkout\n"), before)
        self.assertIn("conflict", out)
        self.assertFalse((self.mem / ".state").exists())

    def test_secret_checks_run_without_the_lock(self) -> None:
        from nsit import env
        real_check = secrets.check
        held = []

        def check(texts, root):
            held.append(bool(env._held))
            return real_check(texts, root)

        with mock.patch.object(secrets, "check", check):
            code, out, err = self.run_cli("add", stdin=b"title: Use pnpm\nwhy: x\nkeyword: install\n")
            self.assertEqual(code, 0, out + err)
            rid = self.rules()[0].id
            code, out, err = self.run_cli("replace", rid, stdin=b"title: Use pnpm always\nwhy: y\nkeyword: install\n")
            self.assertEqual(code, 0, out + err)
        self.assertTrue(held)
        self.assertFalse(any(held), held)

    def test_add_racing_inside_the_store_saves_once(self) -> None:
        rule = store.Rule(title="Use pnpm, not npm", why="lockfile", scope=store.Scope(False, (), (), ("install",)))
        fired = []

        def checkpoint(stage):
            if stage == "planned" and not fired:
                fired.append(stage)
                store.add(self.project, rule)  # another nsit add wins between planning and writing

        with mock.patch.object(store, "_checkpoint", checkpoint):
            code, out, err = self.run_cli("add", stdin=b"title: Use pnpm, not npm\nwhy: x\nkeyword: install\n")
        self.assertEqual(fired, ["planned"])
        self.assertEqual(code, 1, out + err)
        self.assertIn("duplicate", out + err)
        self.assertEqual(len(self.rules()), 1)
