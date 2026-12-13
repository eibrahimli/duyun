"""T04: the Markdown store."""
from __future__ import annotations

import hashlib
import os
import random
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest import mock

from support import LIB, REPO, ProjectCase

from nsit import env, secrets, store

MEMORY_FIXTURES = REPO / "tests" / "fixtures" / "memory"
NOW = 1797206400.0  # 2026-12-14 UTC


def fake_secret() -> str:
    return "sk-ant-" + "x" * 24


class _Kill(BaseException):
    """Stands in for a killed process: nothing catches it."""


class StoreCase(ProjectCase):
    def setUp(self) -> None:
        super().setUp()
        self.mem = self.project / ".claude" / "project-memory"

    def copy_fixtures(self) -> None:
        self.mem.mkdir(parents=True, exist_ok=True)
        for name in store.FILES:
            shutil.copyfile(str(MEMORY_FIXTURES / name), str(self.mem / name))

    def write(self, name: str, data: bytes) -> None:
        self.mem.mkdir(parents=True, exist_ok=True)
        (self.mem / name).write_bytes(data)

    def read(self, name: str) -> bytes:
        return (self.mem / name).read_bytes()

    def hashes(self) -> dict:
        out = {}
        for name in store.FILES:
            p = self.mem / name
            out[name] = hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None
        return out

    def everything(self) -> bytes:
        """All bytes under the memory folder, state included."""
        out = []
        for dirpath, _dirs, files in os.walk(str(self.mem)):
            for f in files:
                p = os.path.join(dirpath, f)
                if not os.path.islink(p):
                    with open(p, "rb") as fh:
                        out.append(fh.read())
        return b"\n".join(out)

    def tmp_files(self) -> list:
        sd = self.mem / ".state"
        return sorted(p.name for p in sd.iterdir() if p.name.startswith("nsit-tmp-")) if sd.is_dir() else []

    def rule(self, **kw) -> store.Rule:
        base = dict(title="Use make test", why="it sets up the database",
                    scope=store.Scope(False, (), ("make *",), ("test",)), by="Ana", date="2026-12-14")
        base.update(kw)
        return store.Rule(**base)

    def ids(self, memory: store.Memory) -> list:
        return [r.id for r in memory.rules]

    def assertRefused(self, fn, *args, status: str = "refused", **kw) -> store.Refused:
        with self.assertRaises(store.Refused) as cm:
            fn(*args, **kw)
        self.assertEqual(cm.exception.status, status)
        return cm.exception


def derived(title: str, n: int = 6) -> str:
    norm = " ".join(title.split()).casefold()
    return "R-" + hashlib.sha256(norm.encode("utf-8", "surrogateescape")).hexdigest()[:n]


# ---------------------------------------------------------------- loading


