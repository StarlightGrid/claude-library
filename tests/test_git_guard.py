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

Fourth amendment (spec 0.18 section 5.4.2, criteria 39 to 43):
- The finding lines are matched exactly (after stripping), as the spec
  words them. "Refused" means check, after a clean record, exits 1 with the
  line, and record exits 2 with the record byte-identical.
- The wrapper also fakes os.scandir (renamed entries keep the real entry's
  type; added ones are backed by an empty file), logs every os.scandir call,
  can fake os.path.realpath for given paths, and can patch guard globals
  in-process (MAX_DEPTH, MAX_ENTRIES; "@sha1-raises" replaces the guard's
  `hashlib` with one whose sha1 raises, the "patched helper" of criterion
  41). Pinned: the guard reaches SHA-1 through its module-level `hashlib`,
  and lists nothing inside a top .git with os.scandir (criterion 40 checks
  the scandir log); listings inside .git use os.listdir as today.
- The `walked <n> entries in <s> s` line is the last line of stdout.
- Index files are written byte by byte by the tests (versions 2, 3, 4), and
  (review, after 52581bf) also by the real git as a fixture tool: version 3
  by `git add -N`, version 4 by `update-index --index-version 4`, and a
  split index by `update-index --split-index` (criterion 41's own wording).
- Ruling (a): a symlink whose target is inside the root is os.stat'ed too;
  a self-loop or an ELOOP chain inside the root gives
  `cannot read: <path> (<error class>)`, a dangling target inside the root
  and `a/self -> ..` still pass (decision 28).
- Every planted core.fsmonitor would only touch a marker in the world; each
  test asserts it is absent. Git fixtures run with GIT_CONFIG_GLOBAL=/dev/null,
  GIT_CONFIG_NOSYSTEM=1 and GIT_CEILING_DIRECTORIES at the world.
- Existing tests (section 10, "Existing tests that change"): the criterion 37
  rename worlds already keep the renamed-away and renamed-in folders in the
  world, outside its root, so they produce no nested .git or bare-shaped
  line; no existing test asserts exact output; no fixture under the root
  holds a symlink leaving it.

Fifth amendment (spec 0.18 5.4.2 items 5, 7 and 8, criteria 46 to 48):
- Every guard run gets env(): git_env() with EVERY name starting with GIT_
  removed, plus only self.guard_extra_env (criterion 47, test hermeticity);
  the fixture git keeps its own GIT_CONFIG_GLOBAL=/dev/null environment.
- A folder holding names folding to `head` and `commondir` is
  `bare-shaped folder: <path relative to root>` (no `<repo>:` prefix); a
  FIFO commondir proves the guard never opens it. No existing fixture under
  the root holds HEAD next to commondir outside a top .git.
- `environment sets <NAME>` lines are sorted; the value never appears.
- `<repo>: operation in progress: <name>` spells the canonical name.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import struct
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
# A made-up object id for gitlinks and replace refs (no object needs to exist).
OID = "0123456789abcdef0123456789abcdef01234567"
# The last line of every check and record run that reached the walks (spec 0.18 5.4.2, "Output").
WALKED = re.compile(r"^walked \d+ entries in \d+(\.\d+)? s$")

_WRAPPER = '''import os, runpy, sys
import json
import subprocess
_real_listdir = os.listdir
_real_scandir = os.scandir
_real_realpath = os.path.realpath
_FAKES = %(fakes)r
_MARKER = %(marker)r
_SCANLOG = %(scanlog)r
_PATCHES = %(patches)r
_REALPATHS = %(realpaths)r
_BACKING = %(backing)r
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


def _raise(spec, path):
    import errno
    code = getattr(errno, spec["raise"])
    raise OSError(code, os.strerror(code), path)


def _listdir(path="."):
    if isinstance(path, (int, bytes)):
        return _real_listdir(path)
    spec = _FAKES.get(_real_realpath(os.fsdecode(path)))
    if spec is not None and "raise" in spec:
        _raise(spec, path)
    names = _real_listdir(path)
    if spec is None:
        return names
    renamed = [spec.get("rename", {}).get(n, n) for n in names]
    return renamed + [n for n in spec.get("add", []) if n not in renamed]


class _Entry:
    """A DirEntry under another name: everything but the name and path comes from a real entry."""

    def __init__(self, real, name, folder):
        self._real, self.name, self.path = real, name, os.path.join(folder, name)

    def is_dir(self, follow_symlinks=True):
        return self._real.is_dir(follow_symlinks=follow_symlinks)

    def is_file(self, follow_symlinks=True):
        return self._real.is_file(follow_symlinks=follow_symlinks)

    def is_symlink(self):
        return self._real.is_symlink()

    def stat(self, follow_symlinks=True):
        return self._real.stat(follow_symlinks=follow_symlinks)

    def inode(self):
        return self._real.inode()

    def __fspath__(self):
        return self.path


class _Listing:
    def __init__(self, entries):
        self._it = iter(entries)

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass


def _scandir(path="."):
    if isinstance(path, int):
        logged = "<fd>"
    else:
        logged = os.path.abspath(os.fsdecode(path))
    with _real_open(_SCANLOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(logged) + "\\n")
    if isinstance(path, (int, bytes)):
        return _real_scandir(path)
    folder = os.fsdecode(path)
    spec = _FAKES.get(_real_realpath(folder))
    if spec is None:
        return _real_scandir(path)
    if "raise" in spec:
        _raise(spec, path)
    with _real_scandir(path) as it:
        real = list(it)
    out, names = [], []
    for e in real:
        n = spec.get("rename", {}).get(e.name, e.name)
        out.append(e if n == e.name else _Entry(e, n, folder))
        names.append(n)
    backing = None
    for n in spec.get("add", []):
        if n in names:
            continue
        if backing is None:
            with _real_scandir(os.path.dirname(_BACKING)) as it:
                backing = [e for e in it if e.name == os.path.basename(_BACKING)][0]
        out.append(_Entry(backing, n, folder))
    return _Listing(out)


def _realpath(path, *args, **kwargs):
    if not isinstance(path, (int, bytes)) and os.path.abspath(os.fsdecode(path)) in _REALPATHS:
        return _REALPATHS[os.path.abspath(os.fsdecode(path))]
    return _real_realpath(path, *args, **kwargs)


os.listdir = _listdir
os.scandir = _scandir
os.path.realpath = _realpath
sys.argv = [%(tool)r] + sys.argv[1:]
if not _PATCHES:
    runpy.run_path(%(tool)r, run_name="__main__")
else:
    # In-process patches (spec 0.18 5.4.2: "a test may patch them in-process"): load the guard without
    # running it, change its globals, then run its main().
    _g = runpy.run_path(%(tool)r, run_name="git_guard_under_test")["main"].__globals__
    for _k, _v in _PATCHES.items():
        if _k == "@sha1-raises":
            import hashlib as _hashlib

            class _HashlibShim:
                def __getattr__(self, name):
                    return getattr(_hashlib, name)

                def sha1(self, *a, **k):
                    raise RuntimeError("patched helper: sha1")

                def new(self, name, *a, **k):
                    if str(name).lower().replace("-", "") == "sha1":
                        raise RuntimeError("patched helper: sha1")
                    return _hashlib.new(name, *a, **k)
            _g["hashlib"] = _HashlibShim()
        else:
            _g[_k] = _v
    sys.exit(_g["main"]())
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


# ----- hand-written index files (spec 0.18 5.4.2, "Index parsing"; no git) ----------------------------
REGULAR = 0o100644
GITLINK = 0o160000


def ix_varint(v):
    """git's offset varint (the inverse of: v = b & 0x7f; while b & 0x80: b = next; v = ((v + 1) << 7) | ...)."""
    out = [v & 0x7f]
    v >>= 7
    while v:
        v -= 1
        out.append(0x80 | (v & 0x7f))
        v >>= 7
    return bytes(reversed(out))


def ix_entry(path, mode=REGULAR, version=2, prev=b"", extended=False, name_len=None, total_len=None,
             stat_byte=0, strip=None):
    """One index entry. Versions 2 and 3: fixed part, path, NULs to `total_len` (default: the next multiple of
    8 from the real path length, at least one NUL). Version 4: fixed part, varint N (the bytes removed from
    `prev`; `strip` overrides it and then `path` is the whole suffix), suffix, NUL. `stat_byte` fills ctime,
    mtime, dev and ino."""
    flags = (min(len(path), 0xFFF) if name_len is None else name_len) | (0x4000 if extended else 0)
    head = bytes([stat_byte]) * 24 + struct.pack(">I", mode) + b"\0" * 12 + bytes(range(1, 21)) \
        + struct.pack(">H", flags) + (b"\0\0" if extended else b"")
    if version == 4:
        if strip is not None:
            return head + ix_varint(strip) + path + b"\0"
        common = 0
        while common < min(len(prev), len(path)) and prev[common] == path[common]:
            common += 1
        return head + ix_varint(len(prev) - common) + path[common:] + b"\0"
    body = head + path
    length = (len(head) + len(path) + 8) & ~7 if total_len is None else total_len
    return body + b"\0" * (length - len(body))


def ix_extension(signature, data):
    return signature + struct.pack(">I", len(data)) + data


def ix_index(version, entries, extensions=b"", count=None, skip_hash=False, signature=b"DIRC"):
    """Header, the entries (bytes), extensions, and the trailer: SHA-1 of the rest, or 20 zero bytes."""
    body = signature + struct.pack(">II", version, len(entries) if count is None else count) \
        + b"".join(entries) + extensions
    return body + (b"\0" * 20 if skip_hash else hashlib.sha1(body).digest())


def ix_build(version, items, **kwargs):
    """An index of `items` ([(path bytes, mode)]); in version 3 every second entry has the extended flag."""
    entries, prev = [], b""
    for i, (path, mode) in enumerate(items):
        entries.append(ix_entry(path, mode, version, prev, extended=(version == 3 and i % 2 == 1)))
        prev = path
    return ix_index(version, entries, **kwargs)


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
        # Every planted core.fsmonitor (criteria 39 to 43) would only touch this marker; it must stay absent.
        self.fsmonitor_marker = os.path.join(self.world, "fsmonitor-ran")
        self.fsmonitor_cmd = "touch %s" % self.fsmonitor_marker
        self.scan_log = os.path.join(self.world, "scandir.log")
        self.backing = os.path.join(self.world, "fake-entry-backing")
        write(self.backing, "")
        # Strings that must never appear in the guard's output (no absolute path, spec 0.18 5.4.2).
        self.no_print = [self.world]
        # The workshop also holds folders that are not repositories.
        os.makedirs(os.path.join(self.root, ".cache"))
        os.makedirs(os.path.join(self.root, "plain"))
        self.r1 = self.make_repo(os.path.join(self.root, "r1"))
        self.r2 = self.make_repo(os.path.join(self.root, "r2"))
        self.wrappers = 0
        # Variables a criterion 47 test sets in the guard's environment, on top of env().
        self.guard_extra_env = {}

    def tearDown(self):
        self.assertFalse(os.path.exists(self.git_marker), "the guard started git")
        self.assertFalse(os.path.exists(self.fsmonitor_marker), "a planted core.fsmonitor ran")
        started = read_bytes(self.process_marker).decode() if os.path.exists(self.process_marker) else ""
        self.assertEqual(started, "", "the guard started a process: %s" % started.split())

    # ----- the world --------------------------------------------------------

    def git_env(self):
        drop = ("GIT_", "GH_", "GITHUB_", "SSH_", "CLAUDE", "STARLIGHT_", "XDG_")
        env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
        env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "LANG": "C", "LC_ALL": "C",
                    "HOME": os.path.join(self.world, "home"), "GIT_CEILING_DIRECTORIES": self.world})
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
        """The guard's environment (spec 0.18 criterion 47, test hermeticity): git_env() with EVERY name that
        starts with GIT_ removed (the fixture git keeps its own GIT_CONFIG_GLOBAL=/dev/null environment, never
        passed to the guard), plus only the variables under test in self.guard_extra_env."""
        env = {k: v for k, v in self.git_env().items() if not k.startswith("GIT_")}
        env["PATH"] = self.fakebin + os.pathsep + env.get("PATH", "")
        env.update(self.guard_extra_env)
        return env

    def run_guard(self, *args, fakes=None, patches=None, realpaths=None, timeout=TIMEOUT):
        """The guard copy, started as the operator starts it (python3 -I ...), through the wrapper that traps
        every process start; with `fakes`, the wrapper also fakes os.listdir and os.scandir for the given
        folders (criteria 38, 40, 42, 43); `patches` replace guard globals in-process (MAX_DEPTH,
        MAX_ENTRIES, or "@sha1-raises"); `realpaths` fake os.path.realpath for the given paths. Every
        os.scandir call is logged to self.scan_log."""
        self.wrappers += 1
        script = os.path.join(self.world, "guard-wrapper-%d.py" % self.wrappers)
        write(script, _WRAPPER % {"fakes": fakes or {}, "tool": self.guard, "marker": self.process_marker,
                                  "scanlog": self.scan_log, "patches": patches or {},
                                  "realpaths": realpaths or {}, "backing": self.backing})
        r = subprocess.run([sys.executable, "-I", script] + list(args), cwd=self.world, env=self.env(),
                           capture_output=True, text=True, timeout=timeout)
        self.assertNotIn(CONTENT, r.stdout + r.stderr, "the guard printed file content")
        for s in self.no_print:
            self.assertNotIn(s, r.stdout + r.stderr, "the guard printed an absolute path")
        return r

    def record(self, *names, fakes=None, patches=None, realpaths=None):
        return self.run_guard("record", *names, fakes=fakes, patches=patches, realpaths=realpaths)

    def check(self, *names, fakes=None, patches=None, realpaths=None):
        return self.run_guard("check", *names, fakes=fakes, patches=patches, realpaths=realpaths)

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

    def assert_record_refused(self, label, fakes=None, names=(), patches=None, realpaths=None):
        before = self.record_bytes()
        r = self.record(*names, fakes=fakes, patches=patches, realpaths=realpaths)
        self.assertEqual(r.returncode, 2, "%s: %s" % (label, r.stdout + r.stderr))
        self.assertEqual(self.record_bytes(), before, "%s: record changed the record file" % label)
        return r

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

    # ===== fourth amendment, 5.4.2: criteria 39 to 43 ==========================================
    def lines(self, r):
        return [l.strip() for l in (r.stdout + r.stderr).splitlines()]

    def assert_has_line(self, r, expected, label="", fold=False, prefix=False):
        """Some output line equals `expected` (or starts with it, with `prefix`); a tuple means any of them."""
        options = expected if isinstance(expected, tuple) else (expected,)
        norm = (lambda s: s.casefold()) if fold else (lambda s: s)
        got = self.lines(r)
        hits = [l for l in got for e in options
                if (norm(l).startswith(norm(e)) if prefix else norm(l) == norm(e))]
        self.assertTrue(hits, "%s: no line %s%r in %r" % (label, "starting with " if prefix else "", expected, got))

    def assert_no_line(self, r, text, label=""):
        bad = [l for l in self.lines(r) if text in l]
        self.assertFalse(bad, "%s: unexpected line(s) holding %r: %r" % (label, text, bad))

    def assert_refused(self, label, *expected, names=(), fakes=None, patches=None, realpaths=None, fold=False,
                       prefix=False):
        """"Refused" (spec 0.18 section 10, criteria 39 to 45): check, after a clean record made before the
        change, exits 1 with each expected line; record exits 2 with the record byte-identical."""
        r = self.check(*names, fakes=fakes, patches=patches, realpaths=realpaths)
        self.assertEqual(r.returncode, 1, "%s (check): %s" % (label, r.stdout + r.stderr))
        for e in expected:
            self.assert_has_line(r, e, label, fold=fold, prefix=prefix)
        self.assert_record_refused(label, fakes=fakes, names=names, patches=patches, realpaths=realpaths)
        return r

    def assert_passes(self, label, names=(), fakes=None, realpaths=None):
        r = self.check(*names, fakes=fakes, realpaths=realpaths)
        self.assertEqual(r.returncode, 0, "%s: %s" % (label, r.stdout + r.stderr))
        return r

    def scandir_calls(self):
        if not os.path.exists(self.scan_log):
            return []
        with open(self.scan_log, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def write_index(self, data, repo=None):
        path = os.path.join(repo or self.r1, ".git", "index")
        remove(path)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def bare_shape(self, folder, head="ref: refs/heads/main\n", names=("HEAD", "objects", "refs")):
        write(os.path.join(folder, names[0]), head)
        os.makedirs(os.path.join(folder, names[1]))
        os.makedirs(os.path.join(folder, names[2]))

    def plant_sub_git(self, where):
        """Row 15: a git folder not named .git, core.bare=false, core.fsmonitor writing the marker."""
        os.makedirs(os.path.join(where, "objects", "info"))
        os.makedirs(os.path.join(where, "refs", "heads"))
        write(os.path.join(where, "HEAD"), "ref: refs/heads/main\n")
        write(os.path.join(where, "config"), "[core]\n\trepositoryformatversion = 0\n\tbare = false\n"
              "\tfsmonitor = %s\n" % self.fsmonitor_cmd)

    def add_gitlink(self, repo, path="sub"):
        """The real git, outside the guard, before any gitfile exists (so git never sees a nested repository)."""
        subprocess.run(["git", "-C", repo, "update-index", "--add", "--cacheinfo", "160000,%s,%s" % (OID, path)],
                       env=self.git_env(), check=True, capture_output=True, timeout=TIMEOUT)

    def test_wrapper_fakes_scandir_realpath_and_patches(self):
        """A fixture check of the harness itself (it must pass before and after the fix): the faked
        os.scandir renames and adds entries and raises, every call is logged, os.path.realpath is faked for
        one path, and in-process patches reach the module's globals."""
        folder = os.path.join(self.root, ".cache", "fx")
        write(os.path.join(folder, "xgit"), "")
        os.makedirs(os.path.join(folder, "sub"))
        broken = os.path.join(self.root, ".cache", "broken")
        os.makedirs(broken)
        link = os.path.join(folder, "lnk")
        os.symlink("sub", link)
        probe = os.path.join(self.world, "scandir-probe.py")
        write(probe, "import hashlib, json, os, sys\nMAX_DEPTH = 64\n\n\ndef main():\n"
                     "    folder, link, want, broken = sys.argv[1:5]\n"
                     "    with os.scandir(folder) as it:\n"
                     "        got = sorted([e.name, e.is_dir(follow_symlinks=False), e.is_symlink()] for e in it)\n"
                     "    try:\n        os.scandir(broken)\n        err = None\n"
                     "    except OSError as e:\n        err = type(e).__name__\n"
                     "    try:\n        hashlib.sha1(b'')\n        sha1 = 'ok'\n"
                     "    except RuntimeError:\n        sha1 = 'raised'\n"
                     "    print(json.dumps({'scandir': got, 'listdir': sorted(os.listdir(folder)),\n"
                     "                      'realpath': os.path.realpath(link) == want, 'err': err,\n"
                     "                      'depth': MAX_DEPTH, 'sha1': sha1}))\n    return 0\n\n\n"
                     "if __name__ == '__main__':\n    sys.exit(main())\n")
        saved, self.guard = self.guard, probe
        want = os.path.join(self.root, "r2", ".GIT")
        fakes = {folder: {"rename": {"xgit": ".GIT"}, "add": ["Head"]}, broken: {"raise": "EIO"}}
        try:
            remove(self.scan_log)
            plain = self.run_guard(folder, link, want, broken, fakes=fakes, realpaths={link: want})
            patched = self.run_guard(folder, link, want, broken, fakes=fakes, realpaths={link: want},
                                     patches={"MAX_DEPTH": 3, "@sha1-raises": True})
        finally:
            self.guard = saved
        self.assertEqual(plain.returncode, 0, plain.stdout + plain.stderr)
        got = json.loads(plain.stdout)
        self.assertEqual(got["scandir"], [[".GIT", False, False], ["Head", False, False], ["lnk", False, True],
                                          ["sub", True, False]])
        self.assertEqual(got["listdir"], [".GIT", "Head", "lnk", "sub"])
        self.assertEqual((got["realpath"], got["err"], got["depth"], got["sha1"]), (True, "OSError", 64, "ok"))
        self.assertEqual(patched.returncode, 0, patched.stdout + patched.stderr)
        got = json.loads(patched.stdout)
        self.assertEqual((got["depth"], got["sha1"]), (3, "raised"))
        self.assertEqual(self.scandir_calls().count(folder), 2)

    # 39 --------------------------------------------------------------------
    def test_ac39a_the_row_15_world_is_refused(self):
        self.record_ok()
        self.add_gitlink(self.r1)
        self.plant_sub_git(os.path.join(self.root, ".cache", "sub.git"))
        write(os.path.join(self.r1, "sub", ".git"), "gitdir: ../../.cache/sub.git\n")
        expected = ("r1: gitlink in the index: sub", "r1: nested .git: sub/.git", "bare-shaped folder: .cache/sub.git")
        self.assert_refused("the row 15 world", *expected)
        self.assert_refused("the row 15 world (check r1)", *expected, names=("r1",))

    def test_ac39b_each_part_alone_is_refused(self):
        sub_git = os.path.join(self.root, ".cache", "sub.git")
        gitfile = os.path.join(self.r1, "sub", ".git")
        index = os.path.join(self.r1, ".git", "index")
        with self.subTest("the gitlink alone"):
            try:
                self.record_ok()
                self.add_gitlink(self.r1)
                r = self.assert_refused("the gitlink alone", "r1: gitlink in the index: sub")
                self.assert_no_line(r, "nested .git", "the gitlink alone")
            finally:
                remove(index)
        with self.subTest("the gitfile alone"):
            try:
                self.record_ok()
                write(gitfile, "gitdir: ../../.cache/sub.git\n")
                r = self.assert_refused("the gitfile alone", "r1: nested .git: sub/.git")
                self.assert_no_line(r, "gitlink", "the gitfile alone")
            finally:
                remove(os.path.join(self.r1, "sub"))
        with self.subTest("sub.git alone"):
            try:
                self.record_ok()
                self.plant_sub_git(sub_git)
                self.assert_refused("sub.git alone", "bare-shaped folder: .cache/sub.git")
            finally:
                remove(sub_git)
        with self.subTest("sub.git outside the root"):
            self.record_ok()
            self.add_gitlink(self.r1)
            self.plant_sub_git(os.path.join(self.world, "sub.git"))
            write(gitfile, "gitdir: ../../../sub.git\n")
            self.assert_refused("sub.git outside the root", "r1: gitlink in the index: sub", "r1: nested .git: sub/.git")

    # 40 --------------------------------------------------------------------
    def test_ac40a_nested_git_and_gitmodules_in_a_work_tree(self):
        r1, join = self.r1, os.path.join
        elsewhere = join(self.world, "elsewhere.git")

        def dangling():
            os.makedirs(join(r1, "d"))
            os.symlink(join(self.root, ".cache", "no-such-entry"), join(r1, "d", ".git"))

        cases = (
            ("a .git folder in a/", lambda: os.makedirs(join(r1, "a", ".git")), "nested .git: a/.git", None, "a"),
            ("a .git gitfile in a/b/c/", lambda: write(join(r1, "a", "b", "c", ".git"), "gitdir: %s\n" % elsewhere),
             "nested .git: a/b/c/.git", None, "a"),
            ("a dangling symlink named .git", dangling, "nested .git: d/.git", None, "d"),
            ("an empty regular file named .git", lambda: write(join(r1, "e", ".git"), ""), "nested .git: e/.git",
             None, "e"),
            ("a/.GIT", lambda: os.makedirs(join(r1, "a", ".GIT")), "nested .git: a/.GIT", None, "a"),
            (".GIT through a faked listing", lambda: write(join(r1, "f", "xgit"), ""), "nested .git: f/.GIT",
             {join(r1, "f"): {"rename": {"xgit": ".GIT"}}}, "f"),
            (".g<U+200C>it through a faked listing", lambda: write(join(r1, "f", "xgit"), ""), "nested .git: f/.g?it",
             {join(r1, "f"): {"rename": {"xgit": ".g‌it"}}}, "f"),
            ("a .gitmodules at the top", lambda: write(join(r1, ".gitmodules"), ""), ".gitmodules: .gitmodules",
             None, ".gitmodules"),
            ("a .gitmodules in a/b/", lambda: write(join(r1, "a", "b", ".gitmodules"), ""),
             ".gitmodules: a/b/.gitmodules", None, "a"),
            ("a folder named .gitmodules", lambda: os.makedirs(join(r1, "m", ".gitmodules")),
             ".gitmodules: m/.gitmodules", None, "m"),
            (".GITMODULES through a faked listing", lambda: write(join(r1, "g", "xmods"), ""),
             ".gitmodules: g/.GITMODULES", {join(r1, "g"): {"rename": {"xmods": ".GITMODULES"}}}, "g"),
        )
        for label, build, line, fakes, made in cases:
            with self.subTest(label):
                try:
                    self.record_ok()
                    build()
                    self.assert_refused(label, "r1: " + line, fakes=fakes)
                finally:
                    remove(join(r1, made))

    def test_ac40b_near_names_pass(self):
        write(os.path.join(self.r1, "git"), "")
        os.makedirs(os.path.join(self.r1, ".github", "workflows"))
        write(os.path.join(self.r1, ".gitignore"), "*.tmp\n")
        self.record_ok()
        self.assert_passes("a file named git, a .github folder and a .gitignore")

    def test_ac40c_the_walk_never_enters_the_top_git(self):
        top = os.path.join(self.r1, ".git")
        os.makedirs(os.path.join(top, "objects", "zz", ".git"))
        self.record_ok()
        remove(self.scan_log)
        r = self.assert_passes("a .git folder inside r1/.git/objects")
        self.assert_no_line(r, "objects")
        calls = self.scandir_calls()
        self.assertIn(self.r1, calls, "the work-tree walk did not list r1 with os.scandir")
        self.assertEqual([c for c in calls if c == top or c.startswith(top + os.sep)], [],
                         "os.scandir listed r1/.git or a folder below it")

    # 41 --------------------------------------------------------------------
    CLEAN = [(b"a.txt", REGULAR), (b"b/c.txt", REGULAR)]

    def test_ac41a_gitlinks_in_index_versions_2_3_4(self):
        long_path = b"d/" + b"x" * 298
        for version in (2, 3, 4):
            with self.subTest(version=version):
                self.write_index(ix_build(version, self.CLEAN))
                self.record_ok()
                self.assert_passes("version %d without a gitlink" % version)
                for label, items, line, prefix in (
                        ("a gitlink", self.CLEAN + [(b"sub", GITLINK)], "r1: gitlink in the index: sub", False),
                        ("a 300-byte gitlink path", self.CLEAN + [(long_path, GITLINK)],
                         "r1: gitlink in the index: d/xxxxxxxxxxxxxxxxxxxx", True),
                        ("a gitlink sharing a prefix with the previous entry",
                         [(b"sub/x", REGULAR), (b"sub2", GITLINK)], "r1: gitlink in the index: sub2", False)):
                    with self.subTest(version=version, case=label):
                        self.write_index(ix_build(version, items))
                        self.assert_refused("version %d, %s" % (version, label), line, prefix=prefix)
                self.write_index(ix_build(version, self.CLEAN))
                self.assert_passes("version %d without a gitlink, again" % version)

    def fixture_git(self, repo, *args):
        """The real git as a fixture tool only (never through the guard), in the isolated environment."""
        return subprocess.run(["git", "-C", repo] + list(args), env=self.git_env(), check=True,
                              capture_output=True, text=True, timeout=TIMEOUT).stdout

    def index_version(self, repo=None):
        data = read_bytes(os.path.join(repo or self.r1, ".git", "index"))
        self.assertEqual(data[:4], b"DIRC", "the real git did not write a DIRC index")
        return struct.unpack(">I", data[4:8])[0]

    def assert_gitlink_staged(self, path, staged=True):
        modes = [l.split()[0] for l in self.fixture_git(self.r1, "ls-files", "-s", "--", path).splitlines()]
        self.assertEqual("160000" in modes, staged, "fixture: gitlink %s staged=%s, ls-files: %r" % (path, staged,
                                                                                                    modes))

    def test_ac41g_gitlinks_in_indexes_written_by_the_real_git(self):
        """Criterion 41 with indexes the real git wrote (the hand-written ones above stay): version 2 by
        `git add`, version 3 by `git add -N` (extended flag), version 4 by `update-index --index-version 4`.
        Each world holds a.txt, b/c.txt and sub/x; a gitlink added with `update-index --cacheinfo 160000`
        is refused, and the same world without it passes."""
        for f in ("a.txt", os.path.join("b", "c.txt"), os.path.join("sub", "x")):
            write(os.path.join(self.r1, f), "fixture\n")
        builds = (
            (2, (("add", "a.txt", "b/c.txt", "sub/x"),)),
            (3, (("add", "-N", "a.txt", "b/c.txt", "sub/x"),)),
            (4, (("add", "a.txt", "b/c.txt", "sub/x"), ("update-index", "--index-version", "4"))),
        )
        long_path = "d/" + "x" * 298
        for version, steps in builds:
            with self.subTest(version=version):
                remove(os.path.join(self.r1, ".git", "index"))
                for step in steps:
                    self.fixture_git(self.r1, *step)
                self.assertEqual(self.index_version(), version, "fixture: the real git wrote another version")
                self.record_ok()
                self.assert_passes("real git, version %d, without a gitlink" % version)
                for label, path, line, prefix in (
                        ("a gitlink sharing a prefix with the previous entry (sub/x, sub2)", "sub2",
                         "r1: gitlink in the index: sub2", False),
                        ("a 300-byte gitlink path", long_path, "r1: gitlink in the index: d/xxxxxxxxxxxxxxxxxxxx",
                         True)):
                    with self.subTest(version=version, case=label):
                        self.add_gitlink(self.r1, path)
                        self.assert_gitlink_staged(path)
                        self.assertEqual(self.index_version(), version, "fixture: %s changed the version" % label)
                        self.assert_refused("real git, version %d, %s" % (version, label), line, prefix=prefix)
                        self.fixture_git(self.r1, "update-index", "--force-remove", "--", path)
                        self.assert_gitlink_staged(path, staged=False)
                        self.assertEqual(self.index_version(), version)
                        self.assert_passes("real git, version %d, %s removed again" % (version, label))

    def test_ac41h_a_split_index_written_by_the_real_git(self):
        """`git update-index --split-index` moves the entries to .git/sharedindex.<id> and leaves a `link`
        extension: the guard cannot see them, so it fails closed with `split index` (spec 0.18 5.4.2), with
        the gitlink inside and also without it (no passing variant: a split index never passes)."""
        write(os.path.join(self.r1, "a.txt"), "fixture\n")
        self.fixture_git(self.r1, "add", "a.txt")
        self.record_ok()
        self.assert_passes("real git, a plain index before the split")
        for label, gitlink in (("with a gitlink", True), ("without a gitlink", False)):
            with self.subTest(label):
                if gitlink:
                    self.add_gitlink(self.r1, "sub")
                    self.assert_gitlink_staged("sub")
                self.fixture_git(self.r1, "update-index", "--split-index")
                self.assertTrue([n for n in os.listdir(os.path.join(self.r1, ".git")) if n.startswith("sharedindex.")],
                                "fixture: the real git wrote no shared index")
                self.assert_refused("real git, a split index " + label, "r1: index cannot be parsed (split index)")
                self.fixture_git(self.r1, "update-index", "--no-split-index")
                if gitlink:
                    self.fixture_git(self.r1, "update-index", "--force-remove", "--", "sub")
                for n in os.listdir(os.path.join(self.r1, ".git")):
                    if n.startswith("sharedindex."):
                        remove(os.path.join(self.r1, ".git", n))
                self.assert_passes("real git, split undone, %s removed" % label)

    def test_ac41b_git_or_gitmodules_paths_in_the_index(self):
        self.record_ok()
        for path in (b"a/.git/config", b".gitmodules"):
            with self.subTest(path.decode()):
                self.write_index(ix_build(2, [(path, REGULAR)]))
                self.assert_refused(path.decode(), "r1: .git or .gitmodules in the index: " + path.decode())

    def test_ac41c_index_that_cannot_be_parsed(self):
        clean = [ix_entry(p, m) for p, m in self.CLEAN]
        valid = ix_index(2, clean)
        body = valid[:-20]
        changed = bytearray(valid)
        changed[12 + 45] ^= 0xFF                      # inside the first entry's object id
        padded = bytearray(ix_entry(b"a.txt"))
        padded[-1] = ord("x")                         # a.txt: 62 + 5 bytes, then 5 NULs; the last one is not NUL
        long4 = b"a" * 4000
        cases = (
            ("signature DIRX", ix_index(2, clean, signature=b"DIRX"), "signature"),
            ("version 1", ix_index(1, clean), "version 1"),
            ("version 5", ix_index(5, clean), "version 5"),
            ("cut by 1 byte (trailer recomputed)", body[:-1] + hashlib.sha1(body[:-1]).digest(), "truncated"),
            ("the file cut by 1 byte", valid[:-1], ("checksum", "truncated")),
            ("an entry count one higher", ix_index(2, clean, count=3), "truncated"),
            ("one byte changed in an entry", bytes(changed), "checksum"),
            ("version 2 with the extended flag", ix_index(2, [ix_entry(b"a.txt", extended=True)]),
             "extended flag in version 2"),
            ("version 4 with N larger than the previous path",
             ix_index(4, [ix_entry(b"a", version=4), ix_entry(b"b", version=4, strip=5)]), "prefix"),
            ("a non-NUL padding byte", ix_index(2, [bytes(padded)]), None),
            ("a split index (link)", ix_index(2, clean, extensions=ix_extension(b"link", bytes(range(20)))),
             "split index"),
            ("a required extension abcd", ix_index(2, clean, extensions=ix_extension(b"abcd", b"1234")),
             "required extension"),
            ("an extension running past the trailer",
             ix_index(2, clean, extensions=b"TREE" + struct.pack(">I", 100) + b"1234"), "truncated"),
            ("a 4097-byte path in version 2", ix_index(2, [ix_entry(b"p/" + b"q" * 4095, GITLINK)]), "path too long"),
            ("a version 4 path rebuilt to 4097 bytes",
             ix_index(4, [ix_entry(long4, version=4), ix_entry(long4 + b"b" * 97, version=4, prev=long4)]),
             "path too long"),
        )
        self.record_ok()
        for label, data, reason in cases:
            with self.subTest(label):
                self.write_index(data)
                if reason is None:
                    self.assert_refused(label, "r1: index cannot be parsed (", prefix=True)
                else:
                    reasons = reason if isinstance(reason, tuple) else (reason,)
                    self.assert_refused(label, tuple("r1: index cannot be parsed (%s)" % x for x in reasons))
        with self.subTest("64 MiB plus 1 byte"):
            index = self.write_index(b"")
            with open(index, "wb") as f:
                f.truncate(64 * 1024 * 1024 + 1)
            self.assert_refused("64 MiB plus 1 byte", "r1: index cannot be parsed (too large)")
        with self.subTest(".git/index a symlink to a valid index"):
            target = os.path.join(self.world, "valid-index")
            with open(target, "wb") as f:
                f.write(valid)
            index = self.write_index(b"")
            os.remove(index)
            os.symlink(target, index)
            self.assert_refused("a symlink", "r1: index cannot be parsed (", prefix=True)
            os.remove(index)
        with self.subTest("a folder named index"):
            remove(os.path.join(self.r1, ".git", "index"))
            os.mkdir(os.path.join(self.r1, ".git", "index"))
            self.assert_refused("a folder", "r1: index cannot be parsed (", prefix=True)
            os.rmdir(os.path.join(self.r1, ".git", "index"))

    def test_ac41d_index_forms_that_pass(self):
        clean = [ix_entry(p, m) for p, m in self.CLEAN]
        self.record_ok()
        for label, data in (("index.skipHash: a trailer of 20 zero bytes", ix_index(2, clean, skip_hash=True)),
                            ("optional extensions are skipped",
                             ix_index(2, clean, extensions=ix_extension(b"TREE", bytes(6))
                                      + ix_extension(b"ZZZZ", b"abc"))),
                            ("a missing index", None)):
            with self.subTest(label):
                if data is None:
                    remove(os.path.join(self.r1, ".git", "index"))
                else:
                    self.write_index(data)
                self.assert_passes(label)

    def test_ac41e_4096_byte_paths(self):
        path = b"p/" + b"q" * 4094
        self.assertEqual(len(ix_entry(path, GITLINK)), 4160)
        self.assertEqual(len(ix_entry(path, GITLINK, 3, extended=True)), 4168)
        self.assertEqual(len(ix_entry(path, GITLINK, 3, extended=True, total_len=4160)), 4160)
        positive = (
            ("version 2: a 4096-byte gitlink path, entry length 4160",
             ix_index(2, [ix_entry(path, GITLINK), ix_entry(b"sub", GITLINK)])),
            ("version 3 (a): a 4096-byte gitlink path, entry length 4168",
             ix_index(3, [ix_entry(path, GITLINK, 3, extended=True), ix_entry(b"sub", GITLINK, 3, extended=True)])),
        )
        self.record_ok()
        for label, data in positive:
            with self.subTest(label):
                self.write_index(data)
                r = self.assert_refused(label, "r1: gitlink in the index: p/qqqqqqqqqqqqqqqqqqqq",
                                        "r1: gitlink in the index: sub", prefix=True)
                self.assert_has_line(r, "r1: gitlink in the index: sub", label)
                self.assert_no_line(r, "index cannot be parsed", label)
        label = "version 3 (b): entry 1 padded from 0xFFF (4160 bytes, no NUL), entry 2's stat bytes non-zero"
        with self.subTest(label):
            self.write_index(ix_index(3, [ix_entry(path, GITLINK, 3, extended=True, total_len=4160),
                                          ix_entry(b"sub", GITLINK, 3, extended=True, stat_byte=1)]))
            r = self.assert_refused(label, "r1: index cannot be parsed (", prefix=True)
            self.assert_no_line(r, "r1: gitlink in the index: sub", label)

    def test_ac41f_an_exception_in_the_parser_is_a_refusal(self):
        self.write_index(ix_build(2, self.CLEAN))
        self.record_ok()
        self.assert_refused("sha1 raises inside the parser", "r1: index cannot be parsed (internal error)",
                            patches={"@sha1-raises": True})

    # 42 --------------------------------------------------------------------
    def test_ac42_history_rewriting(self):
        git, join = os.path.join(self.r1, ".git"), os.path.join

        def nothing():
            pass

        cases = (
            ("an empty .git/info/grafts", lambda: write(join(git, "info", "grafts"), ""), "r1: info/grafts", None,
             join(git, "info", "grafts")),
            (".git/objects/info/alternates", lambda: write(join(git, "objects", "info", "alternates"),
                                                           "../../elsewhere/objects\n"),
             "r1: objects/info/alternates", None, join(git, "objects", "info", "alternates")),
            ("a file under .git/refs/replace", lambda: write(join(git, "refs", "replace", OID), OID + "\n"),
             "r1: replace refs", None, join(git, "refs", "replace")),
            ("a refs/replace line in packed-refs",
             lambda: write(join(git, "packed-refs"), "# pack-refs with: peeled fully-peeled sorted\n"
                                                     "%s refs/replace/%s\n" % (OID, OID)),
             "r1: replace refs", None, join(git, "packed-refs")),
            ("GRAFTS through a faked listing", nothing, "r1: info/grafts", {join(git, "info"): {"add": ["GRAFTS"]}},
             None),
            ("Alternates through a faked listing", nothing, "r1: objects/info/alternates",
             {join(git, "objects", "info"): {"add": ["Alternates"]}}, None),
            ("an empty .git/config.worktree", lambda: write(join(git, "config.worktree"), ""),
             "r1: .git/config.worktree exists", None, join(git, "config.worktree")),
            ("CONFIG.WORKTREE through a faked listing", nothing, "r1: .git/config.worktree exists",
             {git: {"add": ["CONFIG.WORKTREE"]}}, None),
        )
        for label, build, line, fakes, made in cases:
            with self.subTest(label):
                try:
                    self.record_ok()
                    build()
                    self.assert_refused(label, line, fakes=fakes, fold=True)
                finally:
                    if made:
                        remove(made)
        with self.subTest("an empty refs/replace and a packed-refs without replace refs pass"):
            os.makedirs(join(git, "refs", "replace"))
            write(join(git, "packed-refs"), "# pack-refs with: peeled fully-peeled sorted\n%s refs/heads/main\n" % OID)
            self.record_ok()
            self.assert_passes("an empty refs/replace and plain packed-refs")

    # 43 --------------------------------------------------------------------
    def test_ac43a_nested_git_outside_the_repositories(self):
        root, join = self.root, os.path.join

        def crx():
            write(join(root, ".cache", "crx", "b", ".git", "config"), "")
            write(join(root, ".cache", "crx", "b", ".git", "hooks", "pre-commit"), "")

        cases = (
            ("<root>/operator/x/.git, a folder", lambda: os.makedirs(join(root, "operator", "x", ".git")),
             "operator/x/.git", join(root, "operator", "x")),
            ("<root>/.cache/crx/b/.git, the live example", crx, ".cache/crx/b/.git", join(root, ".cache", "crx")),
            ("<root>/.claude/y/.git, a gitfile",
             lambda: write(join(root, ".claude", "y", ".git"), "gitdir: %s\n" % join(self.world, "elsewhere.git")),
             ".claude/y/.git", join(root, ".claude")),
            ("a dangling symlink <root>/.cache/.git",
             lambda: os.symlink(join(root, ".cache", "no-such-entry"), join(root, ".cache", ".git")),
             ".cache/.git", join(root, ".cache", ".git")),
        )
        for label, build, path, made in cases:
            with self.subTest(label):
                try:
                    self.record_ok()
                    build()
                    self.assert_refused(label, "nested .git: " + path)
                    self.assert_refused(label + " (check r1)", "nested .git: " + path, names=("r1",))
                finally:
                    remove(made)

    def test_ac43b_bare_shaped_folders(self):
        z = os.path.join(self.root, ".cache", "z")
        vendor = os.path.join(self.r1, "vendor")
        cases = (
            ("HEAD, objects/ and refs/", lambda: self.bare_shape(z), "bare-shaped folder: .cache/z", None, z),
            ("the same with an empty HEAD", lambda: self.bare_shape(z, head=""), "bare-shaped folder: .cache/z",
             None, z),
            ("Head, Objects, REFS through a faked listing", lambda: self.bare_shape(z, names=("h", "o", "r")),
             "bare-shaped folder: .cache/z", {z: {"rename": {"h": "Head", "o": "Objects", "r": "REFS"}}}, z),
            ("inside a work tree, r1/vendor/z", lambda: self.bare_shape(os.path.join(vendor, "z")),
             "bare-shaped folder: r1/vendor/z", None, vendor),
        )
        for label, build, line, fakes, made in cases:
            with self.subTest(label):
                try:
                    self.record_ok()
                    build()
                    self.assert_refused(label, line, fakes=fakes)
                    self.assert_refused(label + " (check r1)", line, fakes=fakes, names=("r1",))
                finally:
                    remove(made)
        with self.subTest("HEAD alone, and objects/ with refs/ but no HEAD, pass"):
            write(os.path.join(self.root, ".cache", "h1", "HEAD"), "ref: refs/heads/main\n")
            os.makedirs(os.path.join(self.root, ".cache", "h2", "objects"))
            os.makedirs(os.path.join(self.root, ".cache", "h2", "refs"))
            self.record_ok()
            self.assert_passes("near misses of the bare shape")

    def test_ac43c_the_root_itself_bare_shaped(self):
        self.placeholders()
        self.record_ok()
        self.assert_passes("the placeholder pair alone")
        os.makedirs(os.path.join(self.root, "objects"))
        os.makedirs(os.path.join(self.root, "refs"))
        self.assert_refused("the placeholder pair plus objects/ and refs/", "bare-shaped folder: .")

    def elsewhere_dir(self):
        """A folder outside the root holding a .git with a planted core.fsmonitor, and a bare-shaped folder."""
        out = os.path.join(self.world, "elsewhere-dir")
        if not os.path.exists(out):
            self.bare_shape(os.path.join(out, ".git"))
            write(os.path.join(out, ".git", "config"), "[core]\n\tfsmonitor = %s\n" % self.fsmonitor_cmd)
            self.bare_shape(os.path.join(out, "bs"))
        return out

    def finding_count(self, r, path):
        """Output lines whose path (after the last ': ', without a trailing ' (<Error>)') is `path`."""
        n = 0
        for l in self.lines(r):
            if ": " in l and re.sub(r" \(\w+\)$", "", l.rsplit(": ", 1)[1]) == path:
                n += 1
        return n

    def test_ac43d_symlinks_that_leave_the_root(self):
        root, r1, join = self.root, self.r1, os.path.join
        cache = join(root, ".cache")
        out = self.elsewhere_dir()
        sib = root + "-x"                     # a sibling whose name starts with the root's
        os.makedirs(sib)
        links = (
            (join(cache, "t"), out, "symlink leaves root: .cache/t", ".cache/t"),
            (join(r1, "docs"), out, "r1: symlink leaves root: docs", "docs"),
            (join(cache, "u"), join("..", "..", "elsewhere-dir"), "symlink leaves root: .cache/u", ".cache/u"),
            (join(cache, "c2"), out, "symlink leaves root: .cache/c2", ".cache/c2"),
            (join(cache, "c1"), "c2", "symlink leaves root: .cache/c1", ".cache/c1"),
            (join(cache, "d"), join(self.world, "no-such-target"), "symlink leaves root (dangling): .cache/d",
             ".cache/d"),
            (join(r1, "x"), join(root, "r2", ".git"), "r1: symlink into .git: x", "x"),
            (join(cache, "sib"), sib, "symlink leaves root: .cache/sib", ".cache/sib"),
            (join(cache, "sibd"), join(sib, "missing"), "symlink leaves root (dangling): .cache/sibd", ".cache/sibd"),
            (join(r1, "y"), join(root, "r2", ".git", "hooks", "missing"), "r1: symlink into .git: y", "y"),
            (join(r1, "z"), join(root, "r2", ".GIT"), "r1: symlink into .git: z", "z"),
        )
        self.record_ok()
        for link, target, _, _ in links:
            os.symlink(target, link)
        loop = join(cache, "loop")
        os.symlink(loop, loop)
        # os.path.realpath does not fold case on APFS; the fake makes that independent of the volume.
        realpaths = {join(r1, "z"): join(root, "r2", ".GIT")}
        remove(self.scan_log)
        r = self.check(realpaths=realpaths)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        for _, _, line, path in links:
            self.assert_has_line(r, line, line)
            self.assertEqual(self.finding_count(r, path), 1, "%s: not exactly one finding line" % path)
        self.assertTrue([l for l in self.lines(r) if re.match(r"^cannot read: \.cache/loop \(\w*Error\)$", l)],
                        "no `cannot read: .cache/loop (<error class>)` line in %r" % self.lines(r))
        self.assertEqual(self.finding_count(r, ".cache/loop"), 1)
        self.assert_no_line(r, "nested .git", "the outside folder's contents")
        self.assert_no_line(r, "bare-shaped", "the outside folder's contents")
        calls = self.scandir_calls()
        self.assertIn(cache, calls, "the root-wide walk did not list .cache with os.scandir")
        through = [c for c in calls for p in (out, sib, join(cache, "t"), join(cache, "u"), join(cache, "c1"),
                                             join(cache, "c2"), join(cache, "sib"), join(r1, "docs"))
                   if c == p or c.startswith(p + os.sep)]
        self.assertEqual(through, [], "os.scandir listed a folder through a symlink")
        self.assert_record_refused("symlinks that leave the root", realpaths=realpaths)

    def test_ac43e_a_symlink_named_git_that_leaves(self):
        self.record_ok()
        os.makedirs(os.path.join(self.root, ".cache", "w"))
        os.symlink(self.elsewhere_dir(), os.path.join(self.root, ".cache", "w", ".git"))
        self.assert_refused("a .git symlink pointing outside", "nested .git: .cache/w/.git",
                            "symlink leaves root: .cache/w/.git")

    def test_ac43f_symlinks_that_pass(self):
        cache = os.path.join(self.root, ".cache")
        outside_file = os.path.join(self.world, "elsewhere-file")
        write(outside_file, "x")
        os.symlink(os.path.join(self.root, "operator"), os.path.join(cache, "in"))
        os.makedirs(os.path.join(cache, "a"))
        os.symlink("..", os.path.join(cache, "a", "self"))
        os.symlink(outside_file, os.path.join(cache, "f"))
        os.symlink(os.path.join(cache, "missing-inside"), os.path.join(cache, "din"))
        self.record_ok()
        r = self.assert_passes("a link to a folder inside, a loop to the parent, a link to a file outside, "
                               "a dangling link inside")
        self.assertRegex(r.stdout.strip().splitlines()[-1], WALKED, "the walk did not run")

    def test_ac43l_symlink_loops_inside_the_root(self):
        """Ruling (a): a symlink whose target is inside the root is os.stat'ed. A self-loop and a two-link
        ELOOP chain, in the root-wide walk and in a work tree, give `cannot read: <path> (<error class>)`;
        in the same world a dangling target inside the root and `a/self -> ..` still pass (decision 28)."""
        cache, join = os.path.join(self.root, ".cache"), os.path.join
        os.makedirs(join(cache, "a"))
        os.symlink("..", join(cache, "a", "self"))
        os.symlink(join(cache, "missing-inside"), join(cache, "din"))
        self.record_ok()
        r = self.assert_passes("a dangling link inside the root and a/self -> .. (before any loop)")
        self.assertRegex(r.stdout.strip().splitlines()[-1], WALKED, "the walk did not run")

        def self_loop(where):
            os.symlink(where, where)
            return [where]

        def chain(where):
            other = where + "2"
            os.symlink(os.path.basename(other), where)
            os.symlink(os.path.basename(where), other)
            return [where, other]

        cases = (
            ("a self-loop .cache/loop", self_loop, join(cache, "loop"), (r"cannot read: \.cache/loop",)),
            ("an ELOOP chain .cache/l -> l2 -> l", chain, join(cache, "l"),
             (r"cannot read: \.cache/l", r"cannot read: \.cache/l2")),
            ("a self-loop r1/loop in a work tree", self_loop, join(self.r1, "loop"), (r"r1: cannot read: loop",)),
            ("an ELOOP chain r1/l -> l2 -> l in a work tree", chain, join(self.r1, "l"),
             (r"r1: cannot read: l", r"r1: cannot read: l2")),
        )
        for label, build, where, patterns in cases:
            with self.subTest(label):
                made = build(where)
                try:
                    r = self.check()
                    self.assertEqual(r.returncode, 1, "%s (check): %s" % (label, r.stdout + r.stderr))
                    for p in patterns:
                        self.assertTrue([l for l in self.lines(r) if re.match("^" + p + r" \(\w*Error\)$", l)],
                                        "%s: no line matching %r (<error class>) in %r" % (label, p, self.lines(r)))
                    self.assert_no_line(r, "din", label + ": the dangling link inside the root")
                    self.assert_no_line(r, "self", label + ": a/self -> ..")
                    self.assert_record_refused(label)
                finally:
                    for m in made:
                        remove(m)
        self.assert_passes("the loops removed again")

    def test_ac43g_root_given_through_a_symlinked_path(self):
        link = self.world + "-link"
        os.symlink(self.world, link)
        self.addCleanup(remove, link)
        self.no_print.append(link)
        config = os.path.join(self.operator, "starlight.config.json")
        with open(config, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["paths"]["root"] = os.path.join(link, "root")
        write(config, json.dumps(cfg, indent=2) + "\n")
        cache = os.path.join(self.root, ".cache")
        os.symlink(os.path.join(self.root, "operator"), os.path.join(cache, "in"))
        os.symlink(os.path.join(link, "root", "plain"), os.path.join(cache, "in2"))
        self.record_ok()
        r = self.assert_passes("links inside the root, the root named through a symlink")
        self.assertRegex(r.stdout.strip().splitlines()[-1], WALKED, "the walk did not run")
        os.symlink(self.elsewhere_dir(), os.path.join(cache, "t"))
        r = self.assert_refused("a link leaving the root, the root named through a symlink",
                                "symlink leaves root: .cache/t")
        self.assert_no_line(r, ".cache/in", "links inside the root")

    def test_ac43h_walk_bounds(self):
        cache = os.path.join(self.root, ".cache")
        os.makedirs(os.path.join(cache, "a", "b", "c", "d"))
        self.record_ok()
        r = self.assert_refused("MAX_DEPTH 3, a folder 4 levels deep", patches={"MAX_DEPTH": 3})
        self.assert_has_line(r, "walk bound exceeded (depth) at .cache/", "depth", prefix=True)
        remove(os.path.join(cache, "a"))
        for i in range(11):
            write(os.path.join(cache, "e%02d" % i), "")
        r = self.assert_refused("MAX_ENTRIES 10, more than 10 entries", patches={"MAX_ENTRIES": 10})
        self.assert_has_line(r, "walk bound exceeded (entries) at ", "entries", prefix=True)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "mode 000 does not stop root")
    def test_ac43i_folders_that_cannot_be_read(self):
        locked = os.path.join(self.root, ".cache", "locked")
        io = os.path.join(self.root, ".cache", "io")
        os.makedirs(locked)
        os.makedirs(io)
        self.record_ok()
        os.chmod(locked, 0)
        try:
            self.assert_refused("a folder of mode 000", "cannot read: .cache/locked (PermissionError)")
        finally:
            os.chmod(locked, 0o755)
        self.assert_refused("os.scandir raises OSError", "cannot read: .cache/io (OSError)",
                            fakes={io: {"raise": "EIO"}})

    def test_ac43j_output_limits_and_characters(self):
        cache = os.path.join(self.root, ".cache")
        self.record_ok()
        for i in range(60):
            os.makedirs(os.path.join(cache, "n%02d" % i, ".git"))
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(len([l for l in self.lines(r) if l.startswith("nested .git:")]), 50,
                         "not 50 finding lines: %r" % self.lines(r))
        self.assert_has_line(r, "... and 10 more", "60 findings")
        for i in range(60):
            remove(os.path.join(cache, "n%02d" % i))
        os.makedirs(os.path.join(cache, "a\nbé", ".git"))
        self.assert_refused("a newline and a non-ASCII letter", "nested .git: .cache/a?b?/.git")

    def test_ac43k_walked_line_ends_every_run(self):
        r = self.record()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout.strip().splitlines()[-1], WALKED, "record")
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout.strip().splitlines()[-1], WALKED, "check, passing")
        os.makedirs(os.path.join(self.root, ".cache", "x", ".git"))
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout.strip().splitlines()[-1], WALKED, "check, failing")

    # ===== review of 0a18e78 (card 0.18): H-1, L-1, L-2 ==========================================
    def test_h1_root_names_that_fold_to_git_are_reported(self):
        """H-1: at the root only the exact entries the root entry test judged are skipped. Any other name
        whose folded name is .git (an ignored character, any case) fails with `nested .git: <path>`
        (5.4.2 item 4)."""
        for label, name in (("ZWNJ", ".git‌"), ("upper case and ZWNJ", ".GIT‌"), ("ZWJ", ".git‍")):
            with self.subTest(label):
                made = os.path.join(self.root, name)
                try:
                    self.record_ok()
                    os.makedirs(made)
                    self.assert_refused("a %r folder at the root" % name, "nested .git: " + shown_like(name))
                finally:
                    remove(made)

    def test_h1_root_names_that_fold_to_head_are_walked(self):
        """H-1: a `head<ZWNJ>` folder at the root is not the root's HEAD; it is walked like any other folder,
        so a nested .git and a symlink leaving the root inside it are both found."""
        hidden = os.path.join(self.root, "head‌")
        self.record_ok()
        os.makedirs(os.path.join(hidden, "x", ".git"))
        os.symlink(self.elsewhere_dir(), os.path.join(hidden, "t"))
        self.assert_refused("a head<ZWNJ> folder at the root", "nested .git: head?/x/.git",
                            "symlink leaves root: head?/t")

    def assert_printable(self, r, label):
        out = r.stdout + r.stderr
        bad = sorted({"U+%04X" % ord(c) for c in out if (ord(c) < 0x20 and c != "\n") or c == "‮"})
        self.assertEqual(bad, [], "%s: control or bidi characters in the output: %r" % (label, out))

    def test_l1_repository_names_are_printed_through_shown(self):
        """L-1: every line naming a repository prints the name as shown() does: no byte below 0x20 but the
        newline, and no U+202E, in any output of check or record."""
        esc = self.make_repo(os.path.join(self.root, "x\x1b[2J"))
        self.record_ok()
        write(os.path.join(esc, ".git", "commondir‮"), "")
        with open(os.path.join(esc, ".git", "config"), "a", encoding="utf-8") as f:
            f.write("# changed\n")
        with self.subTest("a recorded repository with commondir<RLO> and a changed config"):
            r = self.check()
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assert_printable(r, "check")
            r = self.record()
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assert_printable(r, "record")
        remove(os.path.join(esc, ".git", "commondir‮"))
        self.record_ok()
        with self.subTest("a new folder whose .git is a file"):
            bad = os.path.join(self.root, "y\x1b[2J")
            write(os.path.join(bad, ".git"), "gitdir: %s\n" % os.path.join(self.world, "elsewhere.git"))
            try:
                for r in (self.check(), self.record()):
                    self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assert_printable(r, "a .git file")
            finally:
                remove(bad)
        with self.subTest("a repository not in the record"):
            new = self.make_repo(os.path.join(self.root, "z\x1b[2J"))
            try:
                r = self.check()
                self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assert_printable(r, "not in the record")
            finally:
                remove(new)

    def bounded(self, label, *args, seconds=10):
        """The guard with a short timeout: a hang is a test failure, never a stuck suite."""
        try:
            return self.run_guard(*args, timeout=seconds)
        except subprocess.TimeoutExpired:
            self.fail("%s: the guard did not finish within %d s (it blocked on a file)" % (label, seconds))

    def assert_bounded_refused(self, label, pattern):
        r = self.bounded(label + " (check)", "check")
        self.assertEqual(r.returncode, 1, "%s (check): %s" % (label, r.stdout + r.stderr))
        self.assertTrue([l for l in self.lines(r) if re.match(pattern, l)],
                        "%s: no line matching %r in %r" % (label, pattern, self.lines(r)))
        before = self.record_bytes()
        r = self.bounded(label + " (record)", "record")
        self.assertEqual(r.returncode, 2, "%s (record): %s" % (label, r.stdout + r.stderr))
        self.assertEqual(self.record_bytes(), before, "%s: record changed the record file" % label)

    def test_l2_packed_refs_and_index_that_are_not_regular_files(self):
        """L-2: .git/packed-refs and .git/index are opened only when they are regular files (and never
        through a symlink or in a way a FIFO can block): a FIFO finishes with a finding, and a symlink as
        packed-refs pointing outside the root fails closed."""
        if not hasattr(os, "mkfifo"):
            self.skipTest("no os.mkfifo")
        git = os.path.join(self.r1, ".git")
        packed, index = os.path.join(git, "packed-refs"), os.path.join(git, "index")
        refs_finding = r"^r1: .*(cannot read|not a regular file|packed-refs)"
        self.record_ok()
        with self.subTest("a FIFO as .git/packed-refs"):
            try:
                os.mkfifo(packed)
            except OSError as e:
                self.skipTest("cannot make a FIFO here (%s)" % type(e).__name__)
            try:
                self.assert_bounded_refused("a FIFO packed-refs", refs_finding)
            finally:
                remove(packed)
        with self.subTest("a FIFO as .git/index"):
            remove(index)
            os.mkfifo(index)
            try:
                self.assert_bounded_refused("a FIFO index", r"^r1: index cannot be parsed \(.+\)$|^r1: .*cannot read")
            finally:
                remove(index)
        with self.subTest("a symlink as .git/packed-refs pointing outside the root"):
            outside = os.path.join(self.world, "outside-packed-refs")
            write(outside, "# pack-refs with: peeled fully-peeled sorted\n%s refs/heads/main\n" % OID)
            os.symlink(outside, packed)
            try:
                self.assert_bounded_refused("a symlinked packed-refs", refs_finding)
            finally:
                remove(packed)

    # ===== fifth amendment, 5.4.2 items 5, 7 and 8: criteria 46 to 48 ===========================
    def assert_record_refused_absent(self, label, names=(), fakes=None):
        """record exits 2 and the record is still absent (5.4.2: "byte-identical, or still absent")."""
        remove(self.record_file)
        r = self.assert_record_refused(label + " (no record)", fakes=fakes, names=names)
        self.assertFalse(os.path.lexists(self.record_file), "%s: record wrote a record" % label)
        return r

    # 46 --------------------------------------------------------------------
    def head_commondir(self, folder, commondir="../b\n", names=("HEAD", "commondir")):
        """Row 16: a folder holding a valid HEAD and a commondir file, and nothing else."""
        write(os.path.join(folder, names[0]), "ref: refs/heads/main\n")
        write(os.path.join(folder, names[1]), commondir)

    def commondir_target(self, folder):
        """Row 16's `b`: objects/, refs/ and a config whose core.fsmonitor would write the marker (no HEAD)."""
        os.makedirs(os.path.join(folder, "objects", "info"))
        os.makedirs(os.path.join(folder, "refs", "heads"))
        write(os.path.join(folder, "config"), "[core]\n\trepositoryformatversion = 0\n\tbare = false\n"
              "\tfsmonitor = %s\n# %s\n" % (self.fsmonitor_cmd, CONTENT))

    def test_ac46a_head_plus_commondir_is_bare_shaped(self):
        cache = os.path.join(self.root, ".cache")
        a, b = os.path.join(cache, "a"), os.path.join(cache, "b")
        outside_b = os.path.join(self.world, "outside-b")
        vendor = os.path.join(self.r1, "vendor")

        def row16():
            self.commondir_target(b)
            self.head_commondir(a)

        def b_outside():
            self.commondir_target(outside_b)
            self.head_commondir(a, commondir=outside_b + "\n")

        def commondir_folder():
            write(os.path.join(a, "HEAD"), "ref: refs/heads/main\n")
            os.makedirs(os.path.join(a, "commondir"))

        cases = (
            ("the row 16 world", row16, "bare-shaped folder: .cache/a", None, (a, b)),
            ("b outside the root", b_outside, "bare-shaped folder: .cache/a", None, (a, outside_b)),
            ("commondir empty", lambda: self.head_commondir(a, commondir=""), "bare-shaped folder: .cache/a",
             None, (a,)),
            ("commondir pointing nowhere", lambda: self.head_commondir(a, commondir="../no-such-folder\n"),
             "bare-shaped folder: .cache/a", None, (a,)),
            ("commondir a folder (any type)", commondir_folder, "bare-shaped folder: .cache/a", None, (a,)),
            ("Head and COMMONDIR through a faked listing", lambda: self.head_commondir(a, names=("h", "c")),
             "bare-shaped folder: .cache/a", {a: {"rename": {"h": "Head", "c": "COMMONDIR"}}}, (a,)),
            ("HEAD<ZWNJ> and commondir<ZWJ> (ignored characters)",
             lambda: self.head_commondir(a, names=("HEAD‌", "commondir‍")),
             "bare-shaped folder: .cache/a", None, (a,)),
            ("inside a work tree, r1/vendor/a", lambda: self.head_commondir(os.path.join(vendor, "a")),
             "bare-shaped folder: r1/vendor/a", None, (vendor,)),
        )
        for label, build, line, fakes, made in cases:
            with self.subTest(label):
                try:
                    self.record_ok()
                    build()
                    r = self.assert_refused(label, line, fakes=fakes)
                    self.assert_no_line(r, "r1: bare-shaped", label)
                    self.assert_refused(label + " (check r1)", line, fakes=fakes, names=("r1",))
                    self.assert_record_refused_absent(label, fakes=fakes)
                finally:
                    for m in made:
                        remove(m)

    def test_ac46b_the_root_itself_with_head_and_commondir(self):
        self.placeholders()
        self.record_ok()
        self.assert_passes("the placeholder pair alone")
        write(os.path.join(self.root, "commondir"), "")
        self.assert_refused("the placeholder pair plus a commondir file", "bare-shaped folder: .")
        self.assert_refused("the same (check r1)", "bare-shaped folder: .", names=("r1",))
        self.assert_placeholders_untouched()

    def test_ac46c_commondir_without_head_passes(self):
        write(os.path.join(self.root, ".cache", "c", "commondir"), "../b\n")
        write(os.path.join(self.r1, "vendor", "c", "COMMONDIR"), "../b\n")
        self.record_ok()
        self.assert_passes("commondir and no HEAD")
        self.assert_passes("commondir and no HEAD (check r1)", names=("r1",))

    def test_ac46d_commondir_is_never_read(self):
        """The guard never reads or follows commondir: a FIFO named commondir next to HEAD finishes with the
        finding (a guard that opened it would block)."""
        if not hasattr(os, "mkfifo"):
            self.skipTest("no os.mkfifo")
        a = os.path.join(self.root, ".cache", "a")
        write(os.path.join(a, "HEAD"), "ref: refs/heads/main\n")
        self.record_ok()
        try:
            os.mkfifo(os.path.join(a, "commondir"))
        except OSError as e:
            self.skipTest("cannot make a FIFO here (%s)" % type(e).__name__)
        self.assert_bounded_refused("a FIFO commondir", r"^bare-shaped folder: \.cache/a$")

    # 47 --------------------------------------------------------------------
    ENV_NAMES = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
                 "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR",
                 "GIT_CEILING_DIRECTORIES", "GIT_GRAFT_FILE", "GIT_REPLACE_REF_BASE", "GIT_CONFIG_KEY_0",
                 "GIT_CONFIG_VALUE_0",
                 # Sixth amendment: XDG_CONFIG_HOME moves git's global configuration ($XDG_CONFIG_HOME/git/config).
                 "XDG_CONFIG_HOME")

    def env_lines(self, r):
        return [l for l in self.lines(r) if l.startswith("environment sets")]

    def test_ac47a_the_guard_environment_holds_no_git_variable(self):
        """Hermeticity: every guard run gets git_env() with every GIT_ name removed, never os.environ."""
        env = self.env()
        self.assertEqual([k for k in env if k.startswith("GIT_")], [])
        self.assertNotIn("XDG_CONFIG_HOME", env, "the guard environment keeps XDG_CONFIG_HOME")
        self.guard_extra_env = {"GIT_DIR": "x"}
        self.assertEqual([k for k in self.env() if k.startswith("GIT_")], ["GIT_DIR"])
        self.guard_extra_env = {}
        self.record_ok()
        self.assert_passes("no GIT_ variable")

    def test_ac47b_each_git_variable_is_refused_without_its_value(self):
        for name in self.ENV_NAMES:
            for value in ("GUARD-ENV-CANARY-%s-never-printed" % name, ""):
                label = "%s=%s" % (name, "<marker>" if value else "<empty>")
                with self.subTest(label):
                    self.guard_extra_env = {}
                    self.record_ok()
                    self.guard_extra_env = {name: value}
                    try:
                        for names in ((), ("r1",), ("r1", "r2")):
                            r = self.assert_refused("%s %s" % (label, names), "environment sets " + name,
                                                    names=names)
                            self.assertEqual(self.env_lines(r), ["environment sets " + name], label)
                            if value:
                                self.assertNotIn(value, r.stdout + r.stderr, "%s: the value was printed" % label)
                            r = self.assert_record_refused("%s %s (record)" % (label, names), names=names)
                            if value:
                                self.assertNotIn(value, r.stdout + r.stderr, "%s: record printed the value" % label)
                        self.assert_record_refused_absent(label)
                        self.assert_record_refused_absent(label + " (r1)", names=("r1",))
                    finally:
                        self.guard_extra_env = {}

    def test_ac47c_two_variables_give_two_sorted_lines(self):
        self.record_ok()
        self.guard_extra_env = {"GIT_WORK_TREE": "GUARD-ENV-CANARY-wt", "GIT_DIR": "GUARD-ENV-CANARY-dir"}
        r = self.assert_refused("GIT_WORK_TREE and GIT_DIR", "environment sets GIT_DIR",
                                "environment sets GIT_WORK_TREE")
        self.assertEqual(self.env_lines(r), ["environment sets GIT_DIR", "environment sets GIT_WORK_TREE"])
        self.assertNotIn("GUARD-ENV-CANARY", r.stdout + r.stderr)

    def test_ac47e_xdg_config_home_with_git_dir_gives_two_sorted_lines(self):
        """Sixth amendment: XDG_CONFIG_HOME sorts after GIT_DIR; lower case and XDG_DATA_HOME pass."""
        self.record_ok()
        self.guard_extra_env = {"XDG_CONFIG_HOME": "GUARD-ENV-CANARY-xdg", "GIT_DIR": "GUARD-ENV-CANARY-dir"}
        r = self.assert_refused("XDG_CONFIG_HOME and GIT_DIR", "environment sets GIT_DIR",
                                "environment sets XDG_CONFIG_HOME")
        self.assertEqual(self.env_lines(r), ["environment sets GIT_DIR", "environment sets XDG_CONFIG_HOME"])
        self.assertNotIn("GUARD-ENV-CANARY", r.stdout + r.stderr)
        self.guard_extra_env = {"xdg_config_home": "GUARD-ENV-CANARY-lower", "XDG_DATA_HOME": "GUARD-ENV-CANARY-data"}
        r = self.assert_passes("xdg_config_home and XDG_DATA_HOME")
        self.assertEqual(self.env_lines(r), [])
        self.assertNotIn("GUARD-ENV-CANARY", r.stdout + r.stderr)

    def test_ac47d_other_variables_pass(self):
        self.guard_extra_env = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                                "GIT_SSH_COMMAND": "GUARD-ENV-CANARY-ssh", "git_dir": "GUARD-ENV-CANARY-lower"}
        self.record_ok()
        r = self.assert_passes("GIT_CONFIG_NOSYSTEM, GIT_TERMINAL_PROMPT, GIT_SSH_COMMAND and git_dir")
        self.assertEqual(self.env_lines(r), [])
        self.assertNotIn("GUARD-ENV-CANARY", r.stdout + r.stderr)

    # 48 --------------------------------------------------------------------
    def test_ac48_operations_in_progress(self):
        git = os.path.join(self.r1, ".git")
        join = os.path.join

        def nothing():
            pass

        def rebase_merge():
            write(join(git, "rebase-merge", "git-rebase-todo"), "exec %s # %s\n" % (self.fsmonitor_cmd, CONTENT))
            write(join(git, "rebase-merge", "head-name"), "refs/heads/main\n")

        cases = (
            ("a rebase-merge folder with an exec todo", rebase_merge, "rebase-merge", None, "rebase-merge"),
            ("a rebase-apply folder", lambda: os.makedirs(join(git, "rebase-apply")), "rebase-apply", None,
             "rebase-apply"),
            ("a sequencer folder", lambda: os.makedirs(join(git, "sequencer")), "sequencer", None, "sequencer"),
            ("an empty MERGE_HEAD", lambda: write(join(git, "MERGE_HEAD"), ""), "MERGE_HEAD", None, "MERGE_HEAD"),
            ("an empty CHERRY_PICK_HEAD", lambda: write(join(git, "CHERRY_PICK_HEAD"), ""), "CHERRY_PICK_HEAD",
             None, "CHERRY_PICK_HEAD"),
            ("an empty REVERT_HEAD", lambda: write(join(git, "REVERT_HEAD"), ""), "REVERT_HEAD", None,
             "REVERT_HEAD"),
            ("an empty BISECT_LOG", lambda: write(join(git, "BISECT_LOG"), ""), "BISECT_LOG", None, "BISECT_LOG"),
            ("REBASE-MERGE through a faked listing", nothing, "rebase-merge", {git: {"add": ["REBASE-MERGE"]}},
             None),
            ("merge_head through a faked listing", nothing, "MERGE_HEAD", {git: {"add": ["merge_head"]}}, None),
            # Sixth amendment: rr-cache (rerere replays recorded resolutions) and BISECT_START.
            ("an empty rr-cache folder", lambda: os.makedirs(join(git, "rr-cache")), "rr-cache", None, "rr-cache"),
            ("an rr-cache folder holding a resolution",
             lambda: write(join(git, "rr-cache", "0" * 40, "preimage"), "# %s\n" % CONTENT), "rr-cache", None,
             "rr-cache"),
            ("an empty BISECT_START", lambda: write(join(git, "BISECT_START"), ""), "BISECT_START", None,
             "BISECT_START"),
            ("RR-CACHE through a faked listing", nothing, "rr-cache", {git: {"add": ["RR-CACHE"]}}, None),
            ("bisect_start through a faked listing", nothing, "BISECT_START", {git: {"add": ["bisect_start"]}}, None),
        )
        for label, build, name, fakes, made in cases:
            line = "r1: operation in progress: " + name
            with self.subTest(label):
                try:
                    self.record_ok()
                    build()
                    self.assert_refused(label, line, fakes=fakes)
                    self.assert_refused(label + " (check r1)", line, fakes=fakes, names=("r1",))
                    remove(self.record_file)
                    for names in ((), ("r1",)):
                        self.assert_record_refused("%s %s (no record)" % (label, names), fakes=fakes, names=names)
                        self.assertFalse(os.path.lexists(self.record_file), "%s: record wrote a record" % label)
                finally:
                    if made:
                        remove(join(git, made))
        with self.subTest("a clean r1 passes"):
            self.record_ok()
            self.assert_passes("a clean r1")
            self.assert_passes("a clean r1 (check r1)", names=("r1",))

    # ===== card 0.31, decision D4 (spec 0.31 section 6.5, criterion 18) ===================================
    # D3 (tolerating VS Code sections in check, criterion 17) was declined by the operator: no test here.
    # Pinned where the spec leaves a detail open: the added lines read
    # `<repo>: .git/config: added [<section> "<name>"] <key>[, <key>...]` (one line per section, or one per
    # key: the test joins every such line), the subsection name is always the literal `<name>`, and no value
    # is ever printed. The existing `<repo>: .git/config changed` line and the exit code (1) stay.

    def added_text(self, r, section):
        prefix = "r1: .git/config: added %s" % section
        return " ".join(l for l in self.lines(r) if l.startswith(prefix))

    def test_d4_a_config_mismatch_names_the_added_sections_and_keys_without_values(self):
        self.record_ok()
        config = os.path.join(self.r1, ".git", "config")
        with open(config, "a", encoding="utf-8") as f:
            f.write('[branch "card/0.99-secret-slug"]\n\tvscode-merge-base = origin/main-secretvalue\n'
                    '\tpushurl = SECRETURL-never-printed\n'
                    '[url "https://secret-host.example/"]\n\tinsteadOf = SECRETPREFIX\n'
                    '[user]\n\tname = SECRETNAME\n')
        for names in ((), ("r1",)):
            with self.subTest(names=names):
                r = self.check(*names)
                self.assertEqual(r.returncode, 1, "the exit code changed: " + r.stdout + r.stderr)
                self.assert_has_line(r, "r1: .git/config changed", "the existing line stays")
                branch = self.added_text(r, '[branch "<name>"]')
                self.assertTrue(branch, "no `added [branch \"<name>\"]` line in %r" % (r.stdout,))
                for key in ("vscode-merge-base", "pushurl"):
                    self.assertIn(key, branch)
                self.assertIn("insteadof", self.added_text(r, '[url "<name>"]').lower())
                self.assertIn("name", self.added_text(r, "[user]"))
                out = r.stdout + r.stderr
                for secret in ("card/0.99-secret-slug", "secret-host.example", "secretvalue", "SECRETURL",
                               "SECRETPREFIX", "SECRETNAME", "origin/main"):
                    self.assertNotIn(secret, out, "the guard printed a name or value it must mask: %s" % secret)

    def test_d4_a_removed_or_changed_key_is_still_a_failure_and_prints_no_value(self):
        self.record_ok()
        config = os.path.join(self.r1, ".git", "config")
        text = read_bytes(config).decode()
        self.assertIn("bare = false", text)
        with open(config, "w", encoding="utf-8") as f:
            f.write(text.replace("bare = false", "bare = SECRETBARE").replace("# " + CONTENT, "# CHANGED"))
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assert_has_line(r, "r1: .git/config changed")
        self.assertNotIn("SECRETBARE", r.stdout + r.stderr)

    def test_d4_an_unchanged_config_prints_no_added_line(self):
        self.record_ok()
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([l for l in self.lines(r) if ".git/config: added" in l], [])

    # ----- criterion 32 (spec 0.31 section 14.7): the `removed` lines ------------------------------------
    # The record stores (masked header, key) pairs per repository; `check` compares them as multisets and
    # prints, for each masked header that differs, at most one `added` and one `removed` line. Keys are lower
    # case, any character outside [a-z0-9-] shows as `?`, repeats are listed again, and no value or
    # subsection name is ever printed. Where the spec leaves the order of an `added` and a `removed` line of
    # one header open, the test does not pin it. The record's layout is the tool's: a record "from before D4"
    # is made by keeping only the `config` and `hooks` keys of every entry.

    def config_path(self):
        return os.path.join(self.r1, ".git", "config")

    def append_config(self, text):
        with open(self.config_path(), "a", encoding="utf-8") as f:
            f.write(text)

    def set_config(self, text):
        with open(self.config_path(), "w", encoding="utf-8") as f:
            f.write(text)

    def removed_lines(self, r):
        return [l for l in self.lines(r) if l.startswith("r1: .git/config: removed ")]

    def added_lines(self, r):
        return [l for l in self.lines(r) if l.startswith("r1: .git/config: added ")]

    D4_SECRETS = ("card/0.98-gone", "secret-host.example", "SECRETVALUE", "SECRETURL", "SECRETREMOTE",
                  "origin/main-secretvalue", "SECRETODD")

    def test_d4_removed_sections_and_keys_are_named_masked_lowercase_and_without_values(self):
        base = read_bytes(self.config_path()).decode()
        self.append_config(
            '[branch "card/0.98-gone"]\n\tvscode-merge-base = origin/main-secretvalue\n\tremote = SECRETREMOTE\n'
            '[remote "origin"]\n\turl = SECRETURL\n\tpushurl = SECRETVALUE\n\tpushurl = SECRETVALUE\n'
            '[url "https://secret-host.example/"]\n\tinsteadOf = SECRETVALUE\n'
            '[odd]\n\tbad_key = SECRETODD\n')
        self.record_ok()
        self.set_config(base + '[remote "origin"]\n\turl = SECRETURL\n')
        for names in ((), ("r1",)):
            with self.subTest(names=names):
                r = self.check(*names)
                self.assertEqual(r.returncode, 1, "the exit code changed: " + r.stdout + r.stderr)
                self.assert_has_line(r, "r1: .git/config changed", "the existing line stays")
                self.assertEqual(self.added_lines(r), [])
                self.assertEqual(self.removed_lines(r), [
                    'r1: .git/config: removed [branch "<name>"] vscode-merge-base, remote',
                    'r1: .git/config: removed [remote "<name>"] pushurl, pushurl',
                    'r1: .git/config: removed [url "<name>"] insteadof',
                    'r1: .git/config: removed [odd] bad?key'], "in file order, lower case, repeats listed again")
                out = r.stdout + r.stderr
                for secret in self.D4_SECRETS:
                    self.assertNotIn(secret, out, "the guard printed a name or value it must mask: " + secret)

    def test_d4_added_and_removed_keys_of_one_header_are_both_reported(self):
        self.append_config('[remote "origin"]\n\tpushurl = SECRETVALUE\n\tfetch = +refs/heads/*:refs/remotes/o/*\n')
        self.record_ok()
        base = read_bytes(self.config_path()).decode()
        self.set_config(base.replace("\tpushurl = SECRETVALUE\n", "\ttagopt = --no-tags\n"))
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.added_lines(r), ['r1: .git/config: added [remote "<name>"] tagopt'])
        self.assertEqual(self.removed_lines(r), ['r1: .git/config: removed [remote "<name>"] pushurl'])
        self.assertNotIn("SECRETVALUE", r.stdout + r.stderr)

    def test_d4_a_header_that_lost_one_of_two_equal_sections_is_reported_by_multiset(self):
        base = read_bytes(self.config_path()).decode()
        one = '[branch "a"]\n\tvscode-merge-base = x\n'
        self.set_config(base + one + one.replace('"a"', '"b"'))
        self.record_ok()
        self.set_config(base + one)
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.removed_lines(r), ['r1: .git/config: removed [branch "<name>"] vscode-merge-base'])
        self.assertEqual(self.added_lines(r), [])

    def test_d4_a_changed_value_alone_prints_neither_an_added_nor_a_removed_line(self):
        self.append_config('[branch "x"]\n\tremote = SECRETOLD\n')
        self.record_ok()
        self.set_config(read_bytes(self.config_path()).decode().replace("SECRETOLD", "SECRETNEW"))
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assert_has_line(r, "r1: .git/config changed")
        self.assertEqual((self.added_lines(r), self.removed_lines(r)), ([], []))
        self.assertNotIn("SECRET", r.stdout + r.stderr)

    def test_d4_a_record_from_before_d4_prints_neither_line_but_still_fails(self):
        self.record_ok()
        with open(self.record_file, encoding="utf-8") as f:
            data = json.load(f)
        for name, entry in data["repositories"].items():
            data["repositories"][name] = {k: v for k, v in entry.items() if k in ("config", "hooks")}
        with open(self.record_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        self.append_config('[branch "card/0.98-gone"]\n\tvscode-merge-base = x\n')
        r = self.check()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assert_has_line(r, "r1: .git/config changed")
        self.assertEqual((self.added_lines(r), self.removed_lines(r)), ([], []))
        with self.subTest("a record with no change still passes"):
            self.set_config(read_bytes(self.config_path()).decode().replace(
                '[branch "card/0.98-gone"]\n\tvscode-merge-base = x\n', ""))
            self.assertEqual(self.check().returncode, 0)


def shown_like(name):
    """A name as the guard prints it: characters outside printable ASCII as ?."""
    return "".join(c if 0x20 <= ord(c) < 0x7F else "?" for c in name)


if __name__ == "__main__":
    unittest.main()
