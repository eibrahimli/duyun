"""Similar wording among memory rules and instruction-file lines, exact duplicates, and
which instruction files may be read at all.

Nothing here merges or changes anything: ``find`` scores and labels candidates so a
person (through Claude) decides between ``add --distinct`` and ``replace``. Private
instruction files (``CLAUDE.local.md`` in any letter case, git-ignored instruction
files, anything resolving outside the project, the user's ``~/.claude``) are never
opened (O2).
"""
from __future__ import annotations

import difflib
import hashlib
import os
import re
from collections import namedtuple
from pathlib import Path
from typing import TYPE_CHECKING

from . import env, globs, store

if TYPE_CHECKING:
    from typing import FrozenSet, Iterable, Iterator, List, Optional, Sequence, Set, Tuple, Union

Candidate = namedtuple("Candidate", "source text score labels")
Candidate.__doc__ = "source: a rule ID or FILE:LINE; labels: same/different scope, opposite, different values"

THRESHOLD = 0.45
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "env", "__pycache__"})
MAX_WALK = 20000
MAX_LINES = 5000
MAX_LINE = 2000
PRIVATE_NAME = "claude.local.md"

_Entry = namedtuple("_Entry", "source text scope forbid requires distinct file digest")

STOPWORDS = frozenset("""
a an the to in on of for and or is are be it its this that these those with at by as from we our
you your all any so then than when here there
""".split())
NEGATIVE = frozenset({"never", "don't", "dont", "do not", "no", "not", "avoid", "stop", "mustn't",
                      "must not", "shouldn't", "should not", "without"})
POSITIVE = frozenset({"always", "must", "use", "do", "run", "prefer", "keep", "should"})
_PUNCT = ".,;:!?\"'()[]{}"
_SENTENCE_END = ".,;:!?"
_WORD = re.compile(r"\S+")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_EXT = re.compile(r"\w\.\w")
_BACKTICKED = re.compile(r"`+([^`]+)`+")
_LIST_MARK = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+")
_EMPHASIS = re.compile(r"\A(?:\*\*|__|\*|_)(.*?)(?:\*\*|__|\*|_)\Z")
_FENCE = re.compile(r"\s*(`{3,}|~{3,})")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_FRONT_PATHS = re.compile(r"paths[ \t]*:[ \t]*(.*)\Z")
_IGNORE_LINE = re.compile(r"(.+):(\d+) #([0-9a-f]{6,64})\Z")


# ---------------------------------------------------------------- instruction files

def normalize_rel(rel: str) -> Optional[str]:
    """A project-relative path in one spelling (no ``./``, no doubled ``/``), or None if
    it is empty, absolute, has a ``..`` part or a control character."""
    if not isinstance(rel, str) or not rel or rel.startswith(("/", "~")) or _CTRL.search(rel):
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


def is_instruction(rel: str) -> bool:
    """CLAUDE.md at any depth, .claude/CLAUDE.md and .claude/rules/**/*.md, outside the
    memory folder."""
    if rel.startswith(store.MEMORY_REL + "/"):
        return False
    name = rel.rsplit("/", 1)[-1]
    return name == "CLAUDE.md" or (rel.startswith(".claude/rules/") and name.endswith(".md"))


def is_private(root: Union[str, Path], rel: str) -> bool:
    """Whether an instruction file must never be opened (O2): CLAUDE.local.md in any
    case, a file git ignores, or one that resolves outside the project or into the
    user's ~/.claude. Checked on the name and after resolving symlinks; when git can't
    answer, the file counts as private."""
    return _private(Path(root).resolve(), rel, listed=False)


def _private(root: Path, rel: str, listed: bool) -> bool:
    """listed: git already listed rel as not ignored. A path that isn't normalised, or a
    symlink to anything but an instruction or Markdown file, counts as private too."""
    if normalize_rel(rel) != rel:
        return True
    if rel.rsplit("/", 1)[-1].casefold() == PRIVATE_NAME:
        return True
    real = Path(os.path.realpath(str(root / rel)))
    if real.name.casefold() == PRIVATE_NAME:
        return True
    try:
        real_rel = real.relative_to(root).as_posix()
    except ValueError:
        return True
    if real_rel.startswith(store.MEMORY_REL + "/") or not (is_instruction(real_rel) or real_rel.endswith(".md")):
        return True
    home = os.environ.get("HOME")
    if home:
        user = Path(os.path.realpath(os.path.join(home, ".claude")))
        if real == user / "CLAUDE.md" or user / "rules" in real.parents:
            return True
    todo = {real_rel} | (set() if listed else {rel})
    if listed and real_rel == rel:
        todo = set()
    if todo and env.repo_info(root).is_repo:
        for path in sorted(todo):
            out = env.run_git(root, "ls-files", "-co", "--exclude-standard", "-z", "--", path)
            if not out:  # ignored (empty) or git failed (None)
                return True
    return False