class LoadTests(StoreCase):
    def test_fixture_loads_every_field(self) -> None:
        self.copy_fixtures()
        before = self.hashes()
        m = store.load(self.project)
        self.assertTrue(m.writable)
        self.assertEqual(m.notices, [])
        self.assertEqual(self.ids(m), ["R-3f2a9c", derived("Keep the API handlers thin"), "R-0b1c2d", "R-9e8d7c"])
        pnpm = m.rules[0]
        self.assertEqual(pnpm.kind, "permanent")
        self.assertEqual(pnpm.title, "Use pnpm, not npm")
        self.assertEqual(pnpm.why, "the repo uses pnpm-lock.yaml; npm writes a second lockfile")
        self.assertEqual(pnpm.scope, store.Scope(False, (), ("npm *",), ("install", "dependency")))
        self.assertEqual(pnpm.forbid, store.Scope(False, (), ("npm *",), ()))
        self.assertEqual((pnpm.by, pnpm.date, pnpm.commit), ("Jane", "2026-12-13", "1a2b3c4"))
        self.assertEqual(pnpm.refs, ("package.json",))
        self.assertEqual(pnpm.enforce, "remind")
        hand = m.rules[1]
        self.assertEqual(hand.title, "Keep the API handlers thin")
        self.assertEqual(hand.why, "business logic lives in `services/`")
        self.assertEqual(hand.scope.paths, ("api/**",))
        lint = m.rules[2]
        self.assertEqual(lint.why, "CI rejects unlinted code, and reviewers wait for it")
        self.assertEqual(lint.requires, ("make lint",))
        tmp = m.rules[3]
        self.assertEqual(tmp.kind, "temporary")
        self.assertEqual(tmp.until, "merged `redesign` -> `main` (main at 9f8e7d6)")
        self.assertEqual((tmp.by, tmp.date, tmp.commit), ("Sam", "2026-12-10", None))
        self.assertEqual(self.hashes(), before)
        self.assertFalse((self.mem / ".state").exists())

    def test_derived_id_is_stable_and_never_written_by_load(self) -> None:
        self.copy_fixtures()
        before = self.hashes()
        first = self.ids(store.load(self.project))
        self.assertEqual(self.ids(store.load(self.project)), first)
        self.assertEqual(self.hashes(), before)

    def test_derived_id_that_collides_takes_more_characters(self) -> None:
        title = "Keep the API handlers thin"
        self.write("history.md", ("## %s: something else\n- ended: 2026-01-01\n" % derived(title)).encode())
        self.write("permanent.md", ("## %s\n- why: x\n" % title).encode())
        m = store.load(self.project)
        self.assertEqual(self.ids(m), [derived(title, 7)])
        self.assertEqual(m.notices, [])

    def test_missing_memory_folder(self) -> None:
        m = store.load(self.project)
        self.assertEqual((m.rules, m.writable, m.notices), ([], True, []))
        self.assertFalse((self.project / ".claude").exists())

    def test_missing_fields_get_defaults(self) -> None:
        self.write("permanent.md", b"## R-aaaaaa: Bare rule\n\n## Not a rule\nplain text\n")
        m = store.load(self.project)
        self.assertEqual(len(m.rules), 1)
        r = m.rules[0]
        self.assertEqual((r.id, r.title, r.why, r.enforce), ("R-aaaaaa", "Bare rule", "", "remind"))
        self.assertTrue(r.scope.is_global)
        self.assertEqual((r.forbid, r.requires, r.refs, r.distinct), (store.Scope(), (), (), ()))
        self.assertIsNone(r.until)

    def test_crlf_loads(self) -> None:
        self.copy_fixtures()
        for name in store.FILES:
            self.write(name, self.read(name).replace(b"\n", b"\r\n"))
        m = store.load(self.project)
        self.assertEqual(len(m.rules), 4)
        self.assertEqual(m.rules[0].why, "the repo uses pnpm-lock.yaml; npm writes a second lockfile")
        self.assertEqual(m.rules[2].why, "CI rejects unlinted code, and reviewers wait for it")

    def test_invalid_utf8_loads(self) -> None:
        self.copy_fixtures()
        self.write("permanent.md", self.read("permanent.md").replace(b"second lockfile", b"second \xff\xfe lockfile"))
        m = store.load(self.project)
        self.assertEqual(len(m.rules), 4)
        self.assertIn("second", m.rules[0].why)

    def test_duplicate_ids_load_with_notice_and_operations_are_refused(self) -> None:
        self.copy_fixtures()
        block = b"\n## R-3f2a9c: Use pnpm, a copy from a merge\n- why: merged twice\n"
        self.write("temporary.md", self.read("temporary.md") + block)
        m = store.load(self.project)
        self.assertEqual(self.ids(m).count("R-3f2a9c"), 2)
        self.assertEqual(len(m.notices), 1)
        self.assertIn("R-3f2a9c", m.notices[0])
        self.assertTrue(m.writable)
        before = self.hashes()
        self.assertRefused(store.end, self.project, "R-3f2a9c", "done", "Ana")
        self.assertRefused(store.set_field, self.project, "R-3f2a9c", "enforce", "block")
        self.assertRefused(store.replace, self.project, "R-3f2a9c", self.rule())
        self.assertEqual(self.hashes(), before)
        store.set_field(self.project, "R-0b1c2d", "enforce", "block")  # other rules still work

    def test_active_id_also_in_history_is_a_duplicate(self) -> None:
        self.copy_fixtures()
        self.write("permanent.md", self.read("permanent.md") + b"\n## R-111111: Use yarn\n- why: back again\n")
        m = store.load(self.project)
        self.assertEqual(len(m.notices), 1)
        self.assertIn("R-111111", m.notices[0])
        self.assertRefused(store.end, self.project, "R-111111", "done", "Ana")

    def test_conflict_markers_make_memory_read_only(self) -> None:
        self.copy_fixtures()
        conflicted = b"<<<<<<< HEAD\n## R-222222: Ours\n- why: a\n=======\n## R-333333: Theirs\n- why: b\n>>>>>>> topic\n"
        self.write("temporary.md", self.read("temporary.md") + b"\n" + conflicted)
        m = store.load(self.project)
        self.assertFalse(m.writable)
        self.assertTrue(any("conflict" in n and "temporary.md" in n for n in m.notices))
        before = self.hashes()
        err = self.assertRefused(store.add, self.project, self.rule())
        self.assertIn("conflict", err.notice)
        self.assertRefused(store.end, self.project, "R-3f2a9c", "done", "Ana")
        self.assertRefused(store.set_field, self.project, "R-3f2a9c", "enforce", "block")
        self.assertEqual(self.hashes(), before)

    def test_symlinked_memory_file_is_neither_read_nor_written(self) -> None:
        self.copy_fixtures()
        outside = self.tmp / "outside.md"
        outside.write_bytes(b"## R-444444: Outside\n- why: not ours\n")
        os.unlink(str(self.mem / "permanent.md"))
        os.symlink(str(outside), str(self.mem / "permanent.md"))
        m = store.load(self.project)
        self.assertNotIn("R-444444", self.ids(m))
        self.assertFalse(m.writable)
        self.assertTrue(any("permanent.md" in n for n in m.notices))
        for call in (lambda: store.add(self.project, self.rule()),
                     lambda: store.end(self.project, "R-9e8d7c", "done", "Ana")):
            with self.assertRaises(store.Refused):
                call()
        self.assertEqual(outside.read_bytes(), b"## R-444444: Outside\n- why: not ours\n")
        self.assertTrue(os.path.islink(str(self.mem / "permanent.md")))

    def test_symlinked_memory_folder_is_off(self) -> None:
        real = self.tmp / "elsewhere"
        real.mkdir()
        (real / "permanent.md").write_bytes(b"## R-555555: Elsewhere\n")
        (self.project / ".claude").mkdir()
        os.symlink(str(real), str(self.mem))
        m = store.load(self.project)
        self.assertEqual((m.rules, m.writable), ([], False))
        self.assertEqual(len(m.notices), 1)
        self.assertRefused(store.add, self.project, self.rule())
        self.assertEqual(sorted(os.listdir(str(real))), ["permanent.md"])


