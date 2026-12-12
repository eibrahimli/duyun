"""Tests for the entry model and the Markdown store (plan Task 2, design §4)."""
from __future__ import annotations

import os
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests import LIB
from tests.helpers import TempProject, fake_secret

from project_memory import model, store
from project_memory.model import Entry

DESIGN_EXAMPLE = """\
### Leave `src/pages/checkout/` unchanged until the redesign is released
- id: t-9m4d · kind: decision · lifetime: temporary
- why: the redesign branch rewrites this page; edits here would conflict
- by: J. Doe · 2026-12-08T20:20+01:00 · commit 3f2a91c
- applies: paths `src/pages/checkout/**`
- until: confirm "checkout redesign released" · evidence: merged `redesign-checkout` into `main`
- guard: edit `src/pages/checkout/**` · remind · violations 0
"""

PERMANENT = store.MEMORY_DIR + "/permanent.md"
HISTORY = store.MEMORY_DIR + "/history.md"


def entry(id_: str = "d-7kq2", title: str = "Use pnpm", why: str = "one lockfile", **kw: object) -> Entry:
    fields = dict(id=id_, title=title, kind="decision", lifetime="permanent", why=why,
                  by="J. Doe", at="2026-12-08T20:20+01:00", commit="3f2a91c")
    fields.update(kw)
    return Entry(**fields)  # type: ignore[arg-type]


def full_entry() -> Entry:
    return Entry(
        id="t-ab2c", title="Gözlə: düzəliş — şərt üçün", kind="guard", lifetime="temporary",
        why="Bağlılıq: ü, ş, ə", by="Ayşə Q.", at="2026-12-08T20:20+04:00", commit="3f2a91c",
        applies="paths `src/**`", requires="bash make lint", until="date 2027-01-01",
        guard="bash `npm install`", mode="block", violations=2, source="CLAUDE.md:12",
        verified="bash make test", ended="2026-12-09T10:00+04:00 · merged", replaced_by="d-zz77",
        extra={"owner": "web team", "area": "checkout"},
    )


def run_python(code: str, *args: str, **kw: object) -> "subprocess.Popen[bytes]":
    return subprocess.Popen([sys.executable, "-c", code, LIB, *args], **kw)  # type: ignore[call-overload]


class ModelTest(unittest.TestCase):
    def test_new_id(self) -> None:
        for _ in range(50):
            self.assertRegex(model.new_id("d", set()), r"^d-[a-z2-7]{4}$")
        seq = iter([b"\x00\x00\x00\x00", b"\x00\x00\x00\x00", b"\x01\x01\x01\x01"])
        with mock.patch.object(model.os, "urandom", lambda n: next(seq)):
            self.assertEqual(model.new_id("t", {"t-aaaa"}), "t-bbbb")
        with self.assertRaises(ValueError):
            model.new_id("x", set())

    def test_format_rule(self) -> None:
        self.assertEqual(model.format_rule(entry()),
                         "- Use pnpm — one lockfile (J. Doe, 2026-12-08) [d-7kq2]")

    def test_now_iso(self) -> None:
        plus = datetime(2026, 12, 8, 20, 20, 33, tzinfo=timezone(timedelta(hours=1)))
        minus = datetime(2026, 12, 8, 7, 5, tzinfo=timezone(-timedelta(hours=5, minutes=30)))
        self.assertEqual(model.now_iso(plus), "2026-12-08T20:20+01:00")
        self.assertEqual(model.now_iso(minus), "2026-12-08T07:05-05:30")
        self.assertRegex(model.now_iso(), r"^\d{4}-\d\d-\d\dT\d\d:\d\d[+-]\d\d:\d\d$")