def instruction_files(root: Union[str, Path]) -> List[str]:
    """Readable (not private) instruction files, as project-relative paths, sorted."""
    root = Path(root).resolve()
    repo = env.repo_info(root).is_repo
    if repo:
        out = env.run_git(root, "ls-files", "-co", "--exclude-standard", "-z")
        names = [n for n in (out or "").split("\0") if n]
    else:
        names = list(_walk(root))
    found = sorted({n for n in names if is_instruction(n)})
    return [n for n in found if not _private(root, n, listed=repo)]


def _walk(root: Path) -> Iterator[str]:
    seen = 0
    for dirpath, dirs, files in os.walk(str(root)):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(dirpath, d)))
        rel_dir = os.path.relpath(dirpath, str(root))
        for f in files:
            seen += 1
            if seen > MAX_WALK:
                return
            yield f if rel_dir == "." else "%s/%s" % (rel_dir.replace(os.sep, "/"), f)


def _read_lines(root: Path, rel: str) -> Optional[List[str]]:
    real = os.path.realpath(str(root / rel))
    raw = env.read_nofollow(real)
    if raw is None:
        return None
    return split_lines(raw.decode("utf-8", "replace"))[:MAX_LINES]


def split_lines(text: str) -> List[str]:
    """Lines as git and editors number them: split on \\n only (a trailing \\r dropped),
    unlike str.splitlines, which also splits on form feeds and U+2028."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def instruction_line(root: Union[str, Path], rel: str, lineno: int) -> Optional[str]:
    """Line lineno (from 1) of a readable instruction file, or None."""
    root = Path(root).resolve()
    rel = normalize_rel(rel) or ""
    if not is_instruction(rel) or is_private(root, rel):
        return None
    lines = _read_lines(root, rel)
    if lines is None or not 1 <= lineno <= len(lines):
        return None
    return lines[lineno - 1]


def line_hash(line: str) -> str:
    """8 hex characters identifying a line's text, whitespace normalised."""
    norm = " ".join(line.split())
    return hashlib.sha256(norm.encode("utf-8", "surrogateescape")).hexdigest()[:8]


def rule_text(line: str) -> str:
    """An instruction line without list markers and surrounding emphasis."""
    text = _LIST_MARK.sub("", line, count=1).strip() if _LIST_MARK.match(line) else line.strip()
    m = _EMPHASIS.match(text)
    return m.group(1).strip() if m else text


def _instruction_entries(root: Path) -> Iterator[_Entry]:
    for rel in instruction_files(root):
        lines = _read_lines(root, rel)
        if not lines:
            continue
        scope = _file_scope(rel, lines)
        fence = None  # type: Optional[str]
        front = bool(lines) and lines[0].strip() == "---"
        for n, line in enumerate(lines, 1):
            if front:
                if n > 1 and line.strip() == "---":
                    front = False
                continue
            m = _FENCE.match(line)
            if fence is not None:
                if m and line.strip().strip(fence[0]) == "" and len(line.strip()) >= len(fence):
                    fence = None
                continue
            if m:
                fence = m.group(1)
                continue
            if len(line) > MAX_LINE or line.lstrip().startswith(("#", "<!--", "|")):
                continue
            text = rule_text(line)
            if len(_WORD.findall(text)) < 2:
                continue
            yield _Entry("%s:%d" % (rel, n), text, scope, store.Scope(), (), (), rel, line_hash(line))


def _file_scope(rel: str, lines: List[str]) -> store.Scope:
    """Where an instruction file applies: its folder (a nested CLAUDE.md, or the folder
    holding a nested .claude/), narrowed by a rules file's frontmatter ``paths:``."""
    if rel.startswith(".claude/"):
        base = ""
    elif "/.claude/" in rel:
        base = rel.split("/.claude/", 1)[0]
    else:
        base = rel.rsplit("/", 1)[0] if "/" in rel else ""
    prefix = base + "/" if base else ""
    paths = [prefix + p for p in _front_paths(lines)]
    if paths:
        return store.Scope(False, tuple(paths))
    return store.Scope(False, (prefix + "**",)) if base else store.Scope(True)