class HandEditTests(StoreCase):
    """Formatting a person or a Markdown formatter may produce (RF1)."""

    def test_blank_line_after_the_heading_keeps_the_fields(self) -> None:
        self.write("permanent.md", b"## R-aaaaaa: Use pnpm\n\n- why: lockfile\n- forbid: commands `npm *`\n"
                                   b"- enforce: block\n\nAfter the rule.\n")
        r = store.load(self.project).rules[0]
        self.assertEqual((r.why, r.forbid.commands, r.enforce), ("lockfile", ("npm *",), "block"))
        store.end(self.project, "R-aaaaaa", "done", "Ana", now=NOW)
        self.assertEqual(self.read("permanent.md"), b"After the rule.\n")
        self.assertIn(b"- enforce: block\n- ended:", self.read("history.md"))

    def test_blank_line_after_a_hand_written_heading(self) -> None:
        self.write("permanent.md", b"## Keep handlers thin\n\n- why: logic in services\n")
        self.assertEqual([r.why for r in store.load(self.project).rules], ["logic in services"])

    def test_wrapped_line_without_indent(self) -> None:
        self.write("permanent.md", b"## R-aaaaaa: Use pnpm\n- why: long text\ncontinues here\n"
                                   b"- scope: commands `npm *`\n\nTail.\n")
        r = store.load(self.project).rules[0]
        self.assertEqual((r.why, r.scope.commands), ("long text continues here", ("npm *",)))
        store.end(self.project, "R-aaaaaa", "done", "Ana", now=NOW)
        self.assertEqual(self.read("permanent.md"), b"Tail.\n")

    def test_a_plain_list_after_a_blank_line_is_not_part_of_the_rule(self) -> None:
        self.write("permanent.md", b"## R-aaaaaa: Use pnpm\n- why: lockfile\n\n- a note of mine\n")
        store.end(self.project, "R-aaaaaa", "done", "Ana", now=NOW)
        self.assertEqual(self.read("permanent.md"), b"- a note of mine\n")

    def test_fence_inside_a_block_hides_its_headings(self) -> None:
        self.write("permanent.md", b"## R-aaaaaa: Use pnpm\n- why: see\n  ```\n## R-bbbbbb: example\n"
                                   b"- why: in the fence\n  ```\n")
        self.assertEqual(self.ids(store.load(self.project)), ["R-aaaaaa"])

    def test_ids_differing_only_in_case_are_duplicates(self) -> None:
        self.write("permanent.md", b"## R-ABCDEF: One\n- why: a\n\n## R-abcdef: Two\n- why: b\n")
        m = store.load(self.project)
        self.assertEqual(len(m.notices), 1)
        self.assertRefused(store.end, self.project, "R-abcdef", "done", "Ana")

    def test_a_note_with_only_a_by_line_is_not_a_rule(self) -> None:
        self.write("permanent.md", b"## Release notes\n- by: Friday we ship\n")
        self.assertEqual(store.load(self.project).rules, [])

    def test_crlf_rule_ended_into_lf_history(self) -> None:
        self.copy_fixtures()
        crlf = self.read("permanent.md").replace(b"\n", b"\r\n")
        self.write("permanent.md", crlf)
        hist = self.read("history.md")
        store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        tail = self.read("history.md")[len(hist):]
        self.assertNotIn(b"\r", tail)
        self.assertIn(b"## R-3f2a9c: Use pnpm, not npm\n- why:", tail)
        start = crlf.index(b"## R-3f2a9c")
        self.assertEqual(self.read("permanent.md"), crlf[:start] + crlf[crlf.index(b"##   Keep"):])

    def test_rule_after_an_unclosed_fence_survives_reload(self) -> None:
        self.write("permanent.md", b"# Permanent rules\n\nAn example someone never closed:\n```\nnpm install\n")
        saved = store.add(self.project, self.rule())
        self.assertEqual(self.ids(store.load(self.project)), [saved.id])
        self.assertIn(saved.id, self.ids(store.load(self.project)))
        self.assertTrue(self.read("permanent.md").startswith(b"# Permanent rules\n\nAn example someone never closed"))

    def test_hand_rule_after_an_unclosed_fence_loads(self) -> None:
        self.write("permanent.md", b"~~~\nstray\n\n## R-aaaaaa: Still a rule\n- why: x\n")
        self.assertEqual(self.ids(store.load(self.project)), ["R-aaaaaa"])

    def test_closed_fence_still_hides_headings(self) -> None:
        self.write("permanent.md", b"```\n## R-aaaaaa: example\n- why: x\n```\n\n## R-bbbbbb: Real\n- why: y\n")
        self.assertEqual(self.ids(store.load(self.project)), ["R-bbbbbb"])

    def test_rule_ids_are_checked(self) -> None:
        self.copy_fixtures()
        for bad in ("not an id", "R-3f2a9c\nleak", ""):
            with self.assertRaises(ValueError):
                store.end(self.project, bad, "done", "Ana")


# ---------------------------------------------------------------- writing


