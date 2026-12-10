#!/usr/bin/env python3
"""Check that every Charter reference in the workspace points at a clause that exists.

Zero tokens, read-only, deterministic (specs/0.25-governance-split.md, section 7):

    python3 claude-library/tools/charter_check.py              # scan every repository
    python3 claude-library/tools/charter_check.py FILE ...     # scan only these files
    python3 claude-library/tools/charter_check.py --check      # the same; it never writes anyway
    python3 claude-library/tools/charter_check.py --where 2.11.7     # print <path>:<line>
    python3 claude-library/tools/charter_check.py --where "2.11.7 c" # the line of item (c)

Options: --root DIR (default: the workspace, two folders above this file) and --charter DIR
(default: <root>/governance/charter).

Clauses come from every *.md in the charter folder except README.md: headings with a number,
clause lines that start with a dotted number (optionally indented, after "- ", or in **bold**,
with an optional glued letter such as 7.3.2a), and items "- (x) " under the last clause above.
A reference is the capitalised word followed by a space and an id, optionally an item letter,
and optionally more ids joined by a comma, "and", "to", or a dash. A line holding the ignore
marker (charter-check: ignore) is skipped and counted.

With no FILE it scans each direct child of --root that holds .git (except operator), using
git's tracked and untracked, not ignored files, and also checks the links in the Charter and
roadmap indexes, the governance README, and the two pointer files.

Exit codes: 0 everything resolves (or --where found it); 1 an unresolved reference, a
duplicate clause id, or a link problem (or --where did not find it); 2 a usage error, a
missing folder, no clause found, or a git or file error, with a one-line message.
Standard library only. Python 3.9 or newer.
"""
import argparse
import os
import re
import subprocess
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))
SKIP_REPOS = ("operator",)
IGNORE = "charter-check" + ": ignore"
WORD = "Char" + "ter"

ID = r"\d+(?:\.\d+)*(?:[a-z](?![A-Za-z0-9]))?"
HEADING_ID = re.compile(r"^#{2,6} (\d+(?:\.\d+)*)\.? ")
CLAUSE_ID = re.compile(r"^\s*(?:- )?(?:\*\*(\d+(?:\.\d+)+[a-z]?)\*\*|(\d+(?:\.\d+)+[a-z]?))[ .]")
ITEM_DEF = re.compile(r"^\s*- \(([a-z])\) ")

REF_START = re.compile(r"(?<![A-Za-z0-9_])" + WORD + r" (?=\d)")
REF_ITEM = re.compile(r"(" + ID + r")(?:\s?\(([a-z])\)|\s?([a-z])\)| ([a-z])(?![A-Za-z0-9]))?")
REF_SEP = re.compile(r",[ ]*| and | to | ?\u2013 ?")
WHERE = re.compile(r"^\s*(" + ID + r")(?:\s?\(([a-z])\)|\s?([a-z])\)?)?\s*$")

LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
MD_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
FENCE = re.compile(r"^ {0,3}(```|~~~)")


class Fail(Exception):
    """A one-line error that exits 2."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Fail("usage: " + message)


def show(path, root):
    return os.path.relpath(path, root).replace(os.sep, "/")


def read_text(path):
    """The file's text, or None when it is not UTF-8 text (a NUL byte or a bad sequence)."""
    with open(path, "rb") as f:
        data = f.read()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def load_charter(charter, root):
    """(ids, items, duplicates): id -> (shown path, line); (id, x) -> line info."""
    ids, items, dups = {}, {}, []
    names = sorted(n for n in os.listdir(charter) if n.endswith(".md") and n != "README.md")
    for name in names:
        path = os.path.join(charter, name)
        if not os.path.isfile(path):
            continue
        text = read_text(path)
        if text is None:
            raise Fail("charter file is not UTF-8 text: " + name)
        shown, last = show(path, root), None
        for n, line in enumerate(text.split("\n"), 1):
            m = HEADING_ID.match(line) or CLAUSE_ID.match(line)
            if m:
                cid = next(g for g in m.groups() if g)
                if cid in ids:
                    dups.append((shown, n, cid))
                else:
                    ids[cid] = (shown, n)
                last = cid
                continue
            m = ITEM_DEF.match(line)
            if m and last is not None:
                items.setdefault((last, m.group(1)), (shown, n))
    if not ids:
        raise Fail("no clause found in the charter folder")
    return ids, items, dups


def references(line):
    """Yield (id, item or None) for every reference on the line."""
    for start in REF_START.finditer(line):
        pos = start.end()
        while True:
            m = REF_ITEM.match(line, pos)
            if not m:
                break
            yield m.group(1), m.group(2) or m.group(3) or m.group(4)
            pos = m.end()
            sep = REF_SEP.match(line, pos)
            if not sep or not REF_ITEM.match(line, sep.end()):
                break
            pos = sep.end()


def resolve(ids, items, cid, item):
    if cid not in ids:
        return "no such clause"
    if item and (cid, item) not in items:
        return "no item (%s) directly under %s" % (item, cid)
    return None


def git_files(repo, name):
    try:
        r = subprocess.run(["git", "-C", repo, "ls-files", "-z", "--cached", "--others",
                            "--exclude-standard"], capture_output=True)
    except OSError:
        raise Fail("cannot run git in " + name)
    if r.returncode != 0:
        raise Fail("git ls-files failed in %s (exit %d)" % (name, r.returncode))
    seen, out = set(), []
    for p in r.stdout.decode("utf-8", "surrogateescape").split("\0"):
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