def _front_paths(lines: List[str]) -> List[str]:
    if not lines or lines[0].strip() != "---":
        return []
    out = []  # type: List[str]
    in_paths = False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        m = _FRONT_PATHS.match(line)
        if m:
            in_paths = True
            inline = m.group(1).strip()
            items = _split_list(inline[1:-1]) if inline.startswith("[") and inline.endswith("]") else [inline]
            out.extend(x.strip().strip("\"'") for x in items if x.strip().strip("\"'"))
            continue
        if in_paths and line.lstrip().startswith("- "):
            item = line.lstrip()[2:].strip().strip("\"'")
            if item:
                out.append(item)
        elif line.strip() and not line.startswith((" ", "\t")):
            in_paths = False
    return [p for p in out if normalize_rel(p.rstrip("/") or "x") is not None]


def _split_list(text: str) -> List[str]:
    """Split on commas outside braces, so `{ts,tsx}` stays one glob."""
    out, depth, start = [], 0, 0
    for i, c in enumerate(text):
        if c == "{":
            depth += 1
        elif c == "}":
            depth = max(0, depth - 1)
        elif c == "," and depth == 0:
            out.append(text[start:i])
            start = i + 1
    out.append(text[start:])
    return out


def _memory_entries(root: Path) -> Iterator[_Entry]:
    for r in store.load(root).rules:
        yield _Entry(r.id, r.title, r.scope, r.forbid, r.requires, r.distinct, None, None)


# ---------------------------------------------------------------- comparing

def _is_value(token: str) -> bool:
    return (token.startswith("-") and len(token) > 1) or any(c in token for c in "/*?=") or bool(
        _EXT.search(token)) or bool(_NUMBER.fullmatch(token))


def _tokens(text: str) -> List[str]:
    """Words compared for duplicates: case and sentence punctuation dropped from plain
    words; flags, paths, globs and numbers kept exactly (bar trailing punctuation)."""
    out = []
    for raw in _WORD.findall(text.replace("`", " ")):
        if _is_value(raw.rstrip(_SENTENCE_END).strip("\"'()[]{}")):
            tok = raw.rstrip(".,;:!").strip("\"'()[]{}")  # `?` is a glob character here
        else:
            tok = raw.strip(_PUNCT).casefold()
        if tok:
            out.append(tok)
    return out


def _values(text: str) -> FrozenSet[str]:
    found = set(t for t in _tokens(text) if _is_value(t))
    for m in _BACKTICKED.finditer(text):
        found.add(" ".join(m.group(1).split()))
    return frozenset(found)


def _content(tokens: Sequence[str]) -> Set[str]:
    return {t.casefold() for t in tokens if t.casefold() not in STOPWORDS}


def _polarity(tokens: Sequence[str]) -> int:
    words = [t.casefold() for t in tokens]
    for i, w in enumerate(words):
        pair = " ".join(words[i:i + 2])
        if w in NEGATIVE or pair in NEGATIVE:
            return -1
        if w in POSITIVE:
            return 1
    return 1