class WriteTests(StoreCase):
    def test_add_appends_one_block_and_round_trips(self) -> None:
        self.copy_fixtures()
        before = self.read("permanent.md")
        awkward = self.rule(
            title="# Use `pnpm`\nnot npm", why="line one\nline two with `` ` `` and ; and ,",
            scope=store.Scope(False, ("src/a, b/*.ts", "web/`x`/**"), ("npm *", "echo `a`; b"), ("install", "two words", "a,b")),
            forbid=store.Scope(False, ("lock/*.json",), ("npm install*",), ()),
            requires=("make lint",), refs=("package.json",), distinct=("R-0b1c2d",),
            source="CLAUDE.md:12 #abcdef12", commit="9f8e7d6", enforce="advisory")
        saved = store.add(self.project, awkward)
        self.assertRegex(saved.id, r"\AR-[0-9a-f]{6}\Z")
        self.assertEqual(saved.kind, "permanent")
        after = self.read("permanent.md")
        self.assertTrue(after.startswith(before))
        tail = after[len(before):].decode()
        self.assertTrue(tail.startswith("\n## %s: # Use `pnpm` not npm\n" % saved.id), tail)
        self.assertEqual(sum(1 for line in tail.splitlines() if line.startswith("## ")), 1)
        loaded = [r for r in store.load(self.project).rules if r.id == saved.id]
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0], saved)
        self.assertEqual(saved.title, "# Use `pnpm` not npm")
        self.assertEqual(saved.why, "line one line two with `` ` `` and ; and ,")
        self.assertEqual(saved.scope, awkward.scope)
        self.assertEqual(saved.forbid, awkward.forbid)
        self.assertEqual(self.tmp_files(), [])
        self.assertNotIn("store_pending", env.read_state(self.project))

    def test_add_with_until_goes_to_temporary(self) -> None:
        self.copy_fixtures()
        before = self.hashes()
        saved = store.add(self.project, self.rule(until="date 2027-01-01"))
        self.assertEqual(saved.kind, "temporary")
        self.assertIn(saved.id.encode(), self.read("temporary.md"))
        after = self.hashes()
        self.assertEqual((after["permanent.md"], after["history.md"]), (before["permanent.md"], before["history.md"]))

    def test_add_creates_the_folder_and_file(self) -> None:
        saved = store.add(self.project, self.rule())
        text = self.read("permanent.md").decode()
        self.assertIn("## %s: Use make test\n" % saved.id, text)
        self.assertEqual(self.ids(store.load(self.project)), [saved.id])
        self.assertFalse((self.mem / "history.md").exists())

    def test_add_follows_crlf_and_keeps_the_rest(self) -> None:
        self.copy_fixtures()
        crlf = self.read("permanent.md").replace(b"\n", b"\r\n")[:-2]  # and no final newline
        self.write("permanent.md", crlf)
        saved = store.add(self.project, self.rule())
        after = self.read("permanent.md")
        self.assertTrue(after.startswith(crlf))
        tail = after[len(crlf):]
        self.assertNotIn(b"\n", tail.replace(b"\r\n", b""))
        self.assertIn(saved.id, self.ids(store.load(self.project)))

    def test_set_field_changes_one_line_also_with_invalid_utf8(self) -> None:
        self.copy_fixtures()
        bad = self.read("permanent.md").replace(b"A closing paragraph.", b"A closing \xff paragraph.")
        self.write("permanent.md", bad)
        store.set_field(self.project, "R-3f2a9c", "enforce", "block")
        self.assertEqual(self.read("permanent.md"), bad.replace(b"- enforce: remind", b"- enforce: block"))
        store.set_field(self.project, "R-0b1c2d", "distinct", ["R-3f2a9c"])
        after = self.read("permanent.md")
        self.assertIn(b"- note: added in the retro, unknown keys stay\n- distinct: R-3f2a9c\n", after)
        self.assertEqual(store.load(self.project).rules[0].enforce, "block")

    def test_set_field_on_a_hand_written_rule_keeps_its_heading(self) -> None:
        self.copy_fixtures()
        rid = derived("Keep the API handlers thin")
        before = self.read("permanent.md").decode()
        store.set_field(self.project, rid, "enforce", "block")
        after = self.read("permanent.md").decode()
        self.assertEqual(after, before.replace("  - a hand note, indented\n",
                                               "  - a hand note, indented\n- enforce: block\n"))
        self.assertEqual(self.ids(store.load(self.project))[1], rid)

    def test_set_field_refuses_bad_keys_and_values(self) -> None:
        self.copy_fixtures()
        before = self.hashes()
        for key, value in (("title", "x"), ("id", "R-1"), ("enforce", "sometimes"), ("Bad Key", "x")):
            with self.assertRaises(ValueError):
                store.set_field(self.project, "R-3f2a9c", key, value)
        self.assertRefused(store.set_field, self.project, "R-999999", "enforce", "block")
        self.assertEqual(self.hashes(), before)

    def test_end_moves_the_block_to_history(self) -> None:
        self.copy_fixtures()
        hist, perm = self.read("history.md"), self.read("permanent.md")
        store.end(self.project, "R-3f2a9c", "the team moved to bun", "Jane", evidence="commit 9f8e7d6", now=NOW)
        new_hist = self.read("history.md").decode()
        self.assertTrue(new_hist.encode().startswith(hist))
        self.assertIn("## R-3f2a9c: Use pnpm, not npm\n- why: the repo uses", new_hist)
        self.assertTrue(new_hist.endswith(
            "- ended: 2026-12-14 · by Jane · reason: the team moved to bun · evidence: commit 9f8e7d6\n"))
        start = perm.index(b"## R-3f2a9c")
        end = perm.index(b"##   Keep")
        self.assertEqual(self.read("permanent.md"), perm[:start] + perm[end:])
        m = store.load(self.project)
        self.assertNotIn("R-3f2a9c", self.ids(m))
        self.assertEqual(m.notices, [])
        self.assertRefused(store.end, self.project, "R-3f2a9c", "again", "Jane")

    def test_end_a_hand_written_rule_records_its_id(self) -> None:
        self.copy_fixtures()
        rid = derived("Keep the API handlers thin")
        store.end(self.project, rid, "handlers are gone", "Ana", now=NOW)
        self.assertIn("## %s: Keep the API handlers thin\n" % rid, self.read("history.md").decode())
        self.assertNotIn(rid, self.ids(store.load(self.project)))

    def test_end_without_text(self) -> None:
        self.copy_fixtures()
        hist = self.read("history.md")
        store.end(self.project, "R-9e8d7c", "expired: merged", "nsit", evidence="merge 9f8e7d6", keep_text=False, now=NOW)
        self.assertEqual(self.read("history.md")[len(hist):].decode(),
                         "\n## R-9e8d7c\n- ended: 2026-12-14 · by nsit · reason: expired: merged · evidence: merge 9f8e7d6\n")
        self.assertNotIn(b"R-9e8d7c", self.read("temporary.md"))

    def test_replace_in_place(self) -> None:
        self.copy_fixtures()
        perm = self.read("permanent.md")
        new = store.replace(self.project, "R-3f2a9c", self.rule(title="Use bun, not npm"), now=NOW)
        after = self.read("permanent.md").decode()
        self.assertIn("## %s: Use bun, not npm\n" % new.id, after)
        self.assertLess(after.index(new.id), after.index("Keep the API"))
        self.assertNotIn("R-3f2a9c", after)
        self.assertTrue(after.startswith(perm[:perm.index(b"## R-3f2a9c")].decode()))
        self.assertTrue(self.read("history.md").decode().endswith("reason: replaced by %s\n" % new.id))
        self.assertEqual(self.ids(store.load(self.project)).count(new.id), 1)
        start = perm.index(b"## R-3f2a9c")
        stop = perm.index(b"\n\n", start) + 1
        block = after.encode()[start:after.encode().index(b"\n\n", start) + 1]
        self.assertEqual(after.encode(), perm[:start] + block + perm[stop:])

    def test_replace_into_the_other_file(self) -> None:
        self.copy_fixtures()
        new = store.replace(self.project, "R-3f2a9c", self.rule(until="date 2027-01-01"), now=NOW)
        self.assertEqual(new.kind, "temporary")
        self.assertIn(new.id.encode(), self.read("temporary.md"))
        self.assertNotIn(b"R-3f2a9c", self.read("permanent.md"))
        self.assertIn(b"R-3f2a9c", self.read("history.md"))

    def test_change_between_read_and_write_is_detected_and_retried(self) -> None:
        self.copy_fixtures()
        hand = b"\n## R-666666: Added by hand meanwhile\n- why: someone typed it\n"
        calls = []

        def meddle(stage: str) -> None:
            if stage == "planned" and not calls:
                calls.append(stage)
                with open(str(self.mem / "permanent.md"), "ab") as f:
                    f.write(hand)

        with mock.patch.object(store, "_checkpoint", meddle):
            saved = store.add(self.project, self.rule())
        text = self.read("permanent.md")
        self.assertIn(hand, text)
        self.assertLess(text.index(b"R-666666"), text.index(saved.id.encode()))
        self.assertEqual(calls, ["planned"])

    def test_history_only_grows(self) -> None:
        self.copy_fixtures()
        seen = [self.read("history.md")]
        a = store.add(self.project, self.rule())
        store.set_field(self.project, a.id, "enforce", "block")
        b = store.replace(self.project, a.id, self.rule(title="Use make check"), now=NOW)
        store.end(self.project, b.id, "done", "Ana", now=NOW)
        store.end(self.project, "R-9e8d7c", "merged", "nsit", keep_text=False, now=NOW)
        seen.append(self.read("history.md"))
        self.assertTrue(seen[1].startswith(seen[0]))
        self.assertEqual(seen[1].count(b"\n## R-"), 4)

    def test_forced_collision_draws_another_id(self) -> None:
        self.copy_fixtures()
        first = "R-%06x" % random.Random(5).getrandbits(24)
        gen = random.Random(5)
        gen.getrandbits(24)
        second = "R-%06x" % gen.getrandbits(24)
        store.add(self.project, self.rule(title="placeholder"))  # make sure the file exists
        self.write("temporary.md", self.read("temporary.md") + ("\n## %s: Taken\n- why: x\n" % first).encode())
        with mock.patch.object(store, "_rng", random.Random(5)):
            saved = store.add(self.project, self.rule())
        self.assertEqual(saved.id, second)

    def test_ended_id_is_never_reused(self) -> None:
        self.copy_fixtures()
        with mock.patch.object(store, "_rng", random.Random(9)):
            first = store.add(self.project, self.rule()).id
        store.end(self.project, first, "done", "Ana", now=NOW)
        with mock.patch.object(store, "_rng", random.Random(9)):
            again = store.add(self.project, self.rule(title="Another")).id
        self.assertNotEqual(again, first)

    def test_id_in_state_is_never_reused(self) -> None:
        self.copy_fixtures()
        first = "R-%06x" % random.Random(3).getrandbits(24)
        env.update_state(self.project, lambda s: s.update(count_by_id={first: 1}))
        with mock.patch.object(store, "_rng", random.Random(3)):
            saved = store.add(self.project, self.rule())
        self.assertNotEqual(saved.id, first)


