"""Parity of the three copies of the root entry test
(specs/0.18-agent-sandbox.md section 5.4.1 part 1, criteria 36 to 38; card 0.18, review carry-over L5).

Run from the workspace root:

    python3 -m unittest discover -s claude-library/tests

Standard library only. agent_env.py (root_entry), git_guard.py (root_entry)
and sandbox_probe.py (root_state) each hold their own copy of the root entry
test, because each must run on its own. This test loads the three modules
(none has import-time side effects) and runs them on the same throwaway root
worlds, built in a new temporary folder. For every world the three must agree:
agent_env and git_guard return None, and sandbox_probe returns "none" or
"pair", for exactly the same worlds, and otherwise all three give the same
reason. Faked listings replace os.listdir for the whole call, as criterion 38
does, so the result does not depend on the volume's case rule. No test reads
the real workshop.
"""

import contextlib
import errno
import importlib.util
import os
import shutil
import tempfile
import unittest
from unittest import mock

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name):
    path = os.path.join(LIBRARY, "tools", name + ".py")
    spec = importlib.util.spec_from_file_location(name + "_parity_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class RootEntryParityTest(unittest.TestCase):

    maxDiff = None

    def setUp(self):
        self.world = os.path.realpath(tempfile.mkdtemp(prefix="rep-"))
        self.addCleanup(shutil.rmtree, self.world, True)
        self.root = os.path.join(self.world, "root")
        self.copies = {"agent_env": load("agent_env").root_entry,
                       "git_guard": load("git_guard").root_entry}
        self.probe_state = load("sandbox_probe").root_state

    def worlds(self):
        """(label, expected probe state, build(root), listing fake or None). A fake is
        {"rename": {...}, "add": [...]} or {"raise": errno name} for os.listdir of the root."""
        root_ = lambda root, *p: os.path.join(root, *p)
        missing = os.path.join(self.world, "no-such-target")
        empty_dir = os.path.join(self.world, "empty-dir-target")
        empty_file = os.path.join(self.world, "empty-file-target")

        def git_dir(root):
            os.mkdir(root_(root, ".git"))

        def head_file(root, text=""):
            write(root_(root, "HEAD"), text)

        def pair(root):
            git_dir(root)
            head_file(root)

        def targets():
            os.makedirs(empty_dir, exist_ok=True)
            write(empty_file, "")

        return [
            ("an empty root", "none", lambda root: None, None),
            ("a repository folder only", "none",
             lambda root: (os.mkdir(root_(root, "r1")), os.mkdir(root_(root, "r1", ".git"))), None),
            ("the placeholder pair", "pair", pair, None),
            ("a .git folder holding one empty file", "entry",
             lambda root: (git_dir(root), write(root_(root, ".git", "x"), "")), None),
            ("a .git file of one byte", "entry", lambda root: write(root_(root, ".git"), "x"), None),
            ("a gitfile", "entry", lambda root: write(root_(root, ".git"), "gitdir: %s\n" % missing), None),
            ("a HEAD file of one byte", "entry", lambda root: head_file(root, "x"), None),
            ("a HEAD folder holding one empty file", "entry",
             lambda root: (os.mkdir(root_(root, "HEAD")), write(root_(root, "HEAD", "x"), "")), None),
            ("a dangling symlink named .git", "entry", lambda root: os.symlink(missing, root_(root, ".git")), None),
            ("a dangling symlink named HEAD", "entry", lambda root: os.symlink(missing, root_(root, "HEAD")), None),
            ("an empty .git folder alone", "entry", git_dir, None),
            ("an empty HEAD file alone", "entry", head_file, None),
            ("<root>/.git holding one empty file, with HEAD", "entry",
             lambda root: (pair(root), write(root_(root, ".git", "x"), "")), None),
            ("<root>/HEAD holding one byte, with .git", "entry", lambda root: (git_dir(root), head_file(root, "x")),
             None),
            ("<root>/.git a symlink to an empty folder", "entry",
             lambda root: (targets(), os.symlink(empty_dir, root_(root, ".git")), head_file(root)), None),
            ("<root>/HEAD a symlink to an empty file", "entry",
             lambda root: (targets(), git_dir(root), os.symlink(empty_file, root_(root, "HEAD"))), None),
            ("an empty folder named HEAD", "entry", lambda root: (git_dir(root), os.mkdir(root_(root, "HEAD"))), None),
            ("an empty file named .git", "entry", lambda root: (write(root_(root, ".git"), ""), head_file(root)), None),
            (".GIT, an empty folder", "entry", lambda root: os.mkdir(root_(root, ".GIT")), None),
            ("head, an empty file", "entry", lambda root: write(root_(root, "head"), ""), None),
            ("only the listing holds .GIT", "entry", lambda root: None, {"add": [".GIT"]}),
            ("only the listing holds head", "entry", lambda root: None, {"add": ["head"]}),
            ("the pair listed as .GIT and HEAD", "entry", pair, {"rename": {".git": ".GIT"}}),
            ("the pair listed as .git and Head", "entry", pair, {"rename": {"HEAD": "Head"}}),
            ("the pair plus a listed .GIT", "entry", pair, {"add": [".GIT"]}),
            ("the root cannot be listed", "entry", lambda root: None, {"raise": "EACCES"}),
        ]

    def listdir_fake(self, fake):
        real = os.listdir

        def listdir(path="."):
            if isinstance(path, (int, bytes)) or os.path.realpath(os.fsdecode(path)) != self.root:
                return real(path)
            if "raise" in fake:
                code = getattr(errno, fake["raise"])
                raise PermissionError(code, os.strerror(code), path)
            names = [fake.get("rename", {}).get(n, n) for n in real(path)]
            return names + [n for n in fake.get("add", []) if n not in names]
        return listdir

    def answers(self, fake):
        with mock.patch.object(os, "listdir", self.listdir_fake(fake)) if fake else contextlib.nullcontext():
            got = {name: fn(self.root) for name, fn in self.copies.items()}
            state, reason = self.probe_state(self.root)
        return got, state, reason

    def test_the_three_copies_agree(self):
        seen = set()
        for label, expected, build, fake in self.worlds():
            with self.subTest(label):
                shutil.rmtree(self.root, ignore_errors=True)
                os.mkdir(self.root)
                build(self.root)
                got, state, reason = self.answers(fake)
                self.assertEqual(state, expected, "%s: sandbox_probe.root_state says %s (%s)" % (label, state, reason))
                probe = None if state in ("none", "pair") else reason
                self.assertEqual(got, {name: probe for name in got},
                                 "%s: the copies disagree (sandbox_probe: %r)" % (label, probe))
                if expected == "entry":
                    self.assertTrue(probe, "%s: no reason given" % label)
                    self.assertNotIn(self.world, probe, "%s: the reason holds a path" % label)
                seen.add(expected)
        self.assertEqual(seen, {"none", "pair", "entry"}, "fixture: not every kind of world was built")


if __name__ == "__main__":
    unittest.main()
