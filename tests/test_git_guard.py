"""Acceptance tests for tools/git_guard.py
(specs/0.18-agent-sandbox.md section 5.4.1 part 2, criteria 37 and 38; card 0.18).

Run from the workspace root:

    python3 -m unittest discover -s claude-library/tests

Standard library only. Every test builds a throwaway workshop in a new
temporary folder: <world>/root holding repositories made with the real git
(outside the guard, with no operator git configuration), and
<world>/root/operator holding starlight.config.json and agent-env/ with a copy
of git_guard.py. The guard always runs as that copy, as the operator would
(`python3 -I <operator>/agent-env/git_guard.py ...`), so it finds the root from
its own location. No test reads the real operator/ folder, the real
repositories or HOME.

Pinned by these tests (spec 0.18 section 5.4.1 leaves them open):
- The record is <paths.operator>/agent-env/git-guard.json.
- Each failing part of `check` is one output line that names the repository
  folder name and the part (`config`, `hook`, `.git`, `commondir`,
  `modules`), or `workshop root` for a root entry. Matching ignores case.
- Every run starts the guard copy through a wrapper script that runs the copy
  with runpy, so the copy still finds the root from its own location.
  Criterion 38's faked listings use the same wrapper to replace os.listdir
  for one folder (the spec names os.listdir).

The guard never starts a process. The wrapper replaces subprocess.Popen,
os.system, os.popen, os.exec*, os.spawn*, os.posix_spawn*, os.fork and
os.forkpty, and the same names in the posix module (posix.system,
posix.fork, ...), which a direct `import posix` would reach: each writes a
marker file naming the call and raises OSError, so any program counts, by
name or absolute path, git or not. It also replaces
_posixsubprocess.fork_exec, but that catches only a direct call: subprocess
binds its own reference to fork_exec when it is imported, so every
subprocess call is caught by the Popen trap instead. A fake `git` that
writes a marker also stands first on PATH. Every test checks both markers
are absent.

Review carry-overs L3 and L4 (card 0.18, after f70e664):
- An OSError from os.listdir or from hashing a file (the root, a .git
  folder, .git/hooks, .git/config, a hook file) makes record and check
  refuse: exit 2, a message, no traceback, the record unchanged. A listing
  fault is faked by the wrapper ({folder: {"raise": "EACCES"}}); a file that
  cannot be hashed is a real mode 000 file.
- check without names reports a new folder whose .git is a file or a
  symlink as "<folder>: .git is not a folder" (exit 1, a failing part), not
  as "not in the record".
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_REL = "tools/git_guard.py"
TOOL = os.path.join(LIBRARY, TOOL_REL)
TIMEOUT = 60
# In every fixture config and hook. It must never appear in the guard's output.
CONTENT = "GUARD-FIXTURE-CONTENT-never-printed"

_WRAPPER = '''import os, runpy, sys
import subprocess
_real_listdir = os.listdir
_FAKES = %(fakes)r
_MARKER = %(marker)r
_real_open = open


def _trap(name):
    def refuse(*args, **kwargs):
        with _real_open(_MARKER, "a", encoding="utf-8") as f:
            f.write(name + "\\n")
        raise OSError("the guard tried to start a process with " + name)
    return refuse


subprocess.Popen = _trap("subprocess.Popen")
try:
    import _posixsubprocess
    _posixsubprocess.fork_exec = _trap("_posixsubprocess.fork_exec")
except ImportError:
    pass
import posix
for _name in ("system", "popen", "fork", "forkpty", "posix_spawn", "posix_spawnp",
              "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
              "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe"):
    for _module in (os, posix):
        if hasattr(_module, _name):
            setattr(_module, _name, _trap(_module.__name__ + "." + _name))


def _listdir(path="."):
    if isinstance(path, (int, bytes)):
        return _real_listdir(path)
    spec = _FAKES.get(os.path.realpath(os.fsdecode(path)))
    names = _real_listdir(path)
    if spec is None:
        return names
    if "raise" in spec:
        import errno
        code = getattr(errno, spec["raise"])
        raise OSError(code, os.strerror(code), path)
    renamed = [spec.get("rename", {}).get(n, n) for n in names]
    return renamed + [n for n in spec.get("add", []) if n not in renamed]


os.listdir = _listdir
sys.argv = [%(tool)r] + sys.argv[1:]
runpy.run_path(%(tool)r, run_name="__main__")
'''


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def remove(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


class GitGuardTest(unittest.TestCase):

    maxDiff = None

    def setUp(self):
        if not os.path.isfile(TOOL):
            raise AssertionError("git_guard.py not found at %s (spec 0.18 section 5.4.1 part 2)" % TOOL_REL)
        self.world = os.path.realpath(tempfile.mkdtemp(prefix="gg-"))
        self.addCleanup(shutil.rmtree, self.world, True)
        self.root = os.path.join(self.world, "root")
        self.operator = os.path.join(self.root, "operator")
        self.out = os.path.join(self.operator, "agent-env")
        self.guard = os.path.join(self.out, "git_guard.py")
        self.record_file = os.path.join(self.out, "git-guard.json")
        os.makedirs(self.out)
        shutil.copy2(TOOL, self.guard)
        os.chmod(self.guard, 0o644)
        write(os.path.join(self.operator, "starlight.config.json"), json.dumps({
            "schemaVersion": 1, "githubMode": "agent",
            "git": {"authorName": "Starlight Test Agent",
                    "authorEmail": "0+starlight-test-agent@users.noreply.github.com"},
            "paths": {"root": self.root, "operator": self.operator, "base": os.path.join(self.world, "base"),
                      "home": os.path.join(self.world, "starlight-home"),
                      "secrets": os.path.join(self.world, "secrets"),
                      "secretsFile": os.path.join(self.world, "secrets", "test.secrets.env")},
        }, indent=2) + "\n")
        # The guard never starts a process: this git only leaves a marker, and the wrapper traps the rest.
        self.fakebin = os.path.join(self.world, "fakebin")
        self.git_marker = os.path.join(self.world, "fake-git-ran")
        self.process_marker = os.path.join(self.world, "process-started")
        write(os.path.join(self.fakebin, "git"), "#!/bin/sh\ntouch '%s'\nexit 1\n" % self.git_marker, 0o755)
        # The workshop also holds folders that are not repositories.
        os.makedirs(os.path.join(self.root, ".cache"))
        os.makedirs(os.path.join(self.root, "plain"))
        self.r1 = self.make_repo(os.path.join(self.root, "r1"))
        self.r2 = self.make_repo(os.path.join(self.root, "r2"))
        self.wrappers = 0

    def tearDown(self):
        self.assertFalse(os.path.exists(self.git_marker), "the guard started git")
        started = read_bytes(self.process_marker).decode() if os.path.exists(self.process_marker) else ""
        self.assertEqual(started, "", "the guard started a process: %s" % started.split())

    # ----- the world --------------------------------------------------------

    def git_env(self):
        drop = ("GIT_", "GH_", "GITHUB_", "SSH_", "CLAUDE", "STARLIGHT_", "XDG_")
        env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
        env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "LANG": "C", "LC_ALL": "C",
                    "HOME": os.path.join(self.world, "home")})
        return env

    def make_repo(self, path):
        """A repository made by the real git, with the template hooks, and the fixture marker in its config."""
        subprocess.run(["git", "init", "-q", path], env=self.git_env(), check=True, capture_output=True,
                       timeout=TIMEOUT)
        with open(os.path.join(path, ".git", "config"), "a", encoding="utf-8") as f:
            f.write("# %s\n" % CONTENT)
        hooks = os.path.join(path, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        write(os.path.join(hooks, "pre-commit.sample"), "#!/bin/sh\n# %s\nexit 0\n" % CONTENT, 0o755)
        return path

    def env(self):
        env = self.git_env()
        env["PATH"] = self.fakebin + os.pathsep + env.get("PATH", "")
        return env

    def run_guard(self, *args, fakes=None):
        """The guard copy, started as the operator starts it (python3 -I ...), through the wrapper that traps
        every process start; with `fakes`, the wrapper also fakes os.listdir for the given folders
        (criterion 38)."""
        self.wrappers += 1
        script = os.path.join(self.world, "guard-wrapper-%d.py" % self.wrappers)
        write(script, _WRAPPER % {"fakes": fakes or {}, "tool": self.guard, "marker": self.process_marker})
        r = subprocess.run([sys.executable, "-I", script] + list(args), cwd=self.world, env=self.env(),
                           capture_output=True, text=True, timeout=TIMEOUT)
        self.assertNotIn(CONTENT, r.stdout + r.stderr, "the guard printed file content")
        return r

    def record(self, *names, fakes=None):
        return self.run_guard("record", *names, fakes=fakes)

    def check(self, *names, fakes=None):
        return self.run_guard("check", *names, fakes=fakes)

    def record_ok(self, *names):
        r = self.record(*names)
        self.assertEqual(r.returncode, 0, "record failed: " + r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(self.record_file), "no record at <operator>/agent-env/git-guard.json")

    def record_bytes(self):
        return read_bytes(self.record_file) if os.path.exists(self.record_file) else None

    def assert_line(self, r, *words, label=""):
        """Some output line holds every word (case ignored)."""
        lines = [l.lower() for l in (r.stdout + r.stderr).splitlines()]
        self.assertTrue([l for l in lines if all(w.lower() in l for w in words)],
                        "%s: no line naming %s in %r" % (label, " and ".join(words), r.stdout + r.stderr))

    def assert_check_fails(self, label, *words, names=(), fakes=None):
        r = self.check(*names, fakes=fakes)
        self.assertEqual(r.returncode, 1, "%s: %s" % (label, r.stdout + r.stderr))
        self.assert_line(r, *words, label=label)

    def assert_record_refused(self, label, fakes=None, names=()):
        before = self.record_bytes()
        r = self.record(*names, fakes=fakes)
        self.assertEqual(r.returncode, 2, "%s: %s" % (label, r.stdout + r.stderr))
        self.assertEqual(self.record_bytes(), before, "%s: record changed the record file" % label)

    def remove_root_entries(self):
        for n in os.listdir(self.root):
            if n.casefold() in (".git", "head"):
                remove(os.path.join(self.root, n))

    def git_folder_elsewhere(self, name, config_line):
        """A git folder made outside the root, with a config of its own. Returns its .git path."""
        repo = self.make_repo(os.path.join(self.world, name))
        with open(os.path.join(repo, ".git", "config"), "a", encoding="utf-8") as f:
            f.write("# %s\n" % config_line)
        return os.path.join(repo, ".git")

    def root_entry_cases(self):
        """(label, build) for every root entry other than the exact placeholder pair (criteria 37, 38)."""
        root = self.root
        missing = os.path.join(self.world, "no-such-target")

        def git_dir_with_file():
            os.mkdir(os.path.join(root, ".git"))
            write(os.path.join(root, ".git", "x"), "")

        def gitfile():
            write(os.path.join(root, ".git"), "gitdir: %s\n" % os.path.join(self.world, "elsewhere.git"))

        def git_renamed_in():
            os.rename(self.git_folder_elsewhere("outside", "outside"), os.path.join(root, ".git"))

        return [
            ("a .git folder holding one empty file", git_dir_with_file),
            ("a gitfile", gitfile),
            ("a git folder renamed in from outside the root", git_renamed_in),
            ("a HEAD file of one byte", lambda: write(os.path.join(root, "HEAD"), "x")),
            ("a dangling symlink named .git", lambda: os.symlink(missing, os.path.join(root, ".git"))),
            ("a dangling symlink named HEAD", lambda: os.symlink(missing, os.path.join(root, "HEAD"))),
            ("an empty .git folder alone", lambda: os.mkdir(os.path.join(root, ".git"))),
            ("an empty HEAD file alone", lambda: write(os.path.join(root, "HEAD"), "")),
        ]

    # 37 --------------------------------------------------------------------
    def test_ac37a_record_then_check_passes(self):
        self.record_ok()
        self.assertEqual(stat.S_IMODE(os.stat(self.record_file).st_mode), 0o600)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for names in (("r1",), ("r1", "r2")):
            r = self.check(*names)
            self.assertEqual(r.returncode, 0, "%s: %s" % (names, r.stdout + r.stderr))

    def test_ac37b_check_finds_a_changed_repository(self):
        hooks = os.path.join(self.r1, ".git", "hooks")
        config = os.path.join(self.r1, ".git", "config")
        sample = os.path.join(hooks, "pre-commit.sample")

        def config_one_byte():
            data = read_bytes(config)
            with open(config, "wb") as f:
                f.write(data[:-1] + (b"\t" if data[-1:] != b"\t" else b" "))

        def hook_added():
            write(os.path.join(hooks, "pre-push"), "#!/bin/sh\n# %s\n" % CONTENT, 0o755)

        def hook_changed():
            with open(sample, "a", encoding="utf-8") as f:
                f.write("#")

        def hook_symlink():
            target = os.path.join(self.world, "hook-target")
            shutil.copy2(sample, target)
            os.remove(sample)
            os.symlink(target, sample)

        def gitfile():
            away = os.path.join(self.world, "r1-away.git")
            os.rename(os.path.join(self.r1, ".git"), away)
            write(os.path.join(self.r1, ".git"), "gitdir: %s\n" % away)

        def symlink_to_git_folder():
            away = os.path.join(self.world, "r1-away.git")
            os.rename(os.path.join(self.r1, ".git"), away)
            os.symlink(away, os.path.join(self.r1, ".git"))

        def swapped():
            os.rename(os.path.join(self.r1, ".git"), os.path.join(self.world, "r1-away.git"))
            os.rename(self.git_folder_elsewhere("other", "a different config"), os.path.join(self.r1, ".git"))

        cases = (("config changed by one byte", config_one_byte, "config"),
                 ("a hook added", hook_added, "hook"),
                 ("a hook removed", lambda: os.remove(sample), "hook"),
                 ("a hook changed", hook_changed, "hook"),
                 ("a hook made a symlink", hook_symlink, "hook"),
                 (".git replaced by a gitfile", gitfile, ".git"),
                 (".git replaced by a symlink to a git folder", symlink_to_git_folder, ".git"),
                 (".git swapped for another git folder with a different config", swapped, "config"),
                 (".git/commondir created", lambda: write(os.path.join(self.r1, ".git", "commondir"), "x\n"),
                  "commondir"),
                 (".git/modules created", lambda: os.mkdir(os.path.join(self.r1, ".git", "modules")), "modules"))
        for label, change, part in cases:
            with self.subTest(label):
                remove(self.r1)
                for leftover in ("r1-away.git", "other", "hook-target"):
                    remove(os.path.join(self.world, leftover))
                self.make_repo(self.r1)
                self.record_ok()
                change()
                self.assert_check_fails(label, "r1", part)
                self.assert_check_fails(label + " (named)", "r1", part, names=("r1",))

    def test_ac37c_check_finds_a_root_entry(self):
        for label, build in self.root_entry_cases():
            with self.subTest(label):
                self.remove_root_entries()
                remove(os.path.join(self.world, "outside"))
                self.record_ok()
                build()
                self.assert_check_fails(label, "workshop root")
                self.assert_check_fails(label + " (named)", "workshop root", names=("r1",))

    def test_ac37d_record_or_repository_problems_exit_2(self):
        with self.subTest("no record"):
            r = self.check()
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        with self.subTest("an invalid record"):
            write(self.record_file, "{not json\n", 0o600)
            r = self.check()
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            os.remove(self.record_file)
        with self.subTest("a found repository not in the record"):
            self.record_ok("r1")
            r = self.check()
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        with self.subTest("a named repository not in the record"):
            r = self.check("r2")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            r = self.check("no-such-repo")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_ac37e_record_refuses_and_writes_nothing(self):
        gitdir = os.path.join(self.r2, ".git")
        repo_cases = (
            (".git not a real folder (a gitfile)",
             lambda: (os.rename(gitdir, os.path.join(self.world, "r2-away.git")),
                      write(gitdir, "gitdir: %s\n" % os.path.join(self.world, "r2-away.git")))),
            (".git/commondir exists", lambda: write(os.path.join(gitdir, "commondir"), "x\n")),
            (".git/modules exists", lambda: os.mkdir(os.path.join(gitdir, "modules"))),
        )
        for with_record in (False, True):
            for label, change in repo_cases:
                with self.subTest(label, record_before=with_record):
                    self.remove_root_entries()
                    remove(self.r2)
                    remove(os.path.join(self.world, "r2-away.git"))
                    self.make_repo(self.r2)
                    remove(self.record_file)
                    if with_record:
                        self.record_ok()
                    change()
                    self.assert_record_refused(label)
            remove(self.r2)
            self.make_repo(self.r2)
            for label, build in self.root_entry_cases():
                with self.subTest("root: " + label, record_before=with_record):
                    self.remove_root_entries()
                    remove(os.path.join(self.world, "outside"))
                    remove(self.record_file)
                    if with_record:
                        self.record_ok()
                    build()
                    self.assert_record_refused(label)
                    self.assert_record_refused(label + " (named)", names=("r1",))

    def test_ac37f_record_of_one_repository_keeps_the_others(self):
        self.record_ok()
        with open(self.record_file, encoding="utf-8") as f:
            before = f.read()
        with open(os.path.join(self.r2, ".git", "config"), "a", encoding="utf-8") as f:
            f.write("# r2 changed after the record\n")
        write(os.path.join(self.r1, ".git", "hooks", "pre-push"), "#!/bin/sh\n", 0o755)
        self.record_ok("r1")
        with open(self.record_file, encoding="utf-8") as f:
            after = f.read()
        self.assertNotEqual(after, before, "record r1 did not update r1")

        def entry_of(text, name):
            """The record's entry for `name`, as JSON text (the layout is the tool's)."""
            data = json.loads(text)
            found = [json.dumps(v, sort_keys=True) for k, v in (data.items() if isinstance(data, dict) else [])
                     if k == name]
            for v in (data.values() if isinstance(data, dict) else []):
                if isinstance(v, dict) and name in v:
                    found.append(json.dumps(v[name], sort_keys=True))
            self.assertEqual(len(found), 1, "cannot find one entry for %s in the record" % name)
            return found[0]
        self.assertEqual(entry_of(after, "r2"), entry_of(before, "r2"), "record r1 changed the entry of r2")
        r = self.check("r1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_check_fails("r2 still changed", "r2", "config", names=("r2",))

    # 38 --------------------------------------------------------------------
    def test_ac38a_case_variants_at_the_root(self):
        cases = ((".GIT, an empty folder", lambda: os.mkdir(os.path.join(self.root, ".GIT")), None),
                 ("head, an empty file", lambda: write(os.path.join(self.root, "head"), ""), None),
                 ("only the faked listing holds .GIT", lambda: None, {self.root: {"add": [".GIT"]}}),
                 ("only the faked listing holds head", lambda: None, {self.root: {"add": ["head"]}}))
        for label, build, fakes in cases:
            with self.subTest(label):
                self.remove_root_entries()
                remove(self.record_file)
                build()
                self.assert_record_refused(label, fakes=fakes)
                self.assertIsNone(self.record_bytes(), "%s: a record was written" % label)
                self.remove_root_entries()
                self.record_ok()
                build()
                self.assert_check_fails(label, "workshop root", fakes=fakes)

    def test_ac38b_case_variants_in_a_repository(self):
        gitdir = os.path.join(self.r1, ".git")
        for name, part in (("COMMONDIR", "commondir"), ("MODULES", "modules")):
            for how in ("real", "listing"):
                with self.subTest(name=name, how=how):
                    remove(self.r1)
                    self.make_repo(self.r1)
                    remove(self.record_file)
                    if how == "real":
                        def build():
                            os.mkdir(os.path.join(gitdir, name))
                        fakes = None
                    else:
                        def build():
                            pass
                        fakes = {gitdir: {"add": [name]}}
                    build()
                    self.assert_record_refused(name, fakes=fakes)
                    if how == "real":
                        os.rmdir(os.path.join(gitdir, name))
                    self.record_ok()
                    build()
                    self.assert_check_fails(name, "r1", part, fakes=fakes)

    def placeholders(self):
        os.mkdir(os.path.join(self.root, ".git"))
        write(os.path.join(self.root, "HEAD"), "")

    def assert_placeholders_untouched(self):
        git, head = os.path.join(self.root, ".git"), os.path.join(self.root, "HEAD")
        self.assertFalse(os.path.islink(git) or os.path.islink(head))
        self.assertTrue(os.path.isdir(git) and os.path.isfile(head))
        self.assertEqual((os.listdir(git), os.path.getsize(head)), ([], 0))

    def test_ac38c_the_placeholder_pair_is_accepted(self):
        self.placeholders()
        self.record_ok()
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.check("r1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_placeholders_untouched()

    def test_ac38d_one_placeholder_alone_is_refused(self):
        for keep in (".git", "HEAD"):
            with self.subTest("only " + keep):
                self.remove_root_entries()
                remove(self.record_file)
                self.placeholders()
                remove(os.path.join(self.root, ".git" if keep == "HEAD" else "HEAD"))
                self.assert_record_refused("only " + keep)
                self.remove_root_entries()
                self.record_ok()
                self.placeholders()
                remove(os.path.join(self.root, ".git" if keep == "HEAD" else "HEAD"))
                self.assert_check_fails("only " + keep, "workshop root")
            with self.subTest("a pair recorded cleanly, then %s removed" % ("HEAD" if keep == ".git" else ".git")):
                self.remove_root_entries()
                remove(self.record_file)
                self.placeholders()
                self.record_ok()
                remove(os.path.join(self.root, ".git" if keep == "HEAD" else "HEAD"))
                self.assert_check_fails("one placeholder removed", "workshop root")

    def test_ac38e_near_misses_of_the_placeholder_pair_are_refused(self):
        root = self.root
        empty_dir = os.path.join(self.world, "empty-dir-target")
        empty_file = os.path.join(self.world, "empty-file-target")
        os.makedirs(empty_dir)
        write(empty_file, "")

        def git_dir():
            os.mkdir(os.path.join(root, ".git"))

        def head_file():
            write(os.path.join(root, "HEAD"), "")

        variants = (
            ("<root>/.git holding one empty file",
             lambda: (git_dir(), write(os.path.join(root, ".git", "x"), ""), head_file()), None),
            ("<root>/HEAD holding one byte", lambda: (git_dir(), write(os.path.join(root, "HEAD"), "x")), None),
            ("<root>/.git a symlink to an empty folder",
             lambda: (os.symlink(empty_dir, os.path.join(root, ".git")), head_file()), None),
            ("<root>/HEAD a symlink to an empty file",
             lambda: (git_dir(), os.symlink(empty_file, os.path.join(root, "HEAD"))), None),
            ("an empty folder named HEAD", lambda: (git_dir(), os.mkdir(os.path.join(root, "HEAD"))), None),
            ("an empty file named .git", lambda: (write(os.path.join(root, ".git"), ""), head_file()), None),
            ("the placeholders listed as .GIT and HEAD", lambda: self.placeholders(),
             {root: {"rename": {".git": ".GIT"}}}),
            ("the placeholders listed as .git and Head", lambda: self.placeholders(),
             {root: {"rename": {"HEAD": "Head"}}}),
        )
        for label, build, fakes in variants:
            with self.subTest(label):
                self.remove_root_entries()
                remove(self.record_file)
                self.record_ok()
                build()
                self.assert_check_fails(label, "workshop root", fakes=fakes)
                self.assert_record_refused(label, fakes=fakes)

        for label, grow in (("<root>/.git gains a file", lambda: write(os.path.join(root, ".git", "x"), "")),
                            ("<root>/HEAD gains a byte", lambda: write(os.path.join(root, "HEAD"), "x"))):
            with self.subTest("a recorded placeholder pair: " + label):
                self.remove_root_entries()
                remove(self.record_file)
                self.placeholders()
                self.record_ok()
                grow()
                self.assert_check_fails(label, "workshop root")


    # Review carry-overs L3 and L4 (after f70e664) -----------------------------
    def test_l3_wrapper_traps_posix_directly(self):
        """The trap covers `import posix` too (a fixture check: it must pass before and after the fix)."""
        script = os.path.join(self.world, "posix-probe.py")
        write(script, "import posix\ntry:\n    posix.system('true')\nexcept OSError:\n    pass\n"
                      "try:\n    posix.fork()\nexcept OSError:\n    pass\n")
        saved, self.guard = self.guard, script
        try:
            self.run_guard()
        finally:
            self.guard = saved
        self.assertEqual(read_bytes(self.process_marker).decode().split(), ["posix.system", "posix.fork"])
        os.remove(self.process_marker)

    def assert_refused_cleanly(self, r, label, name=None):
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 2, "%s: %s" % (label, out))
        self.assertNotIn("Traceback", out, "%s: a traceback instead of a refusal" % label)
        self.assertTrue(out.strip(), "%s: no message" % label)
        if name:
            self.assertIn(name, out, "%s: the message does not name %s" % (label, name))

    def os_error_cases(self):
        """(label, repository named or None, listing fakes, files made mode 000)."""
        git = os.path.join(self.r1, ".git")
        hook = os.path.join(git, "hooks", "pre-commit.sample")
        return (("os.listdir of the root fails", None, {self.root: {"raise": "EACCES"}}, ()),
                ("os.listdir of r1/.git fails", "r1", {git: {"raise": "EACCES"}}, ()),
                ("os.listdir of r1/.git/hooks fails", "r1", {os.path.join(git, "hooks"): {"raise": "EACCES"}}, ()),
                ("r1/.git/config cannot be hashed", "r1", None, (os.path.join(git, "config"),)),
                ("a hook file in r1 cannot be hashed", "r1", None, (hook,)))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "mode 000 does not stop root")
    def test_l3_os_errors_refuse_without_a_traceback(self):
        for label, name, fakes, locked in self.os_error_cases():
            for command in ("check", "record"):
                for names in ((), (name,)) if name else ((),):
                    with self.subTest(label, command=command, names=names):
                        remove(self.record_file)
                        self.record_ok()
                        before = self.record_bytes()
                        modes = [(path, stat.S_IMODE(os.stat(path).st_mode)) for path in locked]
                        for path, _ in modes:
                            os.chmod(path, 0)
                        try:
                            r = self.run_guard(command, *names, fakes=fakes)
                        finally:
                            for path, mode in modes:
                                os.chmod(path, mode)
                        self.assert_refused_cleanly(r, "%s (%s %s)" % (label, command, " ".join(names)), name)
                        self.assertEqual(self.record_bytes(), before, "%s: the record file changed" % label)

    def test_l4_new_folder_with_a_git_file_is_not_a_folder(self):
        new = os.path.join(self.root, "newcomer")
        for kind in ("file", "symlink"):
            with self.subTest(kind):
                remove(new)
                remove(self.record_file)
                self.record_ok()
                os.makedirs(new)
                if kind == "file":
                    write(os.path.join(new, ".git"), "gitdir: %s\n" % os.path.join(self.world, "elsewhere.git"))
                else:
                    os.symlink(os.path.join(self.r1, ".git"), os.path.join(new, ".git"))
                r = self.check()
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 1, "%s: %s" % (kind, out))
                self.assert_line(r, "newcomer", ".git is not a folder", label=kind)
                self.assertNotIn("not in the record", out.lower(), "%s: reported as not in the record" % kind)


if __name__ == "__main__":
    unittest.main()