class StateTests(StoreCase):
    STATE = {"head_commit": "9f8e7d6", "count_by_id": {"R-3f2a9c": 2}, "shown_ids": ["R-0b1c2d"]}

    def seed(self) -> None:
        env.update_state(self.project, lambda s: s.update(self.STATE))

    def test_every_write_keeps_the_existing_state(self) -> None:
        self.copy_fixtures()
        self.seed()
        a = store.add(self.project, self.rule())
        self.assertEqual(env.read_state(self.project), self.STATE)
        store.set_field(self.project, a.id, "enforce", "block")
        b = store.replace(self.project, a.id, self.rule(title="Other"), now=NOW)
        store.end(self.project, b.id, "done", "Ana", now=NOW)
        self.assertEqual(env.read_state(self.project), self.STATE)

    def test_recovery_keeps_the_existing_state(self) -> None:
        self.copy_fixtures()
        self.seed()
        with mock.patch.object(store, "_checkpoint", CrashTests.stop("replaced")), self.assertRaises(_Kill):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        store.load(self.project)
        self.assertEqual(env.read_state(self.project), self.STATE)

    def test_a_stopped_recovery_keeps_the_existing_state(self) -> None:
        self.copy_fixtures()
        self.seed()
        with mock.patch.object(store, "_checkpoint", CrashTests.stop("replaced")), self.assertRaises(_Kill):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        self.write("permanent.md", self.read("permanent.md") + b"\nEdited.\n")
        store.load(self.project)
        state = env.read_state(self.project)
        self.assertEqual(state.pop("recovery_stopped_ids"), ["R-3f2a9c"])
        self.assertEqual(state, self.STATE)

    def test_a_retried_write_keeps_the_existing_state(self) -> None:
        self.copy_fixtures()
        self.seed()
        done = []

        def meddle(stage: str) -> None:
            if stage == "recorded" and not done:
                done.append(stage)
                with open(str(self.mem / "history.md"), "ab") as f:
                    f.write(b"\nTyped meanwhile.\n")

        with mock.patch.object(store, "_checkpoint", meddle):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        self.assertEqual(env.read_state(self.project), self.STATE)