def targets(root, files):
    """(shown path, real path) of every file to scan."""
    if files:
        return [(f, f) for f in files]
    out = []
    for name in sorted(os.listdir(root)):
        repo = os.path.join(root, name)
        if name in SKIP_REPOS or not os.path.isdir(repo) or not os.path.exists(os.path.join(repo, ".git")):
            continue
        for p in git_files(repo, name):
            out.append((name + "/" + p, os.path.join(repo, *p.split("/"))))
    return out


def slugs(path):
    """GitHub heading anchors of a Markdown file."""
    text = read_text(path) or ""
    seen, out, fenced = {}, set(), False
    for line in text.split("\n"):
        if FENCE.match(line):
            fenced = not fenced
            continue
        m = None if fenced else MD_HEADING.match(line)
        if not m:
            continue
        base = "".join(c for c in m.group(1).lower() if c.isalnum() or c in " -_").replace(" ", "-")
        n = seen.get(base, 0)
        seen[base] = n + 1
        out.add(base if n == 0 else "%s-%d" % (base, n))
    return out


def links(path):
    """(line, target) of every Markdown link outside code fences."""
    text = read_text(path) or ""
    fenced = False
    for n, line in enumerate(text.split("\n"), 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced:
            for m in LINK.finditer(line):
                yield n, m.group(1)


def check_links(gov, charter, root):
    problems = []
    roadmap = os.path.join(gov, "roadmap")
    docs = [os.path.join(charter, "README.md"), os.path.join(roadmap, "README.md"),
            os.path.join(gov, "README.md"), os.path.join(gov, "STARLIGHT_MASTER_SPEC.md"),
            os.path.join(gov, "STARLIGHT_ROADMAP.md")]
    linked = {}
    for doc in docs:
        if not os.path.isfile(doc):
            continue
        here = linked.setdefault(os.path.realpath(doc), set())
        for n, target in links(doc):
            if SCHEME.match(target):
                continue
            part, _, anchor = target.partition("#")
            dest = os.path.normpath(os.path.join(os.path.dirname(doc), urllib.parse.unquote(part))) if part else doc
            if not os.path.exists(dest):
                problems.append("%s:%d: link %s: no such file" % (show(doc, root), n, target))
                continue
            here.add(os.path.realpath(dest))
            if anchor and (not os.path.isfile(dest) or anchor not in slugs(dest)):
                problems.append("%s:%d: link %s: no such heading" % (show(doc, root), n, target))
    for folder in (charter, roadmap):
        if not os.path.isdir(folder):
            continue
        index = os.path.join(folder, "README.md")
        have = linked.get(os.path.realpath(index), set())
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if name.endswith(".md") and name != "README.md" and os.path.realpath(path) not in have:
                problems.append("%s:1: link %s: not linked from its folder's README.md"
                                % (show(path, root), name))
    return problems


def where(ref, ids, items):
    m = WHERE.match(ref)
    if not m:
        raise Fail("usage: --where takes an id such as 2.11.7 or \"2.11.7 c\"")
    cid, item = m.group(1), m.group(2) or m.group(3)
    if resolve(ids, items, cid, item):
        print("charter_check: not found: " + ref.strip(), file=sys.stderr)
        return 1
    print("%s:%d" % (items[(cid, item)] if item else ids[cid]))
    return 0


def scan(args, root, charter, ids, items, dups):
    out, refs, unresolved, ignored = [], 0, 0, 0
    for shown, n, cid in dups:
        out.append("%s:%d: duplicate clause id %s (first at %s:%d)" % ((shown, n, cid) + ids[cid]))
        unresolved += 1
    for shown, path in targets(root, args.files):
        if not os.path.isfile(path):
            if args.files:
                raise Fail("no such file: " + shown)
            continue
        text = read_text(path)
        if text is None:
            continue
        for n, line in enumerate(text.split("\n"), 1):
            if IGNORE in line:
                ignored += 1
                continue
            for cid, item in references(line):
                refs += 1
                reason = resolve(ids, items, cid, item)
                if reason:
                    unresolved += 1
                    ref = cid + (" (%s)" % item if item else "")
                    out.append("%s:%d: %s %s: %s" % (shown, n, WORD, ref, reason))
    problems = [] if args.files else check_links(os.path.dirname(charter), charter, root)
    out.extend(problems)
    out.append("charter_check: %d references, %d unresolved, %d ignored lines, %d link problems"
               % (refs, unresolved, ignored, len(problems)))
    print("\n".join(out))
    return 1 if unresolved or problems else 0


def main(argv=None):
    p = Parser(prog="charter_check.py", description="Check Charter references (read-only).")
    p.add_argument("files", nargs="*", metavar="FILE")
    p.add_argument("--root", default=WORKSPACE)
    p.add_argument("--charter")
    p.add_argument("--check", action="store_true", help="accepted; the tool never writes")
    p.add_argument("--where", metavar="REF")
    try:
        args = p.parse_args(argv)
        root = os.path.abspath(args.root)
        if not os.path.isdir(root):
            raise Fail("--root is not a folder")
        charter = os.path.abspath(args.charter or os.path.join(root, "governance", "charter"))
        if not os.path.isdir(charter):
            raise Fail("--charter is not a folder")
        ids, items, dups = load_charter(charter, root)
        if args.where is not None:
            return where(args.where, ids, items)
        return scan(args, root, charter, ids, items, dups)
    except Fail as e:
        print("charter_check: %s" % e, file=sys.stderr)
        return 2
    except (OSError, ValueError) as e:
        print("charter_check: %s" % type(e).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