class ParseRenderTest(unittest.TestCase):
    def test_round_trip(self) -> None:
        e = full_entry()
        text = store.render_entries("temporary", [e])
        entries, problems = store.parse_entries(text)
        self.assertEqual(problems, [])
        self.assertEqual(entries, [e])
        self.assertEqual(store.render_entries("temporary", entries), text)

    def test_rendered_layout(self) -> None:
        text = store.render_entries("permanent", [entry(), entry("d-bbbb", "Second")])
        self.assertTrue(text.startswith(
            "# Permanent project rules\n\n<!-- Managed by project-memory. Hand edits are allowed; "
            "run `project-memory check` afterwards. -->\n\n### Use pnpm\n"
            "- id: d-7kq2 · kind: decision · lifetime: permanent\n- why: one lockfile\n"
            "- by: J. Doe · 2026-12-08T20:20+01:00 · commit 3f2a91c\n- applies: project\n\n### Second\n"))
        self.assertTrue(text.endswith("- applies: project\n"))
        self.assertTrue(store.render_entries("history", []).startswith("# Project rule history\n"))
        self.assertTrue(store.render_entries("temporary", []).startswith("# Temporary project rules\n"))

    def test_design_example_parses(self) -> None:
        entries, problems = store.parse_entries(DESIGN_EXAMPLE)
        self.assertEqual(problems, [])
        (e,) = entries
        self.assertEqual(e.id, "t-9m4d")
        self.assertEqual(e.lifetime, "temporary")
        self.assertEqual(e.guard, "edit `src/pages/checkout/**`")
        self.assertEqual(e.mode, "remind")
        self.assertEqual(e.violations, 0)
        self.assertEqual((e.by, e.at, e.commit), ("J. Doe", "2026-12-08T20:20+01:00", "3f2a91c"))
        self.assertTrue(e.until.startswith('confirm "checkout redesign released" · evidence: '))

    def test_unknown_keys_preserved(self) -> None:
        text = DESIGN_EXAMPLE + "- owner: web team\n"
        entries, problems = store.parse_entries(text)
        self.assertEqual(problems, [])
        self.assertEqual(entries[0].extra, {"owner": "web team"})
        again, _ = store.parse_entries(store.render_entries("temporary", entries))
        self.assertEqual(again[0].extra, {"owner": "web team"})

    def test_conflict_markers_reported(self) -> None:
        text = "<<<<<<< HEAD\n" + DESIGN_EXAMPLE + "=======\n>>>>>>> other\n"
        entries, problems = store.parse_entries(text)
        self.assertEqual(entries, [])
        self.assertTrue(any("merge conflict" in p for p in problems), problems)

    def test_missing_why_reported(self) -> None:
        text = DESIGN_EXAMPLE.replace("- why: the redesign branch rewrites this page; edits here would conflict\n", "")
        _, problems = store.parse_entries(text)
        self.assertTrue(any("t-9m4d" in p and "why" in p for p in problems), problems)

    def test_empty_why_reported(self) -> None:
        text = DESIGN_EXAMPLE.replace("- why: the redesign branch rewrites this page; edits here would conflict",
                                      "- why:")
        _, problems = store.parse_entries(text)
        self.assertTrue(any("t-9m4d" in p and "why" in p for p in problems), problems)

    def test_duplicate_ids_reported(self) -> None:
        _, problems = store.parse_entries(DESIGN_EXAMPLE + "\n" + DESIGN_EXAMPLE)
        self.assertTrue(any("t-9m4d" in p and "id" in p for p in problems), problems)

    def test_hand_edit_problems_reported(self) -> None:
        cases = {
            "stray text": DESIGN_EXAMPLE + "a note someone typed\n",
            "repeated key": DESIGN_EXAMPLE + "- why: again\n",
            "bad kind": DESIGN_EXAMPLE.replace("kind: decision", "kind: wish"),
            "bad mode": DESIGN_EXAMPLE.replace("· remind ·", "· maybe ·"),
            "bad count": DESIGN_EXAMPLE.replace("violations 0", "violations many"),
            "bad by": DESIGN_EXAMPLE.replace(" · commit 3f2a91c", ""),
            "no lifetime": DESIGN_EXAMPLE.replace(" · lifetime: temporary", ""),
            "text before entries": "# Title\nloose line\n\n" + DESIGN_EXAMPLE,
        }
        for label, text in cases.items():
            with self.subTest(label):
                _, problems = store.parse_entries(text)
                self.assertNotEqual(problems, [], label)

    def test_problems_never_echo_hand_written_text(self) -> None:
        secret = fake_secret("github")
        cases = [
            DESIGN_EXAMPLE.replace("lifetime: temporary", "lifetime: temporary · " + secret),
            DESIGN_EXAMPLE + "- " + secret + ":\n",
            DESIGN_EXAMPLE + "- " + secret + ": a\n- " + secret + ": a\n",
            DESIGN_EXAMPLE.replace("t-9m4d", secret),
            DESIGN_EXAMPLE + DESIGN_EXAMPLE.replace("t-9m4d", secret).replace("### Leave", "### Again"),
            "# Title\n" + secret + "\n",
        ]
        for text in cases:
            _, problems = store.parse_entries(text)
            self.assertNotEqual(problems, [])
            self.assertFalse(any(secret in p for p in problems), "a problem repeats hand-written text")

    def test_stray_carriage_return_reported(self) -> None:
        _, problems = store.parse_entries(DESIGN_EXAMPLE.replace("edits here", "edits\rhere"))
        self.assertTrue(any("line 3" in p for p in problems), problems)

    def test_id_shape_follows_the_plan(self) -> None:
        for good in ("t-9m4d", "d-7kq2", "l-aaaa", "g-2345", "e-abcd"):
            with self.subTest(good=good):
                entries, problems = store.parse_entries(DESIGN_EXAMPLE.replace("t-9m4d", good))
                self.assertEqual((len(entries), problems), (1, []))
        for bad in ("x-abcd", "d-abc", "d-abcde", "D-abcd", "d-ab_d", "d_abcd", "dd-abcd"):
            with self.subTest(bad=bad):
                _, problems = store.parse_entries(DESIGN_EXAMPLE.replace("t-9m4d", bad))
                self.assertTrue(any("id" in p for p in problems), problems)
                self.assertFalse(any(bad in p for p in problems), problems)
                with self.assertRaises(ValueError):
                    store.render_entries("permanent", [entry(bad)])

    def test_event_renders_without_lifetime(self) -> None:
        e = Entry(id="e-abcd", title="Replaced d-7kq2", kind="event", lifetime="", why="not stated",
                  by="J. Doe", at="2026-12-08T20:20+01:00")
        text = store.render_entries("history", [e])
        block = text.split("### Replaced d-7kq2\n", 1)[1]
        self.assertEqual(block.splitlines()[0], "- id: e-abcd · kind: event")
        self.assertNotIn("applies", block)
        entries, problems = store.parse_entries(text)
        self.assertEqual(problems, [])
        self.assertEqual(entries, [e])

    def test_render_rejects_line_breaks(self) -> None:
        for bad in (entry(why="two\nlines"), entry(title="a\rb"), entry(extra={"why": "clash"})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                store.render_entries("permanent", [bad])

    def test_line_separators_inside_values_kept(self) -> None:
        e = entry(why="a\u2028b\x0cc\x85d")
        entries, problems = store.parse_entries(store.render_entries("permanent", [e]))
        self.assertEqual(problems, [])
        self.assertEqual(entries, [e])

    def test_crlf_and_bom_parse(self) -> None:
        text = "\ufeff# Temporary project rules\r\n\r\n" + DESIGN_EXAMPLE.replace("\n", "\r\n")
        entries, problems = store.parse_entries(text)
        self.assertEqual(problems, [])
        self.assertEqual(entries[0].violations, 0)


class StoreTest(unittest.TestCase):
    def test_load_missing_file(self) -> None:
        with TempProject(git=False) as p:
            self.assertEqual(store.load(p.root, "permanent"), ([], []))

    def test_write_creates_layout(self) -> None:
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                self.assertEqual(s.read("permanent"), [])
                s.write("permanent", [entry()])
            self.assertEqual(p.read(store.MEMORY_DIR + "/.state/.gitignore"), "*\n")
            self.assertEqual(store.load(p.root, "permanent"), ([entry()], []))
            names = sorted(os.listdir(p.path(store.MEMORY_DIR)))
            self.assertEqual(names, [".state", "permanent.md"])
            self.assertEqual(sorted(os.listdir(p.path(store.MEMORY_DIR + "/.state"))), [".gitignore", ".lock"])

    def test_write_without_read_never_overwrites(self) -> None:
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                s.write("permanent", [entry()])  # missing file: allowed
            with store.Store(p.root) as s, self.assertRaises(store.ConcurrentEdit):
                s.write("permanent", [])
            self.assertEqual(store.load(p.root, "permanent"), ([entry()], []))

    def test_use_outside_with_block_refused(self) -> None:
        with TempProject(git=False) as p:
            with self.assertRaises(RuntimeError):
                store.Store(p.root).read("permanent")

    def test_damaged_file_never_rewritten(self) -> None:
        with TempProject(git=False) as p:
            text = DESIGN_EXAMPLE.replace("- why: the redesign branch rewrites this page; edits here would conflict\n", "")
            p.write(PERMANENT, text)
            before = p.read_bytes(PERMANENT)
            with store.Store(p.root) as s:
                with self.assertRaises(store.HasProblems) as ctx:
                    s.read("permanent")
                self.assertIn("why", " ".join(ctx.exception.problems))
                with self.assertRaises(store.ConcurrentEdit):
                    s.write("permanent", [entry()])
            self.assertEqual(p.read_bytes(PERMANENT), before)

    def test_history_append(self) -> None:
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                s.append("history", [entry("e-aaaa", kind="event", lifetime="")])
            first = p.read_bytes(HISTORY)
            self.assertTrue(first.startswith(b"# Project rule history\n"))
            with store.Store(p.root) as s:
                s.append("history", [entry("d-bbbb")])
            second = p.read_bytes(HISTORY)
            self.assertTrue(second.startswith(first))
            entries, problems = store.load(p.root, "history")
            self.assertEqual(problems, [])
            self.assertEqual([e.id for e in entries], ["e-aaaa", "d-bbbb"])

            damaged = b"<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> b\n\xff no newline"
            p.write(HISTORY, damaged)
            with store.Store(p.root) as s:
                s.append("history", [entry("d-cccc")])
            after = p.read_bytes(HISTORY)
            self.assertTrue(after.startswith(damaged))
            self.assertIn(b"### Use pnpm\n- id: d-cccc", after)

    def test_invalid_utf8_survives_rewrite(self) -> None:
        with TempProject(git=False) as p:
            text = store.render_entries("permanent", [entry(why="PLACEHOLDER"), entry("d-bbbb", "Other")])
            raw = text.encode("utf-8").replace(b"PLACEHOLDER", b"bad \xff\xfe byte")
            p.write(PERMANENT, raw)
            block_a = raw.split(b"\n\n### Other")[0]
            with store.Store(p.root) as s:
                a, b = s.read("permanent")
                b.title = "Other, renamed"
                s.write("permanent", [a, b])
            after = p.read_bytes(PERMANENT)
            self.assertTrue(after.startswith(block_a))
            self.assertIn(b"- why: bad \xff\xfe byte\n", after)
            self.assertIn(b"### Other, renamed\n", after)

    def test_crlf_survives_rewrite(self) -> None:
        with TempProject(git=False) as p:
            text = store.render_entries("permanent", [entry(), entry("d-bbbb", "Other")])
            p.write(PERMANENT, text.replace("\n", "\r\n"))
            with store.Store(p.root) as s:
                entries = s.read("permanent")
                entries[1].why = "changed"
                s.write("permanent", entries)
            after = p.read_bytes(PERMANENT)
            self.assertIn(b"- why: changed\r\n", after)
            self.assertNotIn(b"\n", after.replace(b"\r\n", b""))

    def test_write_refuses_entries_that_do_not_read_back(self) -> None:
        bad_sets = [
            [entry(), entry()],                      # duplicate ids
            [entry(guard="edit `x` ·")],             # guard text ending in the separator
            [entry(why=" padded ")],                 # whitespace that parsing strips
            [entry(applies="")],                     # comes back as `project`
            [entry(mode="block")],                   # guard mode without a guard
            [entry(by="A ·")],                       # breaks the `by` bullet
        ]
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                s.read("permanent")
                s.write("permanent", [entry()])
            before = p.read_bytes(PERMANENT)
            for bad in bad_sets:
                with self.subTest(bad=bad), store.Store(p.root) as s:
                    s.read("permanent")
                    with self.assertRaises(ValueError):
                        s.write("permanent", bad)
                    if len(bad) == 1:
                        with self.assertRaises(ValueError):
                            s.append("history", bad)
                self.assertEqual(p.read_bytes(PERMANENT), before)
            self.assertFalse(os.path.exists(p.path(HISTORY)))

    def test_history_is_append_only(self) -> None:
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                self.assertEqual(s.read("history"), [])
                with self.assertRaises(ValueError):
                    s.write("history", [entry()])
            self.assertFalse(os.path.exists(p.path(HISTORY)))

    def test_text_before_first_entry_survives_rewrite(self) -> None:
        with TempProject(git=False) as p:
            text = store.render_entries("permanent", [entry(), entry("d-bbbb", "Other")])
            head, rest = text.split("\n\n### Use pnpm", 1)
            raw = (head + "\n<!-- team: keep sorted by area -->\n# Notes \udcff\n\n### Use pnpm" + rest)
            p.write(PERMANENT, raw.encode("utf-8", "surrogateescape"))
            with store.Store(p.root) as s:
                entries = s.read("permanent")
                entries[1].why = "changed"
                s.write("permanent", entries)
            after = p.read_bytes(PERMANENT)
            self.assertTrue(after.startswith((head + "\n<!-- team: keep sorted by area -->\n# Notes ").encode() + b"\xff\n\n### Use pnpm\n"))
            self.assertIn(b"- why: changed\n", after)

    def test_bom_kept_and_append_keeps_crlf(self) -> None:
        with TempProject(git=False) as p:
            text = store.render_entries("permanent", [entry()])
            p.write(PERMANENT, b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode())
            with store.Store(p.root) as s:
                entries = s.read("permanent")
                entries[0].why = "changed"
                s.write("permanent", entries)
            after = p.read_bytes(PERMANENT)
            self.assertTrue(after.startswith(b"\xef\xbb\xbf# Permanent"))
            self.assertEqual(after.count(b"\xef\xbb\xbf"), 1)
            self.assertIn(b"- why: changed\r\n", after)
            p.write(HISTORY, store.render_entries("history", [entry()]).replace("\n", "\r\n"))
            with store.Store(p.root) as s:
                s.append("history", [entry("d-bbbb")])
            hist = p.read_bytes(HISTORY)
            self.assertNotIn(b"\n", hist.replace(b"\r\n", b""))
            self.assertEqual([e.id for e in store.load(p.root, "history")[0]], ["d-7kq2", "d-bbbb"])

    def test_damaged_read_then_write_names_the_problem(self) -> None:
        with TempProject(git=False) as p:
            p.write(PERMANENT, "<<<<<<< HEAD\n=======\n>>>>>>> x\n")
            with store.Store(p.root) as s:
                with self.assertRaises(store.HasProblems):
                    s.read("permanent")
                with self.assertRaises(store.ConcurrentEdit) as ctx:
                    s.write("permanent", [])
                self.assertIn("problems", str(ctx.exception))

    def test_unreadable_paths_raise_store_error(self) -> None:
        with TempProject(git=False) as p:
            os.makedirs(p.path(PERMANENT))
            with store.Store(p.root) as s, self.assertRaises(store.StoreError):
                s.read("permanent")
            self.assertTrue(store.load(p.root, "permanent")[1])
        with TempProject(git=False) as p, TempProject(git=False) as other:
            os.makedirs(p.path(store.MEMORY_DIR + "/.state"))
            os.symlink(other.write("lock", ""), p.path(store.MEMORY_DIR + "/.state/.lock"))
            with self.assertRaises(store.StoreError):
                with store.Store(p.root):
                    pass

    def test_symlinked_state_folder_never_touches_project_files(self) -> None:
        with TempProject(git=False) as p:
            p.write(".gitignore", "node_modules/\n")
            os.makedirs(p.path(store.MEMORY_DIR))
            os.symlink(p.root, p.path(store.MEMORY_DIR + "/.state"))
            with self.assertRaises(store.StoreError):
                with store.Store(p.root):
                    pass
            self.assertEqual(p.read(".gitignore"), "node_modules/\n")
            self.assertFalse(os.path.exists(p.path(".lock")))

    def test_symlinked_memory_paths_inside_project_refused(self) -> None:
        with TempProject(git=False) as p:
            os.makedirs(p.path("notes"))
            os.makedirs(p.path(".claude"))
            os.symlink(p.path("notes"), p.path(store.MEMORY_DIR))
            with self.assertRaises(store.StoreError):
                with store.Store(p.root):
                    pass
            self.assertEqual(os.listdir(p.path("notes")), [])
            self.assertTrue(store.load(p.root, "permanent")[1])
        with TempProject(git=False) as p:
            p.write(".gitignore", "node_modules/\n")
            os.makedirs(p.path(store.MEMORY_DIR + "/.state"))
            os.symlink(p.path(".gitignore"), p.path(store.MEMORY_DIR + "/.state/.gitignore"))
            with self.assertRaises(store.StoreError):
                with store.Store(p.root):
                    pass
            self.assertEqual(p.read(".gitignore"), "node_modules/\n")
        with TempProject(git=False) as p:
            p.write("rules.md", DESIGN_EXAMPLE)
            os.makedirs(p.path(store.MEMORY_DIR))
            os.symlink(p.path("rules.md"), p.path(PERMANENT))
            self.assertEqual(store.load(p.root, "permanent")[0], [])
            with store.Store(p.root) as s, self.assertRaises(store.StoreError):
                s.read("permanent")

    def _edit_during_save(self, p: TempProject, rel: str, action: "object") -> None:
        """Run `action` while a hand edit lands on `rel` after the temp file is synced."""
        real_fsync = os.fsync
        state = {"done": False}

        def fsync_then_edit(fd: int) -> None:
            real_fsync(fd)
            if not state["done"]:
                state["done"] = True
                with open(p.path(rel), "ab") as f:
                    f.write(b"- owner: hand edit\n")

        with mock.patch.object(store.os, "fsync", fsync_then_edit):
            with self.assertRaises(store.ConcurrentEdit):
                action()  # type: ignore[operator]
        self.assertTrue(state["done"])
        self.assertTrue(p.read_bytes(rel).endswith(b"- owner: hand edit\n"))
        leftovers = [n for n in os.listdir(p.path(store.MEMORY_DIR)) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_hand_edit_during_write_is_kept(self) -> None:
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                s.read("permanent")
                s.write("permanent", [entry()])
            with store.Store(p.root) as s:
                entries = s.read("permanent")
                self._edit_during_save(p, PERMANENT, lambda: s.write("permanent", entries + [entry("d-bbbb")]))
                with self.assertRaises(store.ConcurrentEdit):
                    s.write("permanent", entries)
            self.assertNotIn(b"d-bbbb", p.read_bytes(PERMANENT))

    def test_hand_edit_during_append_is_kept(self) -> None:
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                s.append("history", [entry()])
            with store.Store(p.root) as s:
                self._edit_during_save(p, HISTORY, lambda: s.append("history", [entry("d-bbbb")]))
            self.assertNotIn(b"d-bbbb", p.read_bytes(HISTORY))

    def test_append_only_to_history(self) -> None:
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                s.read("permanent")
                s.write("permanent", [entry()])
            before = p.read_bytes(PERMANENT)
            with store.Store(p.root) as s:
                for name in ("permanent", "temporary"):
                    with self.subTest(name=name), self.assertRaises(ValueError):
                        s.append(name, [entry()])
            self.assertEqual(p.read_bytes(PERMANENT), before)
            self.assertEqual(store.load(p.root, "permanent"), ([entry()], []))
            self.assertFalse(os.path.exists(p.path(store.MEMORY_DIR + "/temporary.md")))

    def test_concurrent_edit_detected(self) -> None:
        with TempProject(git=False) as p:
            with store.Store(p.root) as s:
                s.write("permanent", [entry()])
            with store.Store(p.root) as s:
                entries = s.read("permanent")
                p.write(PERMANENT, p.read(PERMANENT) + "- owner: someone\n")
                edited = p.read_bytes(PERMANENT)
                with self.assertRaises(store.ConcurrentEdit):
                    s.write("permanent", entries + [entry("d-bbbb")])
            self.assertEqual(p.read_bytes(PERMANENT), edited)

    def test_parallel_writers_lose_nothing(self) -> None:
        code = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from project_memory import model, store\n"
            "with store.Store(sys.argv[2], timeout=20) as s:\n"
            "    es = s.read('permanent')\n"
            "    es.append(model.Entry(id=model.new_id('d', {e.id for e in es}), title='Rule ' + sys.argv[3],\n"
            "        kind='decision', lifetime='permanent', why='not stated', by='T', at=model.now_iso()))\n"
            "    s.write('permanent', es)\n"
        )
        with TempProject(git=False) as p:
            procs = [run_python(code, p.root, str(i)) for i in range(8)]
            self.assertEqual([proc.wait(timeout=60) for proc in procs], [0] * 8)
            entries, problems = store.load(p.root, "permanent")
            self.assertEqual(problems, [])
            self.assertEqual(sorted(e.title for e in entries), sorted("Rule %d" % i for i in range(8)))
            self.assertEqual(sorted(os.listdir(p.path(store.MEMORY_DIR))), [".state", "permanent.md"])

    def test_lock_timeout(self) -> None:
        code = (
            "import fcntl, os, sys\n"
            "fd = os.open(sys.argv[2], os.O_RDWR | os.O_CREAT, 0o644)\n"
            "fcntl.flock(fd, fcntl.LOCK_EX)\n"
            "print('locked', flush=True)\n"
            "sys.stdin.read()\n"
        )
        with TempProject(git=False) as p:
            os.makedirs(p.path(store.MEMORY_DIR + "/.state"))
            holder = run_python(code, p.path(store.MEMORY_DIR + "/.state/.lock"),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            try:
                self.assertEqual(holder.stdout.readline().strip(), b"locked")
                start = time.monotonic()
                with self.assertRaises(store.LockTimeout):
                    with store.Store(p.root, timeout=0.1):
                        pass
                self.assertLess(time.monotonic() - start, 1.5)
            finally:
                holder.stdin.close()
                holder.wait(timeout=10)
                holder.stdout.close()
            with store.Store(p.root, timeout=0.1) as s:
                self.assertEqual(s.read("permanent"), [])

    def test_memory_folder_outside_project_refused(self) -> None:
        with TempProject(git=False) as p, TempProject(git=False) as other:
            os.symlink(other.root, p.path(".claude"))
            with self.assertRaises(store.StoreError):
                with store.Store(p.root):
                    pass
            entries, problems = store.load(p.root, "permanent")
            self.assertEqual(entries, [])
            self.assertTrue(problems)
            self.assertEqual(os.listdir(other.root), [])

    def test_memory_file_symlinked_outside_refused(self) -> None:
        with TempProject(git=False) as p, TempProject(git=False) as other:
            target = other.write("elsewhere.md", DESIGN_EXAMPLE)
            os.makedirs(p.path(store.MEMORY_DIR))
            os.symlink(target, p.path(PERMANENT))
            self.assertEqual(store.load(p.root, "permanent")[0], [])
            with store.Store(p.root) as s, self.assertRaises(store.StoreError):
                s.read("permanent")

    def test_unknown_name_refused(self) -> None:
        with TempProject(git=False) as p:
            with self.assertRaises(ValueError):
                store.load(p.root, "../secrets")
            with self.assertRaises(ValueError):
                store.render_entries("other", [])


if __name__ == "__main__":
    unittest.main()