def _score(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    ca, cb = _content(ta), _content(tb)
    jaccard = len(ca & cb) / len(ca | cb) if ca | cb else 0.0
    words = difflib.SequenceMatcher(None, [t.casefold() for t in ta], [t.casefold() for t in tb]).ratio()
    chars = difflib.SequenceMatcher(None, " ".join(ta).casefold(), " ".join(tb).casefold()).ratio()
    shared = _values(a) & _values(b)
    bonus = 0.1 if shared else 0.0
    return min(1.0, max(jaccard, words * 0.9, chars * 0.7) + bonus)


def _prefix(pattern: str) -> List[str]:
    out = []
    for seg in pattern.strip("/").split("/"):
        if not seg or seg == "." or any(c in seg for c in "*?[{}"):
            break
        out.append(seg.casefold() if globs.FOLD_CASE else seg)
    return out


_BRACE = re.compile(r"\{([^{}]*)\}")
MAX_ALTERNATIVES = 64


def _expand(pattern: str) -> List[str]:
    """pattern with each {a,b} group spelled out (innermost first), up to a limit;
    past it, the group is left as is and so ends the fixed prefix."""
    out, todo = [], [pattern]
    while todo:
        p = todo.pop()
        m = _BRACE.search(p)
        alts = m.group(1).split(",") if m else []
        if m is None or len(out) + len(todo) + len(alts) > MAX_ALTERNATIVES:
            out.append(p)  # unexpanded: the group ends the fixed prefix, so it overlaps conservatively
            continue
        todo.extend(p[:m.start()] + alt + p[m.end():] for alt in alts)
    return out


def _paths_overlap(a: Sequence[str], b: Sequence[str]) -> bool:
    a = [x for p in a for x in _expand(p)]
    b = [x for p in b for x in _expand(p)]
    for p in a:
        for q in b:
            pp, pq = _prefix(p), _prefix(q)
            n = min(len(pp), len(pq))
            if pp[:n] == pq[:n]:
                return True
    return False


def _exe(pattern: str) -> str:
    head = pattern.split()[0] if pattern.split() else ""
    return head.rsplit("/", 1)[-1]


def scopes_overlap(a: store.Scope, b: store.Scope) -> bool:
    """Whether two scopes can apply to the same action or prompt. Paths restrict: two
    path scopes that can't share a file never overlap."""
    if a.is_global or b.is_global:
        return True
    if a.paths and b.paths:
        return _paths_overlap(a.paths, b.paths)
    checks = []
    if a.commands and b.commands:
        checks.append(bool({_exe(c) for c in a.commands} & {_exe(c) for c in b.commands}))
    if a.keywords and b.keywords:
        checks.append(bool({k.casefold() for k in a.keywords} & {k.casefold() for k in b.keywords}))
    return any(checks) if checks else True


def _labels(text: str, scope: store.Scope, entry: _Entry) -> Tuple[str, ...]:
    labels = ["same scope" if scopes_overlap(scope, entry.scope) else "different scope"]
    ta, tb = _tokens(text), _tokens(entry.text)
    if _polarity(ta) != _polarity(tb):
        labels.append("opposite")
    va, vb = _values(text), _values(entry.text)
    if (va or vb) and va != vb:
        labels.append("different values")
    return tuple(labels)


def _ignored(entry: _Entry, ids: Set[str], lines: Set[Tuple[str, str]]) -> bool:
    if entry.file is None:
        return entry.source.lower() in ids
    return (entry.file, entry.digest) in lines or entry.source.lower() in ids


def _split_ignore(ignore: Iterable[str]) -> Tuple[Set[str], Set[Tuple[str, str]]]:
    ids, lines = set(), set()
    for item in ignore:
        m = _IGNORE_LINE.match(item)
        if m:
            lines.add((m.group(1), m.group(3)[:8]))
        else:
            ids.add(item.lower())
    return ids, lines


def _entries(root: Path) -> Iterator[_Entry]:
    for e in _memory_entries(root):
        yield e
    for e in _instruction_entries(root):
        yield e


def find(root: Union[str, Path], text: str, scope: store.Scope, limit: int = 5,
         ignore: Iterable[str] = ()) -> List[Candidate]:
    """Memory rules and instruction lines worded like text, best first. ignore holds
    rule IDs and ``FILE:LINE #hash`` entries (a line matches by file and hash, so it
    may have moved)."""
    root = Path(root)
    ids, lines = _split_ignore(ignore)
    found = []
    for entry in _entries(root):
        if _ignored(entry, ids, lines):
            continue
        score = _score(text, entry.text)
        if score >= THRESHOLD:
            found.append(Candidate(entry.source, entry.text, round(score, 2), _labels(text, scope, entry)))
    found.sort(key=lambda c: -c.score)
    return found[:limit]


# ---------------------------------------------------------------- exact duplicates

def _norm_scope(s: store.Scope) -> Tuple[object, ...]:
    return (bool(s.is_global), tuple(sorted(s.paths)), tuple(sorted(" ".join(c.split()) for c in s.commands)),
            tuple(sorted({k.casefold() for k in s.keywords})))


def is_duplicate(a: store.Rule, b: store.Rule) -> bool:
    """The same words in the same order (case, spacing and sentence punctuation
    ignored; flags, paths and globs exact, backticks or not), the same scope, forbid
    and requires."""
    return (_tokens(a.title) == _tokens(b.title) and _norm_scope(a.scope) == _norm_scope(b.scope)
            and _norm_scope(a.forbid) == _norm_scope(b.forbid)
            and sorted(" ".join(r.split()) for r in a.requires) == sorted(" ".join(r.split()) for r in b.requires))


def duplicate_of(root: Union[str, Path], rule: store.Rule, ignore: Iterable[str] = ()) -> Optional[str]:
    """The source (rule ID or FILE:LINE) of an exact duplicate of rule, or None."""
    root = Path(root)
    ids, lines = _split_ignore(ignore)
    for entry in _entries(root):
        if _ignored(entry, ids, lines):
            continue
        other = store.Rule(title=entry.text, scope=entry.scope, forbid=entry.forbid, requires=entry.requires)
        if is_duplicate(rule, other):
            return entry.source
    return None
