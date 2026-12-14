"""T10: what git history says about a referenced path that is gone: renamed or deleted
since the line (or rule) was written, also in SHA-256 repositories; candidates only for
uncommitted lines and shallow clones; and the time SessionStart takes on a large repo."""
from __future__ import annotations

import json
import subprocess
import time
import unittest

from support import ProjectCase, fixture, run_hook

from nsit import stale, store


class HistoryCase(ProjectCase):
    sha256 = False

    def setUp(self) -> None:
        super().setUp()
        self.init_repo(sha256=self.sha256)

    def write(self, rel: str, text: str = "x\n") -> None:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit_all(self, msg: str = "work") -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD").strip()

    def findings(self, root=None):
        root = root or self.project
        return {f.ref.name: f for f in stale.check_refs(root, stale.find_refs(root, store.load(root)))}


class CommittedTest(HistoryCase):
    def test_rename_gives_new_path_and_commit(self) -> None:
        self.write("src/utils/date.ts")
        self.write("CLAUDE.md", "- Dates live in `src/utils/date.ts`.\n")
        self.commit_all()
        self.git("mv", "src/utils/date.ts", "src/date.ts")
        self.commit_all("move")
        self.git("mv", "src/date.ts", "src/lib-date.ts")
        moved = self.commit_all("move again")
        f = self.findings()["src/utils/date.ts"]
        self.assertEqual((f.status, f.suggestion, f.commit, f.note), ("renamed", "src/lib-date.ts", moved, None))
        self.assertIn("renamed to `src/lib-date.ts` in %s" % moved[:7], stale.notice(f))
        self.assertEqual(len(f.commit), 64 if self.sha256 else 40)

    def test_line_numbers_match_git_after_odd_line_breaks(self) -> None:
        self.write("src/utils/date.ts")
        self.write("CLAUDE.md", "# Notes\fpage two\n- Odd \u2028 break\r\n- Dates live in `src/utils/date.ts`.\n")
        self.commit_all()
        self.git("mv", "src/utils/date.ts", "src/date.ts")
        moved = self.commit_all("move")
        f = self.findings()["src/utils/date.ts"]
        self.assertEqual((f.ref.source, f.status, f.commit), ("CLAUDE.md:3", "renamed", moved))

    def test_deletion_gives_commit(self) -> None:
        self.write("src/old.ts")
        self.write("CLAUDE.md", "- See `src/old.ts`.\n")
        self.commit_all()
        self.git("rm", "-q", "src/old.ts")
        gone = self.commit_all("drop")
        f = self.findings()["src/old.ts"]
        self.assertEqual((f.status, f.commit), ("deleted", gone))

    def test_rule_ref_starts_from_the_rules_commit(self) -> None:
        self.write("src/a.ts")
        start = self.commit_all()
        rule = ("## R-aaaaaa: Keep a\n- why: w\n- scope: global\n- enforce: remind\n"
                "- by: T · 2026-12-01 · commit %s\n- refs: `src/a.ts`\n" % start[:7])
        self.write(".claude/project-memory/permanent.md", rule)
        self.git("mv", "src/a.ts", "src/b.ts")
        moved = self.commit_all("move")
        f = self.findings()["src/a.ts"]
        self.assertEqual((f.ref.source, f.status, f.suggestion, f.commit), ("R-aaaaaa", "renamed", "src/b.ts", moved))
        self.assertIn("nsit replace R-aaaaaa", stale.notice(f))

    def test_uncommitted_line_gives_candidates_only(self) -> None:
        self.write("src/utils/date.ts")
        self.commit_all()
        (self.project / "src/lib").mkdir()
        self.git("mv", "src/utils/date.ts", "src/lib/date.ts")
        self.commit_all("move")
        self.write("CLAUDE.md", "- Dates live in `src/utils/date.ts`.\n")  # not committed
        f = self.findings()["src/utils/date.ts"]
        self.assertEqual((f.status, f.suggestion, f.commit), ("missing", "src/lib/date.ts", None))


class Sha256Test(CommittedTest):
    sha256 = True


class ShallowTest(HistoryCase):
    def test_shallow_clone_makes_no_history_claim(self) -> None:
        self.write("src/utils/date.ts")
        self.write("CLAUDE.md", "- Dates live in `src/utils/date.ts`.\n")
        self.commit_all()
        (self.project / "src/lib").mkdir()
        self.git("mv", "src/utils/date.ts", "src/lib/date.ts")
        self.commit_all("move")
        clone = self.tmp / "clone"
        self.git("clone", "-q", "--depth", "1", "file://" + str(self.project), str(clone), cwd=self.tmp)
        f = self.findings(clone)["src/utils/date.ts"]
        self.assertEqual((f.status, f.suggestion, f.commit), ("missing", "src/lib/date.ts", None))


class LargeRepoTest(ProjectCase):
    """RF5: 10k files and 5k commits, built with fast-import."""

    def test_session_start_under_one_second(self) -> None:
        self.git("init", "-q", "-b", "main")
        lines = []
        mark = 0

        def blob(text: str) -> int:
            nonlocal mark
            mark += 1
            data = text.encode()
            lines.append(b"blob\nmark :%d\ndata %d\n%s\n" % (mark, len(data), data))
            return mark

        one = blob("x\n")
        claude = blob("- Dates live in `src/utils/date.ts`; run `npm run test:unit`.\n")
        ops = b"".join(b"M 100644 :%d f/%d/%d.txt\n" % (one, i // 100, i) for i in range(10000))
        ops += b"M 100644 :%d CLAUDE.md\nM 100644 :%d src/utils/date.ts\n" % (claude, one)
        lines.append(b"commit refs/heads/main\ncommitter T <t@example.invalid> 1700000000 +0000\n"
                     b"data 4\nbase\n" + ops + b"\n")
        for i in range(1, 5000):
            ops = b"M 100644 :%d f/%d/%d.txt\n" % (blob("v%d\n" % i), i // 100, i)
            if i == 2500:
                ops = b"D src/utils/date.ts\nM 100644 :%d src/lib/date.ts\n" % one
            lines.append(b"commit refs/heads/main\ncommitter T <t@example.invalid> %d +0000\n"
                         b"data 2\nc\n%s\n" % (1700000000 + i, ops))
        subprocess.run(["git", "fast-import", "--quiet"], input=b"".join(lines), cwd=str(self.project), check=True)
        self.git("reset", "-q", "--hard")
        (self.project / "package.json").write_text(json.dumps({"scripts": {"test": "x"}}))
        payload = fixture("session_start_startup.json")
        payload["cwd"] = str(self.project)
        raw = json.dumps(payload).encode()
        started = time.monotonic()
        proc = run_hook("SessionStart", raw)
        took = time.monotonic() - started
        ctx = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("renamed to `src/lib/date.ts`", ctx)
        self.assertIn("`test:unit`", ctx)
        self.assertLess(took, 1.0)


if __name__ == "__main__":
    unittest.main()