class SecretTests(StoreCase):
    def secret_rule_file(self) -> None:
        self.copy_fixtures()
        hand = "\n## R-777777: Deploy with the key\n- why: use %s when deploying\n" % fake_secret()
        self.write("permanent.md", self.read("permanent.md") + hand.encode())

    def assertNoSecretAnywhere(self) -> None:
        for name in ("history.md", "temporary.md"):
            self.assertNotIn(fake_secret().encode(), self.read(name))
        self.assertNotIn(fake_secret().encode(), (self.mem / ".state" / "state.json").read_bytes()
                         if (self.mem / ".state" / "state.json").exists() else b"")

    def test_add_with_a_secret_is_refused_and_changes_nothing(self) -> None:
        self.copy_fixtures()
        before = self.hashes()
        err = self.assertRefused(store.add, self.project, self.rule(why="key is " + fake_secret()), status="secret")
        self.assertIn("Anthropic", err.notice)
        self.assertNotIn(fake_secret(), err.notice)
        self.assertNotIn(fake_secret(), str(err))
        self.assertEqual(self.hashes(), before)
        self.assertEqual(self.tmp_files(), [])

    def test_ending_a_block_with_a_secret_leaves_only_its_id(self) -> None:
        self.secret_rule_file()
        hist = self.read("history.md")
        store.end(self.project, "R-777777", "not needed", "Ana", now=NOW)
        tail = self.read("history.md")[len(hist):].decode()
        self.assertEqual(tail, "\n## R-777777\n- ended: 2026-12-14 · text withheld: "
                               "the secret check found Anthropic or OpenAI API key\n")
        self.assertNotIn(b"R-777777", self.read("permanent.md"))
        self.assertNoSecretAnywhere()

    def test_expiry_with_a_secret_leaves_only_its_id(self) -> None:
        self.copy_fixtures()
        hand = "\n## R-888888: Until merged\n- why: token=%s\n- until: merged `a` -> `main`\n" % fake_secret()
        self.write("temporary.md", self.read("temporary.md") + hand.encode())
        store.end(self.project, "R-888888", "expired", "nsit", evidence="merge 9f8e7d6", now=NOW)
        self.assertIn(b"\n## R-888888\n- ended: 2026-12-14 \xc2\xb7 text withheld", self.read("history.md"))
        self.assertNoSecretAnywhere()
        self.assertNotIn(b"R-888888", self.read("temporary.md"))

    def test_secret_in_the_reason_is_withheld(self) -> None:
        self.copy_fixtures()
        store.end(self.project, "R-9e8d7c", "the key %s leaked" % fake_secret(), "Ana", keep_text=False, now=NOW)
        self.assertIn(b"## R-9e8d7c\n- ended: 2026-12-14 \xc2\xb7 text withheld", self.read("history.md"))
        self.assertNoSecretAnywhere()

    def test_replacing_a_block_with_a_secret_leaves_only_its_id(self) -> None:
        self.secret_rule_file()
        new = store.replace(self.project, "R-777777", self.rule(title="Deploy through CI"), now=NOW)
        self.assertIn(b"\n## R-777777\n- ended: 2026-12-14 \xc2\xb7 text withheld", self.read("history.md"))
        perm = self.read("permanent.md")
        self.assertIn(new.id.encode(), perm)
        self.assertNotIn(fake_secret().encode(), perm)
        self.assertNoSecretAnywhere()

    def test_replacement_with_a_secret_is_refused(self) -> None:
        self.copy_fixtures()
        before = self.hashes()
        self.assertRefused(store.replace, self.project, "R-3f2a9c", self.rule(why=fake_secret()), status="secret")
        self.assertEqual(self.hashes(), before)

    def test_a_failed_check_changes_nothing(self) -> None:
        self.secret_rule_file()
        store.add(self.project, self.rule(title="makes the state folder"))
        before = self.hashes()
        state_before = (self.mem / ".state" / "state.json").read_bytes() \
            if (self.mem / ".state" / "state.json").exists() else None
        with mock.patch.object(secrets, "_env_values", side_effect=RuntimeError("boom")):
            for call in (lambda: store.end(self.project, "R-777777", "x", "Ana"),
                         lambda: store.end(self.project, "R-3f2a9c", "x", "Ana", keep_text=False),
                         lambda: store.replace(self.project, "R-3f2a9c", self.rule(title="New")),
                         lambda: store.add(self.project, self.rule(title="Other")),
                         lambda: store.set_field(self.project, "R-3f2a9c", "enforce", "block")):
                with self.assertRaises(store.Refused) as cm:
                    call()
                self.assertEqual(cm.exception.status, "failed")
                self.assertIn("secret check failed", cm.exception.notice)
        self.assertEqual(self.hashes(), before)
        after_state = (self.mem / ".state" / "state.json").read_bytes() \
            if (self.mem / ".state" / "state.json").exists() else None
        self.assertEqual(after_state, state_before)
        self.assertEqual(self.tmp_files(), [])

    def test_unsafe_state_folder_refuses_writes(self) -> None:
        self.copy_fixtures()
        elsewhere = self.tmp / "state-elsewhere"
        elsewhere.mkdir()
        os.symlink(str(elsewhere), str(self.mem / ".state"))
        before = self.hashes()
        err = self.assertRefused(store.add, self.project, self.rule())
        self.assertIn(".state", err.notice)
        self.assertEqual(self.hashes(), before)
        self.assertEqual(os.listdir(str(elsewhere)), [])


# ---------------------------------------------------------------- interrupted writes


class CrashTests(StoreCase):
    def kill_at(self, stage: str, nth: int = 1):
        seen = {"n": 0}

        def checkpoint(name: str) -> None:
            if name == stage:
                seen["n"] += 1
                if seen["n"] == nth:
                    raise _Kill(stage)

        return mock.patch.object(store, "_checkpoint", checkpoint)

    @staticmethod
    def stop(stage: str, nth: int = 1):
        seen = {"n": 0}

        def checkpoint(name: str) -> None:
            if name == stage:
                seen["n"] += 1
                if seen["n"] == nth:
                    raise _Kill(stage)

        return checkpoint

    def where(self, rid: str) -> list:
        return [name for name in store.FILES if ("## %s" % rid).encode() in self.read(name)]

    def read_meanwhile(self) -> list:
        """A reader that holds the shared lock, so it cannot run recovery itself."""
        sd = self.mem / ".state"
        with env._lock(sd, exclusive=False):
            return self.ids(store.load(self.project))

    def finish(self) -> store.Memory:
        m = store.load(self.project)  # recovery runs here
        self.assertEqual(self.tmp_files(), [])
        self.assertNotIn("store_pending", env.read_state(self.project))
        return m

    def test_end_interrupted_at_every_step(self) -> None:
        for stage, nth, done in (("prepared", 1, False), ("recorded", 1, True), ("replaced", 1, True),
                                 ("replaced", 2, True), ("before_clear", 1, True)):
            with self.subTest(stage=stage, nth=nth):
                shutil.rmtree(str(self.mem), ignore_errors=True)
                self.copy_fixtures()
                with self.kill_at(stage, nth), self.assertRaises(_Kill):
                    store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
                seen = self.read_meanwhile()
                self.assertEqual(seen.count("R-3f2a9c"), 0 if done else 1)
                m = self.finish()
                self.assertEqual(m.notices, [])
                self.assertEqual(self.where("R-3f2a9c"), ["history.md"] if done else ["permanent.md"])
                self.assertEqual(len(m.rules), 3 if done else 4)

    def test_three_file_replace_interrupted_between_replacements(self) -> None:
        for nth in (1, 2, 3):
            with self.subTest(nth=nth):
                shutil.rmtree(str(self.mem), ignore_errors=True)
                self.copy_fixtures()
                with self.kill_at("replaced", nth), mock.patch.object(store, "_rng", random.Random(1)), \
                        self.assertRaises(_Kill):
                    store.replace(self.project, "R-3f2a9c", self.rule(until="date 2027-01-01"), now=NOW)
                new_id = "R-%06x" % random.Random(1).getrandbits(24)
                seen = self.read_meanwhile()
                self.assertEqual((seen.count("R-3f2a9c"), seen.count(new_id)), (0, 1))
                self.finish()
                self.assertEqual(self.where("R-3f2a9c"), ["history.md"])
                self.assertEqual(self.where(new_id), ["temporary.md"])

    def test_replace_interrupted_at_other_steps(self) -> None:
        for stage, nth, done in (("prepared_file", 1, False), ("prepared_file", 2, False), ("recorded", 1, True),
                                 ("before_clear", 1, True)):
            with self.subTest(stage=stage, nth=nth):
                shutil.rmtree(str(self.mem), ignore_errors=True)
                self.copy_fixtures()
                with self.kill_at(stage, nth), mock.patch.object(store, "_rng", random.Random(1)), \
                        self.assertRaises(_Kill):
                    store.replace(self.project, "R-3f2a9c", self.rule(until="date 2027-01-01"), now=NOW)
                new_id = "R-%06x" % random.Random(1).getrandbits(24)
                seen = self.read_meanwhile()
                self.assertEqual((seen.count("R-3f2a9c"), seen.count(new_id)), (0, 1) if done else (1, 0))
                self.finish()
                self.assertEqual(self.where("R-3f2a9c"), ["history.md"] if done else ["permanent.md"])
                self.assertEqual(self.where(new_id), ["temporary.md"] if done else [])

    def test_retrying_the_same_operation_finishes_the_crashed_one_first(self) -> None:
        self.copy_fixtures()
        with self.kill_at("replaced", 1), self.assertRaises(_Kill):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        err = self.assertRefused(store.end, self.project, "R-3f2a9c", "done", "Ana")
        self.assertIn("already ended", err.notice)
        self.assertEqual(self.where("R-3f2a9c"), ["history.md"])
        self.assertEqual(self.tmp_files(), [])

    def test_a_write_under_a_held_lock_never_overwrites_a_pending_record(self) -> None:
        self.copy_fixtures()
        with self.kill_at("replaced", 1), self.assertRaises(_Kill):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        before = self.hashes()
        with env._lock(self.mem / ".state", exclusive=True):
            self.assertRefused(store.add, self.project, self.rule())
        self.assertEqual(self.hashes(), before)
        self.finish()
        self.assertEqual(self.where("R-3f2a9c"), ["history.md"])

    def test_hand_edit_after_the_lock_is_taken_retries(self) -> None:
        self.copy_fixtures()
        edit = b"\nTyped while nsit held the lock.\n"
        done = []

        def meddle(stage: str) -> None:
            if stage == "recorded" and not done:
                done.append(stage)
                with open(str(self.mem / "history.md"), "ab") as f:
                    f.write(edit)

        with mock.patch.object(store, "_checkpoint", meddle):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        hist = self.read("history.md")
        self.assertIn(edit, hist)
        self.assertLess(hist.index(edit), hist.index(b"## R-3f2a9c"))
        self.assertEqual(self.where("R-3f2a9c"), ["history.md"])
        self.finish()

    def test_hand_edit_between_replacements_leaves_it_to_recovery(self) -> None:
        self.copy_fixtures()
        edit = b"\nTyped between two replacements.\n"

        def meddle(stage: str) -> None:
            if stage == "replaced":
                with open(str(self.mem / "permanent.md"), "ab") as f:
                    f.write(edit)

        with mock.patch.object(store, "_checkpoint", meddle):
            err = self.assertRefused(store.end, self.project, "R-3f2a9c", "done", "Ana", now=NOW,
                                     status="interrupted")
        self.assertIn("changed while saving", err.notice)
        m = self.finish()
        self.assertTrue(self.read("permanent.md").endswith(edit))
        self.assertTrue(any("interrupted" in n for n in m.notices))

    def test_reader_ignores_a_record_whose_target_a_person_changed(self) -> None:
        self.copy_fixtures()
        with self.kill_at("recorded", 1), self.assertRaises(_Kill):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        self.write("history.md", self.read("history.md") + b"\nEdited.\n")
        self.assertEqual(self.read_meanwhile().count("R-3f2a9c"), 1)

    def test_recovery_never_overwrites_an_edit_made_while_it_runs(self) -> None:
        self.copy_fixtures()
        with self.kill_at("recorded", 1), self.assertRaises(_Kill):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        edit = b"\nTyped while recovery ran.\n"

        def meddle(stage: str) -> None:
            if stage == "recover_replaced":  # history.md done; a person edits permanent.md
                with open(str(self.mem / "permanent.md"), "ab") as f:
                    f.write(edit)

        with mock.patch.object(store, "_checkpoint", meddle):
            m = store.load(self.project)
        self.assertTrue(self.read("permanent.md").endswith(edit))
        self.assertIn(b"## R-3f2a9c", self.read("permanent.md"))
        self.assertTrue(any("R-3f2a9c" in n and "interrupted" in n for n in m.notices))
        self.assertNotIn("store_pending", env.read_state(self.project))
        self.assertEqual(self.tmp_files(), [])

    def test_interrupted_recovery_finishes_next_time(self) -> None:
        self.copy_fixtures()
        with self.kill_at("replaced", 1), self.assertRaises(_Kill):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        with self.kill_at("recover_replaced", 1), self.assertRaises(_Kill):
            store.load(self.project)
        self.finish()
        self.assertEqual(self.where("R-3f2a9c"), ["history.md"])

    def test_hand_edit_before_recovery_stops_it_with_a_notice(self) -> None:
        self.copy_fixtures()
        with self.kill_at("replaced", 1), self.assertRaises(_Kill):
            store.end(self.project, "R-3f2a9c", "done", "Ana", now=NOW)
        edit = b"\nA line typed meanwhile.\n"
        self.write("permanent.md", self.read("permanent.md") + edit)
        m = self.finish()
        self.assertTrue(self.read("permanent.md").endswith(edit))
        self.assertEqual(self.where("R-3f2a9c"), ["permanent.md", "history.md"])
        self.assertTrue(any("R-3f2a9c" in n and "interrupted" in n for n in m.notices))
        self.assertTrue(any("R-3f2a9c" in n and "more than once" in n for n in m.notices))
        self.assertRefused(store.end, self.project, "R-3f2a9c", "done", "Ana")

    def test_recovery_ignores_a_record_pointing_outside(self) -> None:
        self.copy_fixtures()
        outside = self.tmp / "victim.txt"
        outside.write_bytes(b"keep me\n")
        store.add(self.project, self.rule())
        record = {"rule_id": "R-123456", "steps": [{"target_path": "../../../victim.txt", "before_hash": None,
                                                    "after_hash": "sha256:" + "0" * 64,
                                                    "prepared_path": "nsit-tmp-00"}]}
        env.update_state(self.project, lambda s: s.update(store_pending=record))
        (self.mem / ".state" / "nsit-tmp-00").write_bytes(b"evil\n")
        self.finish()
        self.assertEqual(outside.read_bytes(), b"keep me\n")


class ParallelTests(StoreCase):
    def test_two_processes_adding_at_once(self) -> None:
        self.copy_fixtures()
        script = textwrap.dedent("""
            import sys
            sys.path.insert(0, sys.argv[1])
            from nsit import store
            for i in range(8):
                store.add(sys.argv[2], store.Rule(title="rule %s %d" % (sys.argv[3], i), why="w"))
        """)
        procs = [subprocess.Popen([sys.executable, "-I", "-c", script, str(LIB), str(self.project), tag],
                                  stderr=subprocess.PIPE) for tag in ("a", "b")]
        for p in procs:
            _, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err.decode("utf-8", "replace"))
        m = store.load(self.project)
        titles = sorted(r.title for r in m.rules if r.title.startswith("rule "))
        self.assertEqual(titles, sorted("rule %s %d" % (t, i) for t in "ab" for i in range(8)))
        self.assertEqual(len(set(self.ids(m))), len(m.rules))
        self.assertEqual(m.notices, [])
        self.assertEqual(self.tmp_files(), [])
