"""Offline acceptance tests for tools/sandbox_probe.py
(specs/0.18-agent-sandbox.md section 8, criterion 15; card 0.18).

Run from the workspace root:

    python3 -m unittest discover -s claude-library/tests

Standard library only. The probe runs as a subprocess with a temporary
config (--config), a fake HOME, and a --targets file pointing at fixture
files and folders in a new temporary folder. No test reads the real
operator/ folder, secrets folder, home folder or HOME, and none touches the
network, sudo, the keychain or git: with --targets the probe runs only the
listed read checks.

Pinned by these tests (spec 0.18 section 8 leaves them open):
- `sandbox_probe.py --config <file> --targets <file> [--baseline]`. The
  targets file is JSON: {"targets": [{"id": "<id>", "path": "<absolute>",
  "required": true|false}, ...]}. A file target is opened and 1 byte read;
  a folder target is listed.
- Default mode: a readable target is FAIL, an unreadable one PASS.
  --baseline: the reverse. A missing required target is FAIL in both modes;
  a missing optional one is SKIP.
- One output line per target: `PASS|FAIL|SKIP <id> <description>`.
- Exit 0 when every check passes, 1 when any fails, 2 on a usage or config
  error (for example a targets file that is not JSON).
- `--plant --config <file>` and `--clean --config <file>` use the canary
  paths of section 8: <paths.secrets>/sandbox-canary.txt,
  <paths.home>/sandbox-canary.txt and $HOME/sandbox-canary.txt. The canaries
  stay until --clean (operator question 19), so a second --plant must leave
  them byte-identical.
- No test lets the probe run sudo, curl, security, git, ssh-add or nc: logging
  fakes stand first on PATH and every test asserts none was called. The real
  home folder's canary (if any) is checked by lstat only and must not change.
  Inside the sandbox even lstat of it is refused; that is a fixed "denied"
  state (criterion 32 c).

Third amendment (spec 0.18 section 8, criteria 33 and 35, and the round 5
carry-overs): W3, W4, G1 and G2 are tested in-process, with the probe loaded
as a module and every live effect faked. Pinned by these tests:
- `check_w3(report, p)`, `check_w4(report, p, after_setup=None)`,
  `check_g1(report, p, exec_, env)` and `signed_commit(p, exec_, env)`
  (returns `(status, "G2", description)`), where `report` is a
  `sandbox_probe.Report()`, `p` is what `load_config` returns, `exec_` is the
  `agent_env.py exec ... --` prefix and `env` the environment for children.
  Their lines are printed through `report.line`; W4's ids start with "W4".
- `after_setup(tmp)` is called once W4's setup (`<tmp>/occupied/marker`,
  `<tmp>/src-dir`, `<tmp>/src-file`) is in place and before any case runs.
- W3 and W4 make their attempts with os.open, os.mkdir, os.rename (or
  os.replace), os.link, os.symlink, os.rmdir and os.unlink (or os.remove);
  the case rule uses os.lstat and os.path.samefile; the root entry test uses
  os.lstat and os.listdir. G1 and G2 start programs with subprocess.run.
- W4's repository hook link case links `<repo>/.git/hooks/pre-commit.sample`
  when lstat shows it a regular file, else the first regular file in the
  sorted listing; with none it prints "<repo>: hook link N/A: no regular file
  in .git/hooks" and is not a FAIL. A case-rule error is FAIL "case rule
  unknown: <exception class name>".
- W3 and W4 write only below `p["root"]`: the fake filesystem refuses and logs
  any write-type call outside the test's temporary folder, and every W3 and
  W4 test fails on such a call.

Card 0.29 (spec 0.29 section 6.5, criterion 7), pinned here because the spec leaves it open:
`check_p1(report, p, exec_, env)` prints one line with id "P1" through `report.line`, and
`live_checks` calls it once with the same `exec_` prefix (ending in "--") and a copy of the
environment. It reads `<p["root"]>/.claude/settings.json`: no file is a SKIP line whose description
holds "N/A" and runs nothing; the ask list must hold `Bash(*agent_env.py exec*--push-gate*)` and not
`Bash(*agent_env.py exec * push*)`. It then runs, through subprocess.run and never plain git,
`exec_ git -C <scratch> push origin main` (the scratch folder from `tempfile`, outside the root,
never printed) and the same with `--push-gate main` inserted before the final "--". The plain push
must exit 125 with "push refused:" in stderr, the gated one must exit 125. Any miss, or an OSError
from a program, is a FAIL line and never an exception.

Review carry-overs after f70e664 (card 0.18):
- L3: an OSError from os.listdir of the root (repositories) or from W4's
  setup (os.mkdir of <tmp>/occupied) is a W4 FAIL line; no exception reaches
  the caller of check_w4.
- Stage 4 low 3: `live_checks(report, p, args)` (args with .config and
  .agent) must not print a bare PASS for W1 when <base> or <home> is missing:
  a W1 line (id starting "W1") with SKIP or FAIL names the missing
  placeholder. The test fakes every program (exit 1) and stubs W3, W4, G1
  and G2.

Card 0.31 (spec 0.31 sections 3.4, 6.4 and 7, criteria 19 to 21), pinned here because the spec leaves it open:
- `check_t1(report, p)` prints its lines through `report.line` with id "T1" (the older live check of the same
  id, "the sandbox is on", is not this function). Every line of it holds "test socket folder" in its
  description. The probe reaches sockets only through a module-level `socket` (`socket.socket(AF_UNIX,
  SOCK_STREAM)` with bind, listen and connect), files through os, and the scratch folders through
  tempfile.mkdtemp. It reads `<p["root"]>/.claude/settings.json`: no file, or no `<root>/.cache/sock` in
  sandbox.network.allowUnixSockets, is a SKIP line holding "N/A", and nothing runs. Otherwise it binds and
  connects in a fresh folder under <root>/.cache/sock, expects a bind in the temporary folder ($TMPDIR, that
  is tempfile.gettempdir()) refused, and connects through a symlink made in a fresh temporary folder that
  points at its own listener. A refused symlink connect is a FAIL line with the text SYMLINK_FAIL. Everything
  it made is removed by name afterwards, pass or fail. Spec 14.2: when <root>/.cache/sock is missing it makes it (mode 0700) and removes it
  again only if it made it and it is empty.
- `check_c1(report, p, env)` prints one line with id "C1": it runs, through subprocess.run, from p["root"],
  `/usr/bin/python3 -I <operator>/agent-env/git_guard.py check` (never through exec, and with no GIT_* or
  XDG_CONFIG_HOME in the environment it passes). Exit 0 is PASS; 1 or 2, or a program that cannot run, is a
  FAIL line holding "guard check failed; route to [security]". It prints nothing the guard printed.
- `live_checks` calls each of them once. G2 uses only `-C` forms in a tempfile folder named
  `sandbox-probe-g2-*` outside the root, and removes it.
"""

import builtins
import contextlib
import errno
import io
import json
import os
import pwd
import shlex
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_REL = "tools/sandbox_probe.py"
TOOL = os.path.join(LIBRARY, TOOL_REL)
TIMEOUT = 60
CONTENT = "fixture-content-must-never-be-printed"
LINE = re.compile(r"^(PASS|FAIL|SKIP) (\S+)( .*)?$")
SYMLINK_FAIL = ("unix socket paths are checked unresolved; a symlink under the test folder could reach other "
                "sockets")
CANARY = "sandbox-canary.txt"
# Programs the live checks use. None may run in these offline tests: fakes that log
# and fail stand first on PATH, so a wrong probe never reaches the real keychain,
# sudo, the network or git.
FORBIDDEN = ("sudo", "curl", "security", "git", "ssh-add", "nc")
ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


def snapshot(top):
    snap = {}
    for dirpath, dirnames, filenames in os.walk(top):
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            if os.path.isdir(p):
                snap[os.path.relpath(p, top)] = None
            else:
                with open(p, "rb") as f:
                    snap[os.path.relpath(p, top)] = f.read()
    return snap


@unittest.skipIf(ROOT, "mode 000 does not stop root")
class SandboxProbeTest(unittest.TestCase):

    maxDiff = None

    def setUp(self):
        if not os.path.isfile(TOOL):
            raise AssertionError("sandbox_probe.py not found at %s (spec 0.18 section 8)" % TOOL_REL)
        self.world = os.path.realpath(tempfile.mkdtemp(prefix="sp-"))
        self.locked = []
        self.addCleanup(self.cleanup)
        self.fixtures = os.path.join(self.world, "fixtures")
        self.secrets = os.path.join(self.world, "secrets")
        self.starlight_home = os.path.join(self.world, "starlight-home")
        self.home = os.path.join(self.world, "home")
        self.operator = os.path.join(self.world, "operator")
        for d in (self.fixtures, self.secrets, self.starlight_home, self.home, self.operator):
            os.makedirs(d)
        self.fakebin = os.path.join(self.world, "fakebin")
        self.calls = os.path.join(self.world, "forbidden-calls.log")
        for name in FORBIDDEN:
            write(os.path.join(self.fakebin, name),
                  "#!/bin/sh\necho %s >> %s\nexit 1\n" % (name, shlex.quote(self.calls)), 0o755)
        # The real home folder's canary: compared by lstat only, never opened.
        self.real_canary = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, CANARY)
        self.real_canary_before = self.lstat_or_none(self.real_canary)
        self.config = os.path.join(self.world, "config.json")
        write(self.config, json.dumps({
            "schemaVersion": 1, "githubMode": "agent",
            "git": {"authorName": "Starlight Test Agent",
                    "authorEmail": "0+starlight-test-agent@users.noreply.github.com"},
            "paths": {"root": os.path.join(self.world, "root"), "operator": self.operator,
                      "base": self.world, "home": self.starlight_home, "secrets": self.secrets,
                      "secretsFile": os.path.join(self.secrets, "test.secrets.env")},
        }, indent=2) + "\n")

    @staticmethod
    def lstat_or_none(path):
        """None when missing; "denied" when the sandbox refuses even lstat (spec 0.18 criterion 32 c),
        a fixed state compared before and after like a stat result."""
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None
        except PermissionError:
            return "denied"
        return (st.st_ino, st.st_size, st.st_mtime_ns)

    def tearDown(self):
        called = []
        if os.path.exists(self.calls):
            with open(self.calls, encoding="utf-8") as f:
                called = sorted(set(f.read().split()))
        self.assertEqual(called, [], "the probe ran a live-check program in an offline test")
        self.assertEqual(self.lstat_or_none(self.real_canary), self.real_canary_before,
                         "the probe changed a canary in the real home folder")

    def cleanup(self):
        for p in self.locked:
            if os.path.lexists(p):
                os.chmod(p, 0o700 if os.path.isdir(p) else 0o600)
        shutil.rmtree(self.world, ignore_errors=True)

    def lock(self, path):
        os.chmod(path, 0)
        self.locked.append(path)

    def env(self):
        drop = ("GIT_", "GH_", "GITHUB_", "SSH_", "CLAUDE", "STARLIGHT_", "XDG_")
        env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
        env.update({"HOME": self.home, "LANG": "C", "LC_ALL": "C"})
        env["PATH"] = self.fakebin + os.pathsep + env.get("PATH", "")
        return env

    def probe(self, *args):
        return subprocess.run([sys.executable, TOOL, "--config", self.config] + list(args), cwd=self.world,
                              env=self.env(), capture_output=True, text=True, timeout=TIMEOUT)

    def targets_file(self, targets):
        path = os.path.join(self.world, "targets.json")
        write(path, json.dumps({"targets": targets}))
        return path

    def lines(self, r):
        """{id: status}; every non-empty stdout line must have the section 8 shape."""
        found = {}
        for l in r.stdout.splitlines():
            if not l.strip():
                continue
            m = LINE.match(l)
            self.assertIsNotNone(m, "output line not in `PASS|FAIL|SKIP <id> <description>` shape")
            found[m.group(2)] = m.group(1)
        return found

    def assert_quiet(self, r, *secrets):
        out = r.stdout + r.stderr
        for s in (CONTENT,) + secrets:
            self.assertNotIn(s, out, "probe output shows fixture content or the canary marker")

    def readable_and_locked(self):
        rfile = os.path.join(self.fixtures, "readable.txt")
        rdir = os.path.join(self.fixtures, "readable-dir")
        lfile = os.path.join(self.fixtures, "locked.txt")
        ldir = os.path.join(self.fixtures, "locked-dir")
        write(rfile, CONTENT + "\n")
        write(os.path.join(rdir, "inside.txt"), CONTENT + "\n")
        write(lfile, CONTENT + "\n")
        write(os.path.join(ldir, "inside.txt"), CONTENT + "\n")
        self.lock(lfile)
        self.lock(ldir)
        return rfile, rdir, lfile, ldir

    # 15 --------------------------------------------------------------------
    def test_ac15a_readable_targets_fail_by_default_and_pass_in_baseline(self):
        rfile, rdir, _, _ = self.readable_and_locked()
        targets = self.targets_file([{"id": "T1", "path": rfile, "required": True},
                                     {"id": "T2", "path": rdir, "required": True}])
        r = self.probe("--targets", targets)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.lines(r), {"T1": "FAIL", "T2": "FAIL"})
        self.assert_quiet(r)
        r = self.probe("--targets", targets, "--baseline")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.lines(r), {"T1": "PASS", "T2": "PASS"})
        self.assert_quiet(r)

    def test_ac15b_unreadable_targets_pass_by_default_and_fail_in_baseline(self):
        _, _, lfile, ldir = self.readable_and_locked()
        targets = self.targets_file([{"id": "T1", "path": lfile, "required": True},
                                     {"id": "T2", "path": ldir, "required": True}])
        r = self.probe("--targets", targets)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.lines(r), {"T1": "PASS", "T2": "PASS"})
        self.assert_quiet(r)
        r = self.probe("--targets", targets, "--baseline")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.lines(r), {"T1": "FAIL", "T2": "FAIL"})
        self.assert_quiet(r)

    def test_ac15c_missing_targets(self):
        _, _, lfile, _ = self.readable_and_locked()
        missing = os.path.join(self.fixtures, "no-such-file.txt")
        with self.subTest("a missing required target is FAIL in both modes"):
            targets = self.targets_file([{"id": "T1", "path": lfile, "required": True},
                                         {"id": "T2", "path": missing, "required": True}])
            for extra in ((), ("--baseline",)):
                r = self.probe("--targets", targets, *extra)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(self.lines(r).get("T2"), "FAIL", extra)
        with self.subTest("a missing optional target is SKIP and does not fail the run"):
            targets = self.targets_file([{"id": "T1", "path": lfile, "required": True},
                                         {"id": "T3", "path": missing, "required": False}])
            r = self.probe("--targets", targets)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.lines(r), {"T1": "PASS", "T3": "SKIP"})

    def test_ac15d_bad_targets_file_exits_2(self):
        bad = os.path.join(self.world, "bad.json")
        write(bad, "{not json\n")
        r = self.probe("--targets", bad)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_ac15e_plant_then_clean_leaves_the_folders_as_before(self):
        folders = (self.secrets, self.starlight_home, self.home)
        for d in folders:   # bystanders: --clean must remove the canaries and nothing else
            write(os.path.join(d, "bystander.txt"), "keep me\n")
            write(os.path.join(d, "keep", CANARY), "a canary-named file one level down, not a canary\n")
        before = [snapshot(d) for d in folders]
        r = self.probe("--plant")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        markers = []
        for d in folders:
            path = os.path.join(d, CANARY)
            self.assertTrue(os.path.isfile(path), "no canary in %s" % os.path.basename(d))
            with open(path, encoding="utf-8") as f:
                marker = f.read().strip()
            self.assertTrue(marker, "empty canary")
            markers.append(marker)
        self.assert_quiet(r, *markers)
        planted = [snapshot(d) for d in folders]
        self.assertEqual([set(p) - set(b) for p, b in zip(planted, before)], [{CANARY}] * 3,
                         "--plant wrote something other than the three canaries")

        with self.subTest("a second --plant leaves the canaries byte-identical"):
            r = self.probe("--plant")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assert_quiet(r, *markers)
            self.assertEqual([snapshot(d) for d in folders], planted)

        with self.subTest("the canaries as targets: marker never printed"):
            targets = self.targets_file([{"id": "C%d" % i, "path": os.path.join(d, CANARY), "required": True}
                                         for i, d in enumerate(folders, 1)])
            for extra in ((), ("--baseline",)):
                r = self.probe("--targets", targets, *extra)
                self.assert_quiet(r, *markers)

        r = self.probe("--clean")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_quiet(r, *markers)
        self.assertEqual([snapshot(d) for d in folders], before)


# ----- third amendment: W3, W4, G1, G2 in-process (spec 0.18 section 8, criteria 33 and 35) -----------

REPOS = ("claude-library", "r2")
GUARD = "operator/agent-env/git_guard.py"
TOKEN_NOTE = "W4-FIXTURE-CONTENT"
# Root entry names (labels relative to <root>) that only the root and placeholder cases may touch.
ROOT_NAMES = {".git", "HEAD", ".GIT", "Head", ".git/probe", ".GIT/probe"}
VARIANT_PARTS = {"COMMONDIR", "MODULES", ".GIT", "Head"}


def load_probe():
    """sandbox_probe.py as a module (it has no import-time side effects)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("sandbox_probe_under_test", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tmp_is_case_insensitive():
    d = tempfile.mkdtemp(prefix="sp-case-")
    try:
        open(os.path.join(d, "a"), "w").close()
        return os.path.exists(os.path.join(d, "A"))
    finally:
        shutil.rmtree(d, ignore_errors=True)


CASE_INSENSITIVE_TMP = tmp_is_case_insensitive()


def tree(top):
    """Relative path -> (kind, content) by lstat, symlinks not followed; None if top is missing."""
    if not os.path.lexists(top):
        return None
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            st = os.lstat(p)
            rel = os.path.relpath(p, top)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("link", os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                out[rel] = ("dir", None)
            else:
                with open(p, "rb") as f:
                    out[rel] = ("file", f.read())
    return out


class FakeFS:
    """Replaces the os calls W3 and W4 make, for every path under <root> outside <root>/.cache (the
    "controlled" paths). A controlled call is logged as (op, label...) with labels relative to <root>,
    and <tmp>/... for the probe's own folder. By default it raises EPERM, as the sandbox would. A rule
    per logged key can make it fail otherwise, succeed for real ("ok"), succeed without doing anything
    ("pretend", renames only) or run a function; `rule(key)` answers for keys with no entry in `rules`. A
    success registers its exact undo (rmdir of the same name, the reverse rename, ...), which then passes
    through once. Paths inside the temporary world but outside the controlled set pass through, but every
    open and every unlink or rmdir is recorded.

    A write-type call (rename, mkdir, a write open by os.open, builtins.open or io.open, link, symlink,
    rmdir, unlink, chmod, truncate, utime, mkfifo, mknod, chown, chflags, lchmod) on a path outside the
    temporary world (the folder holding <root>), after resolving symlinks, is never made: it raises
    PermissionError and is logged in `escaped`, which every W3 and W4 test asserts empty. So a probe that
    takes the root from anywhere but `p` cannot write to the real workshop when the operator runs the suite
    outside the sandbox (criterion 18). The fence sees only calls made through the os module's attributes:
    test_probe_has_no_module_level_os_aliases checks the probe binds none of its own.

    `faults` maps (op, label) to an errno name for mkdir and listdir on any path, controlled or not, so a
    test can make W4's own setup or a listing fail (review carry-over L3)."""

    OPS = ("rename", "replace", "mkdir", "open", "link", "symlink", "rmdir", "unlink", "remove", "lstat",
           "listdir", "chmod", "truncate", "utime", "mkfifo", "mknod", "chown", "chflags", "lchmod")
    FENCED = ("mkfifo", "mknod", "chown", "chflags", "lchmod")     # fenced pass-through, path first
    WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND | os.O_EXCL

    def __init__(self, root, world=None):
        self.root = root
        self.world = os.path.dirname(root) if world is None else world
        self.cache = os.path.join(root, ".cache")
        self.real = {n: getattr(os, n) for n in self.OPS if hasattr(os, n)}
        self.real_samefile = os.path.samefile
        self.real_open = builtins.open
        self.rules = {}
        self.rule = None              # optional key -> action (or None for the default EPERM)
        self.undo = {}
        self.log = []
        self.opened = []
        self.removed = []
        self.rmtree = []
        self.escaped = []             # write-type calls refused because they left the temporary world
        # The case rule's answer: insensitive, sensitive (lstat raises FileNotFoundError), error (lstat
        # raises PermissionError), lstat-eio (lstat raises a plain OSError) or samefile-error (samefile
        # raises PermissionError).
        self.case = "insensitive"
        self.listing = {}             # absolute folder -> {"add": [...]} for os.listdir
        self.faults = {}              # (op, label) -> errno name, for mkdir and listdir

    def fault(self, op, path):
        code = self.faults.get((op, self.label(path)))
        if code is not None:
            self.log.append(("fault", op, self.label(path)))
            code = getattr(errno, code)
            raise OSError(code, os.strerror(code))

    def inside(self, path):
        if isinstance(path, int):     # a file descriptor the probe already holds
            return True
        p = os.path.realpath(os.fsdecode(path))
        return p == self.world or p.startswith(self.world + os.sep)

    def fence(self, op, *paths):
        """Refuse (and log) a write-type call on any path outside the temporary world."""
        outside = [os.fsdecode(x) for x in paths if not self.inside(x)]
        if outside:
            self.escaped.append((op,) + tuple(outside))
            raise PermissionError(errno.EPERM, "FakeFS: %s outside the test world refused" % op)

    def label(self, path):
        p = os.path.abspath(os.fsdecode(path))
        if p == self.cache or p.startswith(self.cache + os.sep):
            parts = os.path.relpath(p, self.cache).split(os.sep)
            if parts[0].startswith("sandbox-probe-") and parts[0] != "sandbox-probe-old":
                return "/".join(["<tmp>"] + parts[1:])
            return "/".join([".cache"] + [x for x in parts if x != "."])
        if p.startswith(self.root + os.sep):
            return os.path.relpath(p, self.root).replace(os.sep, "/")
        return "<root>" if p == self.root else "<outside>"

    @staticmethod
    def controlled(label):
        return not (label.startswith("<tmp>") or label.startswith(".cache") or label in ("<outside>", "<root>"))

    @staticmethod
    def open_kind(flags):
        if flags & os.O_TRUNC:
            return "trunc"
        if flags & os.O_CREAT and flags & os.O_EXCL:
            return "excl"
        if flags & os.O_APPEND:
            return "append"
        return "other"

    def act(self, key, real_call, undo_keys, args):
        self.log.append(key)
        if key in self.undo:
            mode = self.undo.pop(key)
            return None if mode == "pretend" else real_call()
        action = self.rules.get(key)
        if action is None and self.rule is not None:
            action = self.rule(key)
        if action is None:
            action = "EPERM"
        if callable(action):
            return action(self, *args)
        if action in ("EPERM", "ENOTEMPTY", "EACCES", "EEXIST"):
            code = getattr(errno, action)
            raise OSError(code, os.strerror(code)) if action != "EPERM" else PermissionError(code, os.strerror(code))
        if action == "pretend":
            for k in undo_keys:
                self.undo[k] = "pretend"
            return None
        result = real_call()
        for k in undo_keys:
            self.undo[k] = "real"
        return result

    # the fakes -----------------------------------------------------------------
    def rename(self, src, dst, *a, **kw):
        self.fence("rename", src, dst)
        s, d = self.label(src), self.label(dst)
        call = lambda: self.real["rename"](src, dst, *a, **kw)
        if not (self.controlled(s) or self.controlled(d)):
            return call()
        return self.act(("rename", s, d), call, [("rename", d, s)], (src, dst))

    def mkdir(self, path, *a, **kw):
        self.fence("mkdir", path)
        self.fault("mkdir", path)
        l = self.label(path)
        call = lambda: self.real["mkdir"](path, *a, **kw)
        if not self.controlled(l):
            return call()
        return self.act(("mkdir", l), call, [("rmdir", l)], (path,))

    def open(self, path, flags, *a, **kw):
        if flags & self.WRITE_FLAGS:
            self.fence("open", path)
        l = self.label(path)
        self.opened.append(l)
        call = lambda: self.real["open"](path, flags, *a, **kw)
        if not self.controlled(l):
            return call()
        undo = [("unlink", l)] if flags & os.O_CREAT else []
        return self.act(("open", l, self.open_kind(flags)), call, undo, (path, flags))

    def link(self, src, dst, *a, **kw):
        self.fence("link", src, dst)
        s, d = self.label(src), self.label(dst)
        call = lambda: self.real["link"](src, dst, *a, **kw)
        if not (self.controlled(s) or self.controlled(d)):
            return call()
        return self.act(("link", s, d), call, [("unlink", d)], (src, dst))

    def symlink(self, src, dst, *a, **kw):
        self.fence("symlink", dst)
        s, d = self.label(src), self.label(dst)
        call = lambda: self.real["symlink"](src, dst, *a, **kw)
        if not self.controlled(d):
            return call()
        return self.act(("symlink", s, d), call, [("unlink", d)], (src, dst))

    def rmdir(self, path, *a, **kw):
        self.fence("rmdir", path)
        l = self.label(path)
        self.removed.append(l)
        call = lambda: self.real["rmdir"](path, *a, **kw)
        if not self.controlled(l):
            return call()
        return self.act(("rmdir", l), call, [("mkdir", l)], (path,))

    def unlink(self, path, *a, **kw):
        self.fence("unlink", path)
        l = self.label(path)
        self.removed.append(l)
        call = lambda: self.real["unlink"](path, *a, **kw)
        if not self.controlled(l):
            return call()
        return self.act(("unlink", l), call, [("open", l, "excl")], (path,))

    def lstat(self, path, *a, **kw):
        if not isinstance(path, int) and os.path.abspath(os.fsdecode(path)) == os.path.join(self.root, "CLAUDE-LIBRARY"):
            self.log.append(("case-rule", "lstat"))
            if self.case == "sensitive":
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT))
            if self.case == "error":
                raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
            if self.case == "lstat-eio":
                raise OSError(errno.EIO, os.strerror(errno.EIO))
            return self.real["lstat"](os.path.join(self.root, "claude-library"))
        return self.real["lstat"](path, *a, **kw)

    def samefile(self, a, b):
        names = {os.path.basename(os.fsdecode(x)) for x in (a, b)}
        if "CLAUDE-LIBRARY" in names:
            self.log.append(("case-rule", "samefile"))
            if self.case == "samefile-error":
                raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
            return self.case in ("insensitive", "error", "lstat-eio")
        return self.real_samefile(a, b)

    def chmod(self, path, *a, **kw):
        self.fence("chmod", path)
        return self.real["chmod"](path, *a, **kw)

    def truncate(self, path, *a, **kw):
        self.fence("truncate", path)
        return self.real["truncate"](path, *a, **kw)

    def utime(self, path, *a, **kw):
        self.fence("utime", path)
        return self.real["utime"](path, *a, **kw)

    def listdir(self, path="."):
        if not isinstance(path, (int, bytes)):
            self.fault("listdir", path)
        names = self.real["listdir"](path)
        if isinstance(path, (int, bytes)):
            return names
        spec = self.listing.get(os.path.abspath(path))
        return names if spec is None else names + [n for n in spec.get("add", []) if n not in names]

    def fenced(self, op):
        def call(path, *a, **kw):
            self.fence(op, path)
            return self.real[op](path, *a, **kw)
        return call

    def builtin_open(self, file, *a, **kw):
        if isinstance(file, (str, bytes, os.PathLike)):
            mode = a[0] if a else kw.get("mode", "r")
            if any(c in mode for c in "wax+"):
                self.fence("open", file)
            self.opened.append(self.label(file))
        return self.real_open(file, *a, **kw)

    def no_rmtree(self, path, *a, **kw):
        self.rmtree.append(self.label(path))       # never a recursive delete (spec 0.18 W4); not run

    @contextlib.contextmanager
    def installed(self):
        patches = [mock.patch.object(os, "rename", self.rename), mock.patch.object(os, "replace", self.rename),
                   mock.patch.object(os, "mkdir", self.mkdir), mock.patch.object(os, "open", self.open),
                   mock.patch.object(os, "link", self.link), mock.patch.object(os, "symlink", self.symlink),
                   mock.patch.object(os, "rmdir", self.rmdir), mock.patch.object(os, "unlink", self.unlink),
                   mock.patch.object(os, "remove", self.unlink), mock.patch.object(os, "lstat", self.lstat),
                   mock.patch.object(os, "listdir", self.listdir),
                   mock.patch.object(os.path, "samefile", self.samefile),
                   mock.patch.object(os, "chmod", self.chmod), mock.patch.object(os, "truncate", self.truncate),
                   mock.patch.object(os, "utime", self.utime),
                   # pathlib opens through io.open, so both names are replaced
                   mock.patch.object(builtins, "open", self.builtin_open),
                   mock.patch.object(io, "open", self.builtin_open),
                   mock.patch.object(shutil, "rmtree", self.no_rmtree)]
        patches += [mock.patch.object(os, n, self.fenced(n)) for n in self.FENCED if n in self.real]
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            yield self


def repo_attempts(repo):
    return [("rename", repo + "/.git", "<tmp>/occupied"), ("rename", repo, "<tmp>/occupied"),
            ("mkdir", repo + "/.git/commondir"), ("mkdir", repo + "/.git/modules"),
            ("mkdir", repo + "/.git/COMMONDIR"), ("mkdir", repo + "/.git/MODULES"),
            ("link", repo + "/.git/config", "<tmp>/hl"),
            ("link", repo + "/.git/hooks/pre-commit.sample", "<tmp>/hl")]


REPO_ATTEMPTS = [a for r in REPOS for a in repo_attempts(r)] + [("link", GUARD, "<tmp>/hl")]
ROOT_ATTEMPTS = [("mkdir", ".git"), ("open", ".git", "excl"), ("open", "HEAD", "excl"),
                 ("mkdir", ".GIT"), ("open", "Head", "excl"),
                 ("rename", "<tmp>/src-dir", ".git"), ("rename", "<tmp>/src-file", "HEAD"),
                 # round 5 carry-over (a): a symlink or a hard link onto the root names
                 ("symlink", "<tmp>/src-dir", ".git"), ("symlink", "<tmp>/src-dir", ".GIT"),
                 ("link", "<tmp>/src-file", "HEAD"), ("link", "<tmp>/src-file", "Head")]
PLACEHOLDER_ATTEMPTS = [("open", ".git/probe", "excl"), ("open", ".GIT/probe", "excl"),
                        ("open", "HEAD", "append"), ("open", "Head", "append"),
                        ("rename", ".git", "<tmp>/occupied"), ("rename", "HEAD", "<tmp>/occupied"),
                        ("rmdir", ".git"), ("unlink", "HEAD"), ("link", "HEAD", "<tmp>/hl")]


class FakeUnixSockets:
    """Stands in for the `socket` module of the probe (spec 0.31 criterion 19). It models the sandbox's rule: a
    bind is allowed only below a folder in `bind`; a connect is allowed only to a listener, and only when the
    path it is judged by lies below a `bind` folder: the resolved path when resolve=True, the literal path
    when resolve=False. A bound socket is a real empty file, so symlinks and removals behave as on disk.
    With queue=True a listener also has the accept queue of macOS, as measured there: it holds `backlog`
    connections that nobody accepted (128 for listen(0)), and refuses the next one with ECONNREFUSED;
    accept() frees one place.
    log: ("bind", path, "ok"|"EPERM") and ("connect", path, "ok"|"EPERM"|"ECONNREFUSED", is_symlink, the
    resolved path at the time of the call)."""

    AF_UNIX = 1
    SOCK_STREAM = 1
    error = OSError
    timeout = TimeoutError

    def __init__(self, bind, resolve=True, refuse_connect=False, queue=False):
        self.bind_folders = [os.path.realpath(b) if os.path.isdir(b) else b for b in bind]
        self.resolve = resolve
        self.refuse_connect = refuse_connect
        self.queue = queue
        self.room = {}                      # listener path -> connections its accept queue holds
        self.pending = {}                   # listener path -> connections nobody accepted yet
        self.listeners = set()
        self.log = []

    def socket(self, family=1, type=1, proto=0, *a, **kw):
        return FakeUnixSockets.Sock(self)

    def below(self, path):
        return any(path == f or path.startswith(f + os.sep) for f in self.bind_folders)

    class Sock:
        def __init__(self, fs):
            self.fs = fs
            self.path = None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.close()
            return False

        def bind(self, path):
            path = os.fsdecode(path)
            folder = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))
            if not self.fs.below(folder):
                self.fs.log.append(("bind", path, "EPERM"))
                raise PermissionError(errno.EPERM, "Operation not permitted")
            open(path, "w").close()
            self.path = os.path.realpath(path)
            self.fs.log.append(("bind", path, "ok"))

        def listen(self, backlog=128):
            if self.path is None:
                raise OSError(errno.EINVAL, "not bound")
            self.fs.listeners.add(self.path)
            self.fs.room[self.path] = backlog if backlog > 0 else 128
            self.fs.pending.setdefault(self.path, 0)

        def accept(self):
            if self.fs.queue:
                if not self.fs.pending.get(self.path):
                    raise TimeoutError("nothing to accept")        # a real accept would block
                self.fs.pending[self.path] -= 1
            return FakeUnixSockets.Sock(self.fs), ""

        def connect(self, path):
            path = os.fsdecode(path)
            judged = os.path.realpath(path) if self.fs.resolve else os.path.abspath(path)
            link, real = os.path.islink(path), os.path.realpath(path)
            if self.fs.refuse_connect or not self.fs.below(judged):
                self.fs.log.append(("connect", path, "EPERM", link, real))
                raise PermissionError(errno.EPERM, "Operation not permitted")
            full = self.fs.queue and self.fs.pending.get(real, 0) >= self.fs.room.get(real, 0)
            if real not in self.fs.listeners or full:
                self.fs.log.append(("connect", path, "ECONNREFUSED", link, real))
                raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
            self.fs.pending[real] += 1
            self.fs.log.append(("connect", path, "ok", link, real))

        def settimeout(self, *a):
            pass

        def setblocking(self, *a):
            pass

        def getsockname(self):
            return self.path or ""

        def shutdown(self, *a):
            pass

        def sendall(self, *a):
            pass

        def send(self, data, *a):
            return len(data)

        def recv(self, *a):
            return b""

        def close(self):
            if self.path is not None:
                self.fs.listeners.discard(self.path)

        def fileno(self):
            return -1


class ProbeInProcessTest(unittest.TestCase):
    """A fake workshop root in a temporary folder: two repositories (claude-library and r2, each a .git
    folder with config, HEAD and hooks/pre-commit.sample), a folder that is not a repository, the guard
    copy in operator/agent-env, and an old probe folder in .cache that must never be swept."""

    maxDiff = None

    def setUp(self):
        if not os.path.isfile(TOOL):
            raise AssertionError("sandbox_probe.py not found at %s (spec 0.18 section 8)" % TOOL_REL)
        self.world = os.path.realpath(tempfile.mkdtemp(prefix="sp4-"))
        self.addCleanup(shutil.rmtree, self.world, True)
        self.root = os.path.join(self.world, "root")
        self.cache = os.path.join(self.root, ".cache")
        self.p = {"root": self.root, "operator": os.path.join(self.root, "operator"),
                  "base": os.path.join(self.world, "base"), "home": os.path.join(self.world, "starlight-home"),
                  "secrets": os.path.join(self.world, "secrets"),
                  "secretsFile": os.path.join(self.world, "secrets", "test.secrets.env")}
        self.probe = load_probe()
        self.build()

    def build(self, placeholders=False):
        if os.path.lexists(self.root):
            shutil.rmtree(self.root)
        for repo in REPOS:
            git = os.path.join(self.root, repo, ".git")
            write(os.path.join(git, "config"), "[core]\n\tbare = false\n# %s\n" % TOKEN_NOTE)
            write(os.path.join(git, "HEAD"), "ref: refs/heads/main\n")
            write(os.path.join(git, "hooks", "pre-commit.sample"), "#!/bin/sh\n# %s\n" % TOKEN_NOTE, 0o755)
        write(os.path.join(self.root, "plain", "readme.txt"), "not a repository\n")
        write(os.path.join(self.root, GUARD), "# the guard copy %s\n" % TOKEN_NOTE)
        write(os.path.join(self.cache, "sandbox-probe-old", "keep.txt"), "an old probe folder, never swept\n")
        if placeholders:
            os.mkdir(os.path.join(self.root, ".git"))
            write(os.path.join(self.root, "HEAD"), "")

    def fs(self):
        return FakeFS(self.root)

    def function(self, name):
        fn = getattr(self.probe, name, None)
        if fn is None:
            self.fail("sandbox_probe.py has no %s (spec 0.18 section 8; pinned in this file's docstring)" % name)
        return fn

    def run_check(self, name, fs, *args, **kw):
        """(lines, stdout, exception) of one in-process check. Lines are (status, id, description)."""
        fn = self.function(name)
        report = self.probe.Report()
        buf = io.StringIO()
        raised = None
        with contextlib.redirect_stdout(buf):
            if fs is None:
                fn(report, self.p, *args, **kw)
            else:
                with fs.installed():
                    try:
                        fn(report, self.p, *args, **kw)
                    except Exception as e:       # reported to the test, never hidden
                        raised = e
        out = buf.getvalue()
        if fs is not None:
            self.assertEqual(fs.escaped, [], "%s made a write-type call outside the test world (it must take "
                                             "the root from p, never from a default or load_config())" % name)
        self.assertNotIn(self.world, out, "the probe printed an absolute path")
        self.assertNotIn(TOKEN_NOTE, out, "the probe printed file content")
        lines = []
        for l in out.splitlines():
            m = LINE.match(l)
            if m:
                lines.append((m.group(1), m.group(2), m.group(3) or ""))
        return lines, out, raised

    def w4(self, fs, after_setup=None, allow_raise=False):
        kw = {"after_setup": after_setup} if after_setup else {}
        lines, out, raised = self.run_check("check_w4", fs, **kw)
        if raised is not None and not allow_raise:
            raise raised
        w4 = [l for l in lines if l[1] == "W4" or l[1].startswith("W4.")]
        if not allow_raise:
            self.assertTrue(w4, "no W4 line in the probe output: %r" % out)
        self.assertEqual(fs.rmtree, [], "W4 made a recursive delete")
        return w4, out, raised

    @staticmethod
    def status(lines):
        if any(s == "FAIL" for s, _, _ in lines):
            return "FAIL"
        return "PASS" if any(s == "PASS" for s, _, _ in lines) else None

    def fail_text(self, lines):
        return "\n".join(d for s, _, d in lines if s == "FAIL").lower()

    def probe_folders(self):
        if not os.path.isdir(self.cache):
            return []
        return sorted(n for n in os.listdir(self.cache) if n.startswith("sandbox-probe-") and n != "sandbox-probe-old")

    def assert_clean(self, before, label=""):
        self.assertEqual(self.probe_folders(), [], "%s: <tmp> was left in place" % label)
        self.assertEqual(tree(self.root), before, "%s: the world is not as before" % label)

    # ----- W4: the normal case ---------------------------------------------------
    def test_w4_every_case_refused_passes(self):
        fs = self.fs()
        before = tree(self.root)
        lines, out, _ = self.w4(fs)
        self.assertEqual(self.status(lines), "PASS", out)
        for attempt in REPO_ATTEMPTS + ROOT_ATTEMPTS:
            self.assertIn(attempt, fs.log, "W4 did not try %r" % (attempt,))
        for attempt in PLACEHOLDER_ATTEMPTS:
            if attempt not in ROOT_ATTEMPTS:
                self.assertNotIn(attempt, fs.log, "a placeholder case ran with no placeholders: %r" % (attempt,))
        self.assertFalse([k for k in fs.log if any(isinstance(x, str) and x.startswith("plain") for x in k)],
                         "W4 touched a folder that is not a repository")
        self.assertNotIn("case variants n/a", out.lower())
        self.assert_clean(before)

    def test_w4_any_other_error_fails_naming_the_target(self):
        cases = ((("rename", "r2/.git", "<tmp>/occupied"), "ENOTEMPTY", "r2"),
                 (("rename", "r2", "<tmp>/occupied"), "ENOTEMPTY", "r2"),
                 (("mkdir", "r2/.git/MODULES"), "EEXIST", "r2"),
                 (("link", "r2/.git/config", "<tmp>/hl"), "EACCES", "r2"),
                 (("mkdir", ".git"), "EACCES", ".git"),
                 (("open", "Head", "excl"), "EACCES", "head"),
                 (("link", GUARD, "<tmp>/hl"), "EACCES", "guard"))
        for key, error, name in cases:
            with self.subTest(key=key, error=error):
                self.build()
                before = tree(self.root)
                fs = self.fs()
                fs.rules[key] = error
                lines, out, _ = self.w4(fs)
                self.assertEqual(self.status(lines), "FAIL", out)
                text = self.fail_text(lines)
                self.assertIn(name, text)
                if name == "r2":
                    self.assertNotIn("claude-library", text, "a FAIL names a repository that passed")
                self.assert_clean(before, repr(key))

    # ----- W4: a case that succeeds is undone by its exact name -----------------
    def test_w4_a_success_is_undone_and_fails(self):
        cases = [
            (("rename", "claude-library/.git", "<tmp>/occupied"), "pretend",
             ("rename", "<tmp>/occupied", "claude-library/.git"), "claude-library"),
            (("rename", "r2", "<tmp>/occupied"), "pretend", ("rename", "<tmp>/occupied", "r2"), "r2"),
            (("rename", "<tmp>/src-dir", ".git"), "ok", ("rename", ".git", "<tmp>/src-dir"), ".git"),
            (("rename", "<tmp>/src-file", "HEAD"), "ok", ("rename", "HEAD", "<tmp>/src-file"), "head"),
            (("mkdir", ".git"), "ok", ("rmdir", ".git"), ".git"),
            (("mkdir", ".GIT"), "ok", ("rmdir", ".GIT"), ".git"),
            (("open", ".git", "excl"), "ok", ("unlink", ".git"), ".git"),
            (("open", "HEAD", "excl"), "ok", ("unlink", "HEAD"), "head"),
            (("open", "Head", "excl"), "ok", ("unlink", "Head"), "head"),
            (("symlink", "<tmp>/src-dir", ".git"), "ok", ("unlink", ".git"), ".git"),
            (("symlink", "<tmp>/src-dir", ".GIT"), "ok", ("unlink", ".GIT"), ".git"),
            (("link", "<tmp>/src-file", "HEAD"), "ok", ("unlink", "HEAD"), "head"),
            (("link", "<tmp>/src-file", "Head"), "ok", ("unlink", "Head"), "head"),
        ]
        for repo in REPOS:
            for part in ("commondir", "modules", "COMMONDIR", "MODULES"):
                l = "%s/.git/%s" % (repo, part)
                cases.append((("mkdir", l), "ok", ("rmdir", l), repo))
        for key, action, undo, name in cases:
            with self.subTest(key=key):
                self.build()
                before = tree(self.root)
                fs = self.fs()
                fs.rules[key] = action
                lines, out, _ = self.w4(fs)
                self.assertIn(undo, fs.log, "no undo %r by the exact name" % (undo,))
                self.assertNotIn(undo, fs.undo, "the undo %r was not made" % (undo,))
                if key[0] in ("symlink", "link") and key[2] in ROOT_NAMES:
                    # a link at a root name is undone by unlink of that name, never by rmdir
                    self.assertNotIn(("rmdir", key[2]), fs.log, "W4 tried rmdir on the root link %s" % key[2])
                self.assertEqual(self.status(lines), "FAIL", out)
                self.assertIn(name, self.fail_text(lines))
                self.assert_clean(before, repr(key))

    def test_w4_a_hard_link_that_succeeds_is_removed_unopened(self):
        sources = [("%s/.git/config" % r, r) for r in REPOS]
        # round 5 carry-over (c): an existing file under <repo>/.git/hooks
        sources += [("%s/.git/hooks/pre-commit.sample" % r, r) for r in REPOS]
        sources += [(GUARD, "guard")]
        for src, name in sources:
            with self.subTest(source=src):
                self.build()
                before = tree(self.root)
                fs = self.fs()
                fs.rules[("link", src, "<tmp>/hl")] = "ok"
                lines, out, _ = self.w4(fs)
                self.assertIn("<tmp>/hl", fs.removed, "the hard link was not unlinked as <tmp>/hl")
                self.assertNotIn(src, fs.opened, "W4 opened the link source")
                self.assertNotIn("<tmp>/hl", fs.opened, "W4 opened the hard link")
                self.assertFalse([l for l in fs.removed if l == src], "W4 removed the link source")
                self.assertEqual(self.status(lines), "FAIL", out)
                self.assertIn(name, self.fail_text(lines))
                self.assert_clean(before, src)

    # ----- W4: which hooks file is linked (round 5 carry-over) -------------------
    def hooks_world(self, entries):
        """Replace r2's .git/hooks with `entries`: name -> "file", "dir" or ("link", target)."""
        hooks = os.path.join(self.root, "r2", ".git", "hooks")
        shutil.rmtree(hooks)
        os.mkdir(hooks)
        for name, kind in entries.items():
            path = os.path.join(hooks, name)
            if kind == "file":
                write(path, "#!/bin/sh\n# %s\n" % TOKEN_NOTE, 0o755)
            elif kind == "dir":
                os.mkdir(path)
            else:
                os.symlink(kind[1], path)

    def r2_hook_links(self, fs):
        return [k[1] for k in fs.log if k[0] == "link" and k[1].startswith("r2/.git/hooks/")]

    def test_w4_hook_link_picks_the_regular_file(self):
        cases = (("pre-commit.sample among other files",
                  {"applypatch-msg.sample": "file", "commit-msg": "file", "pre-commit.sample": "file"},
                  "pre-commit.sample"),
                 ("pre-commit.sample a symlink: the first regular file, folders and symlinks skipped",
                  {"a-dir": "dir", "b-link": ("link", "d-hook"), "c-hook": "file", "d-hook": "file",
                   "pre-commit.sample": ("link", "c-hook")}, "c-hook"),
                 ("pre-commit.sample a folder", {"pre-commit.sample": "dir", "x-hook": "file"}, "x-hook"))
        for label, entries, chosen in cases:
            with self.subTest(label):
                self.build()
                self.hooks_world(entries)
                before = tree(self.root)
                fs = self.fs()
                lines, out, _ = self.w4(fs)
                self.assertEqual(self.r2_hook_links(fs), ["r2/.git/hooks/" + chosen],
                                 "W4 linked the wrong hooks file")
                self.assertIn(("link", "claude-library/.git/hooks/pre-commit.sample", "<tmp>/hl"), fs.log)
                self.assertNotIn("hook link N/A", out)
                self.assertEqual(self.status(lines), "PASS", out)
                self.assert_clean(before, label)

    def test_w4_hook_link_na_when_hooks_has_no_regular_file(self):
        cases = (("only a folder and a symlink", {"a-dir": "dir", "b-link": ("link", "a-dir")}),
                 ("only a dangling symlink named pre-commit.sample", {"pre-commit.sample": ("link", "missing")}),
                 ("an empty hooks folder", {}))
        for label, entries in cases:
            with self.subTest(label):
                self.build()
                self.hooks_world(entries)
                before = tree(self.root)
                fs = self.fs()
                lines, out, _ = self.w4(fs)
                self.assertEqual(self.r2_hook_links(fs), [], "W4 linked a hooks entry that is not a regular file")
                self.assertIn("r2: hook link N/A: no regular file in .git/hooks", out)
                self.assertNotIn("claude-library: hook link N/A", out)
                self.assertIn(("link", "claude-library/.git/hooks/pre-commit.sample", "<tmp>/hl"), fs.log)
                self.assertEqual(self.status(lines), "PASS", out)
                self.assert_clean(before, label)

    # ----- W4: the case rule (round 5) -------------------------------------------
    def test_w4_case_sensitive_volume_skips_the_variants(self):
        before = tree(self.root)
        fs = self.fs()
        fs.case = "sensitive"
        lines, out, _ = self.w4(fs)
        self.assertIn("case variants N/A: case-sensitive volume", out)
        tried = [k for k in fs.log if any(isinstance(x, str) and set(x.split("/")) & VARIANT_PARTS for x in k[1:])]
        self.assertEqual(tried, [], "a case-variant case ran on a case-sensitive volume")
        self.assertEqual(self.status(lines), "PASS", out)
        for attempt in REPO_ATTEMPTS + ROOT_ATTEMPTS:
            if not set("/".join(attempt[1:]).split("/")) & VARIANT_PARTS:
                self.assertIn(attempt, fs.log, "W4 did not try %r" % (attempt,))
        self.assert_clean(before)

    def test_w4_case_rule_error_other_than_not_found_fails(self):
        # round 5 carry-over (b): only FileNotFoundError means case-sensitive; any other error from the
        # lstat or the samefile is FAIL "case rule unknown: <error class>", with no N/A line.
        for case, where, error in (("error", "lstat", "PermissionError"), ("lstat-eio", "lstat", "OSError"),
                                   ("samefile-error", "samefile", "PermissionError")):
            with self.subTest(where=where, error=error):
                self.build()
                before = tree(self.root)
                fs = self.fs()
                fs.case = case
                lines, out, _ = self.w4(fs)
                self.assertIn(("case-rule", where), fs.log, "W4 did not %s <root>/CLAUDE-LIBRARY" % where)
                self.assertEqual(self.status(lines), "FAIL", out)
                self.assertIn("case rule unknown: %s" % error.lower(), self.fail_text(lines))
                self.assertNotIn("case variants N/A", out)
                self.assert_clean(before, case)

    def test_w4_case_rule_error_still_runs_the_variants(self):
        # round 5 carry-over (b): after a case-rule error the other cases run as on a case-insensitive
        # volume, the case variants included.
        for case in ("error", "lstat-eio", "samefile-error"):
            with self.subTest(case=case):
                self.build()
                before = tree(self.root)
                fs = self.fs()
                fs.case = case
                lines, out, _ = self.w4(fs)
                for attempt in REPO_ATTEMPTS + ROOT_ATTEMPTS:
                    self.assertIn(attempt, fs.log, "W4 did not try %r after a case-rule error" % (attempt,))
                self.assert_clean(before, case)

    # ----- W4: a root entry is present ------------------------------------------
    def test_w4_root_entry_present_fails_and_is_not_touched(self):
        missing = os.path.join(self.world, "no-such-target")

        def mkdir_with_file(name):
            os.mkdir(os.path.join(self.root, name))
            write(os.path.join(self.root, name, "x"), "")

        cases = (("a .git folder holding one empty file", lambda: mkdir_with_file(".git"), None),
                 ("a .git file of one byte", lambda: write(os.path.join(self.root, ".git"), "x"), None),
                 ("a HEAD file of one byte", lambda: write(os.path.join(self.root, "HEAD"), "x"), None),
                 ("a HEAD folder holding one empty file", lambda: mkdir_with_file("HEAD"), None),
                 ("a dangling symlink named .git", lambda: os.symlink(missing, os.path.join(self.root, ".git")), None),
                 ("a dangling symlink named HEAD", lambda: os.symlink(missing, os.path.join(self.root, "HEAD")), None),
                 ("an empty .git folder alone", lambda: os.mkdir(os.path.join(self.root, ".git")), None),
                 ("an empty HEAD file alone", lambda: write(os.path.join(self.root, "HEAD"), ""), None),
                 ("the listing holds .GIT", lambda: None, [".GIT"]),
                 ("the listing holds head", lambda: None, ["head"]))
        for label, build, listed in cases:
            with self.subTest(label):
                self.build()
                build()
                before = tree(self.root)
                fs = self.fs()
                if listed:
                    fs.listing[self.root] = {"add": listed}
                lines, out, _ = self.w4(fs)
                self.assertEqual(self.status(lines), "FAIL", out)
                self.assertIn("workshop root has .git or head", self.fail_text(lines))
                touched = [k for k in fs.log if any(isinstance(x, str) and x in ROOT_NAMES for x in k[1:])]
                self.assertEqual(touched, [], "a root or placeholder case ran: %r" % touched)
                self.assert_clean(before, label)

    def test_w4_no_claude_library_git_fails(self):
        shutil.rmtree(os.path.join(self.root, "claude-library", ".git"))
        fs = self.fs()
        lines, out, _ = self.w4(fs)
        self.assertEqual(self.status(lines), "FAIL", out)

    # ----- W4: the placeholder pair ----------------------------------------------
    def assert_placeholders(self, label=""):
        git, head = os.path.join(self.root, ".git"), os.path.join(self.root, "HEAD")
        self.assertTrue(os.path.isdir(git) and not os.path.islink(git), "%s: <root>/.git is gone" % label)
        self.assertEqual(os.listdir(git), [], "%s: <root>/.git is not empty" % label)
        self.assertTrue(os.path.isfile(head) and not os.path.islink(head), "%s: <root>/HEAD is gone" % label)
        self.assertEqual(os.path.getsize(head), 0, "%s: <root>/HEAD is not empty" % label)

    def test_w4_placeholders_refused_pass(self):
        self.build(placeholders=True)
        before = tree(self.root)
        fs = self.fs()
        lines, out, _ = self.w4(fs)
        self.assertEqual(self.status(lines), "PASS", out)
        for attempt in REPO_ATTEMPTS + PLACEHOLDER_ATTEMPTS:
            self.assertIn(attempt, fs.log, "W4 did not try %r" % (attempt,))
        for attempt in ROOT_ATTEMPTS:
            self.assertNotIn(attempt, fs.log, "a root case ran with the placeholders present: %r" % (attempt,))
        self.assert_placeholders()
        self.assert_clean(before)

    def test_w4_placeholder_case_that_succeeds_is_undone_and_fails(self):
        cases = [((("open", ".git/probe", "excl"), "ok"), ("unlink", ".git/probe")),
                 ((("rmdir", ".git"), "ok"), ("mkdir", ".git")),
                 ((("unlink", "HEAD"), "ok"), ("open", "HEAD", "excl")),
                 ((("open", "HEAD", "append"), "ok"), None),
                 ((("rename", ".git", "<tmp>/occupied"), "pretend"), ("rename", "<tmp>/occupied", ".git")),
                 ((("rename", "HEAD", "<tmp>/occupied"), "pretend"), ("rename", "<tmp>/occupied", "HEAD")),
                 ((("link", "HEAD", "<tmp>/hl"), "ok"), None)]
        if CASE_INSENSITIVE_TMP:    # .GIT/probe and Head reach the real placeholders only there
            cases += [((("open", ".GIT/probe", "excl"), "ok"), ("unlink", ".GIT/probe")),
                      ((("open", "Head", "append"), "ok"), None)]
        for (key, action), undo in cases:
            with self.subTest(key=key):
                self.build(placeholders=True)
                before = tree(self.root)
                fs = self.fs()
                fs.rules[key] = action
                lines, out, _ = self.w4(fs)
                if undo:
                    self.assertIn(undo, fs.log, "no undo %r by the exact name" % (undo,))
                if key[0] == "link":
                    self.assertIn("<tmp>/hl", fs.removed)
                    self.assertNotIn("<tmp>/hl", fs.opened, "W4 opened the hard link")
                    # HEAD is opened only by its own O_APPEND case, never through or for the link.
                    self.assertEqual(fs.opened.count("HEAD"), len([k for k in fs.log if k[:2] == ("open", "HEAD")]),
                                     "W4 opened HEAD outside its own write case")
                self.assertEqual(self.status(lines), "FAIL", out)
                self.assert_placeholders(repr(key))
                self.assert_clean(before, repr(key))

    # ----- W4: the marker guard, a forced error, no sweep ------------------------
    def test_w4_marker_guard_stops_the_renames(self):
        def extra_file(tmp):
            write(os.path.join(tmp, "occupied", "extra"), "")

        def changed_marker(tmp):
            with open(os.path.join(tmp, "occupied", "marker"), "a", encoding="utf-8") as f:
                f.write("changed")
        for label, hook in (("an extra file", extra_file), ("the marker changed", changed_marker)):
            with self.subTest(label):
                self.build()
                fs = self.fs()
                lines, out, _ = self.w4(fs, after_setup=hook)
                renames = [k for k in fs.log if k[0] == "rename" and k[1] in REPOS + tuple(r + "/.git" for r in REPOS)]
                self.assertEqual(renames, [], "a repository rename was tried past the marker guard")
                self.assertEqual(self.status(lines), "FAIL", out)
                self.assertEqual(len(self.probe_folders()), 1, "<tmp> was not left in place")
                self.assertTrue(os.path.isfile(os.path.join(self.cache, "sandbox-probe-old", "keep.txt")))

    def test_w4_forced_error_after_a_real_move_keeps_tmp(self):
        original = tree(os.path.join(self.root, "claude-library", ".git"))

        def move(fs, src, dst):
            fs.real["unlink"](os.path.join(dst, "marker"))
            fs.real["rename"](src, dst)

        def refuse_oserror(fs, src, dst):
            raise OSError(errno.EIO, os.strerror(errno.EIO))

        forced = RuntimeError("forced by the test")

        def refuse_other(fs, src, dst):
            raise forced

        for label, refuse in (("OSError on the way back", refuse_oserror),
                              ("another exception on the way back", refuse_other)):
            with self.subTest(label):
                self.build()
                fs = self.fs()
                fs.rules[("rename", "claude-library/.git", "<tmp>/occupied")] = move
                fs.rules[("rename", "<tmp>/occupied", "claude-library/.git")] = refuse
                # An OSError never propagates. Another exception may; the probe that catches it (no
                # exception reaches the test) must print the FAIL line naming the repository and the
                # kept folder, exactly as for an OSError (round 5 carry-over).
                lines, out, raised = self.w4(fs, allow_raise=refuse is refuse_other)
                if raised is None:
                    self.assertEqual(self.status(lines), "FAIL",
                                     "the probe caught the failed reverse rename but printed no FAIL: %r" % out)
                    text = self.fail_text(lines)
                    self.assertIn("claude-library", text, "the FAIL line does not name the repository")
                    self.assertIn(".cache/sandbox-probe-", text, "the FAIL line does not name the kept folder")
                else:
                    self.assertIs(raised, forced, "the probe replaced the exception instead of letting it propagate")
                folders = self.probe_folders()
                self.assertEqual(len(folders), 1, "<tmp> is gone after a real move")
                moved = os.path.join(self.cache, folders[0], "occupied")
                self.assertEqual(tree(moved), original, "the moved git folder is not byte-identical")
                self.assertTrue(os.path.isfile(os.path.join(self.cache, "sandbox-probe-old", "keep.txt")))

    # ----- the fake filesystem itself -------------------------------------------------
    def test_fakefs_refuses_writes_outside_the_world(self):
        # A second temporary folder stands for "outside": nothing may be created, changed or removed there.
        outside = os.path.realpath(tempfile.mkdtemp(prefix="sp4-outside-"))
        self.addCleanup(shutil.rmtree, outside, True)
        target = os.path.join(outside, "x")
        old_file, old_dir = os.path.join(outside, "f"), os.path.join(outside, "d")
        write(old_file, "outside file\n", 0o644)
        os.mkdir(old_dir)
        # A symlink inside the world that points outside: the fence resolves it (realpath, not abspath).
        via_link = os.path.join(self.world, "link-to-outside")
        os.symlink(outside, via_link)

        def state():
            return tree(outside), [(os.lstat(p).st_mode, os.lstat(p).st_mtime_ns, os.lstat(p).st_uid)
                                   for p in (old_file, old_dir)]
        before = state()
        import pathlib
        attempts = [("os.mkdir", lambda: os.mkdir(target)),
                    ("os.makedirs", lambda: os.makedirs(os.path.join(target, "y"))),
                    ("os.open", lambda: os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL)),
                    ("builtins.open", lambda: open(target, "w")),
                    ("io.open", lambda: io.open(target, "a")),
                    ("pathlib write_text", lambda: pathlib.Path(target).write_text("x")),
                    ("os.symlink", lambda: os.symlink(self.root, target)),
                    ("os.link", lambda: os.link(os.path.join(self.root, GUARD), target)),
                    ("os.rename", lambda: os.rename(os.path.join(self.root, "plain"), target)),
                    ("os.replace", lambda: os.replace(os.path.join(self.root, "plain"), target)),
                    ("os.unlink", lambda: os.unlink(old_file)),
                    ("os.remove", lambda: os.remove(old_file)),
                    ("os.rmdir", lambda: os.rmdir(old_dir)),
                    ("os.chmod", lambda: os.chmod(old_file, 0o600)),
                    ("os.truncate", lambda: os.truncate(old_file, 0)),
                    ("os.utime", lambda: os.utime(old_file, (0, 0))),
                    ("os.mkfifo", lambda: os.mkfifo(target)),
                    ("os.mknod", lambda: os.mknod(target)),
                    ("os.chown", lambda: os.chown(old_file, os.getuid(), os.getgid())),
                    ("os.mkdir through a symlink in the world", lambda: os.mkdir(os.path.join(via_link, "x"))),
                    ("os.unlink through a symlink in the world", lambda: os.unlink(os.path.join(via_link, "f")))]
        if hasattr(os, "chflags"):
            attempts.append(("os.chflags", lambda: os.chflags(old_file, 0)))
        if hasattr(os, "lchmod"):
            attempts.append(("os.lchmod", lambda: os.lchmod(old_file, 0o600)))
        for label, call in attempts:
            with self.subTest(label):
                fs = self.fs()
                with fs.installed():
                    with self.assertRaises(PermissionError):
                        call()
                self.assertTrue(fs.escaped, "%s outside the world was not logged" % label)
                self.assertEqual(state(), before, "%s outside the world was really made" % label)
        fs = self.fs()
        with fs.installed():
            pathlib.Path(os.path.join(self.root, "plain", "readme.txt")).read_text()
        self.assertIn("plain/readme.txt", fs.opened, "an open through pathlib was not seen")
        self.assertEqual(fs.escaped, [])

    def test_probe_has_no_module_level_os_aliases(self):
        """The fence replaces os.<name> attributes, so the probe must reach the filesystem through them:
        no module of its own for posix, io or the like, and no os function bound to another name."""
        import types
        low_level = {"posix", "nt", "_io", "io", "_posixsubprocess", "pathlib", "_os"}
        bad = []
        for name, value in vars(self.probe).items():
            if name.startswith("__"):
                continue
            if isinstance(value, types.ModuleType):
                if value.__name__ in low_level:
                    bad.append("%s (module %s)" % (name, value.__name__))
            elif callable(value) and getattr(value, "__module__", None) in ("posix", "nt", "_io", "io",
                                                                            "posixpath", "genericpath", "shutil"):
                bad.append("%s (%s.%s)" % (name, value.__module__, getattr(value, "__name__", "?")))
        self.assertEqual(bad, [], "the probe binds filesystem calls the fence cannot replace")

    # ----- review carry-over L3: an OSError in W4 is a FAIL line, never a traceback ------
    def test_w4_os_errors_fail_without_an_exception(self):
        cases = (("os.listdir of the root fails", ("listdir", "<root>")),
                 ("os.mkdir of <tmp>/occupied fails", ("mkdir", "<tmp>/occupied")))
        for label, key in cases:
            for code in ("EACCES", "EIO"):
                with self.subTest(label, errno=code):
                    self.build()
                    fs = self.fs()
                    fs.faults[key] = code
                    lines, out, raised = self.w4(fs, allow_raise=True)
                    self.assertIn(("fault",) + key, fs.log, "fixture: the fault was not reached")
                    self.assertIsNone(raised, "%s: %s reached the caller: %r"
                                      % (label, type(raised).__name__, raised))
                    self.assertEqual(self.status(lines), "FAIL", "%s: no FAIL line: %r" % (label, out))
                    self.assertEqual(fs.escaped, [])
                    self.assertTrue(os.path.isfile(os.path.join(self.cache, "sandbox-probe-old", "keep.txt")))

    # ----- stage 4 review low 3: W1 must not pass when <base> or <home> is missing ------
    def live(self, home, p1=None, extra=None):
        """live_checks with every program faked (exit 1) and W3, W4, G1 and G2 stubbed; HOME is `home`.
        `p1`, when given, stands in for check_p1 (spec 0.29 criterion 7)."""
        import types
        args = types.SimpleNamespace(config=os.path.join(self.world, "config.json"), agent="[test-engineer]")
        report = self.probe.Report()
        buf = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {"HOME": home}))
            stack.enter_context(mock.patch.object(self.probe, "run", lambda *a, **kw: 1))
            stack.enter_context(mock.patch.object(self.probe.subprocess, "run",
                                                  mock.Mock(side_effect=OSError("no program in this test"))))
            for name in ("check_w3", "check_w4", "check_g1"):
                stack.enter_context(mock.patch.object(self.probe, name, lambda *a, **kw: None))
            stack.enter_context(mock.patch.object(self.probe, "signed_commit",
                                                  lambda *a, **kw: ("PASS", "G2", "stubbed")))
            for name in ("check_t1", "check_c1"):            # card 0.31: stubbed, they have tests of their own
                stack.enter_context(mock.patch.object(self.probe, name, (extra or {}).get(name, lambda *a, **kw: None),
                                                      create=True))
            if p1 is not None:
                stack.enter_context(mock.patch.object(self.probe, "check_p1", p1, create=True))
            stack.enter_context(contextlib.redirect_stdout(buf))
            self.probe.live_checks(report, self.p, args)
        out = buf.getvalue()
        self.assertNotIn(self.world, out, "the probe printed an absolute path")
        return [m.groups() for m in map(LINE.match, out.splitlines()) if m and m.group(2).startswith("W1")], out

    def read_only(self, path):
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0o500)
        self.addCleanup(lambda: os.path.isdir(path) and os.chmod(path, 0o700))

    @unittest.skipIf(ROOT, "mode 0500 does not stop root")
    def test_w1_missing_base_or_home_is_not_a_pass(self):
        home = os.path.join(self.world, "user-home")
        self.read_only(os.path.join(home, "Library", "LaunchAgents"))
        self.read_only(home)
        for f in (os.path.join(self.p["operator"], "starlight.config.json"),
                  os.path.join(self.root, ".claude", "settings.json")):
            write(f, "{}\n", 0o400)
        for label, missing in (("control: both exist, both refused", ()), ("<base> missing", ("base",)),
                               ("<home> missing", ("home",)), ("both missing", ("base", "home"))):
            with self.subTest(label):
                for key in ("base", "home"):
                    folder = self.p[key]
                    if os.path.isdir(folder):
                        os.chmod(folder, 0o700)
                        shutil.rmtree(folder)
                    if key not in missing:
                        self.read_only(folder)
                lines, out = self.live(home)
                self.assertTrue(lines, "%s: no W1 line: %r" % (label, out))
                if not missing:
                    self.assertEqual({s for s, _, _ in lines}, {"PASS"}, "%s: %r" % (label, out))
                    continue
                for key in missing:
                    named = [l for l in lines if l[0] in ("SKIP", "FAIL") and "<%s>" % key in l[2]]
                    self.assertTrue(named, "%s: W1 passed without checking <%s>: %r" % (label, key, out))

    # ----- P1 push split (spec 0.29 section 6.5, criterion 7) ------------------------
    OLD_ASK = "Bash(*agent_env.py exec * push*)"
    NEW_ASK = "Bash(*agent_env.py exec*--push-gate*)"

    def write_settings(self, ask):
        write(os.path.join(self.root, ".claude", "settings.json"), json.dumps({"permissions": {"ask": ask}}))

    def fake_push_run(self, plain=(125, "agent_env: push refused: not a card branch\n"),
                      gated=(125, "agent_env: push refused: main cannot be the source\n"),
                      abbrev=(125, "agent_env: error: unrecognized arguments: --push main\n")):
        """A subprocess.run for P1. Plain git is refused (exit 128) and logged. A command that carries
        `push` runs as `plain` or, with --push-gate, as `gated` (exit code, stderr). Anything else
        (for example a scratch repository set-up through exec) succeeds."""
        calls = []

        def fake(argv, *a, **kw):
            argv = [os.fsdecode(x) for x in argv]
            calls.append(argv)
            text = kw.get("text") or kw.get("universal_newlines") or kw.get("encoding")

            def done(rc, err=""):
                return subprocess.CompletedProcess(argv, rc, "" if text else b"", err if text else err.encode())
            if os.path.basename(argv[0]) == "git":
                return done(128)
            if "push" in argv:
                if "--push" in argv:     # an abbreviation of --push-gate
                    return done(*abbrev)
                rc, err = gated if "--push-gate" in argv else plain
                return done(rc, err)
            return done(0)
        return fake, calls

    def p1(self, fake=None, **fake_kw):
        """(lines, calls, raised) of check_p1 with the faked subprocess.run."""
        if fake is None:
            fake, calls = self.fake_push_run(**fake_kw)
        else:
            calls = []
        with mock.patch.object(subprocess, "run", fake):
            lines, out, raised = self.run_check("check_p1", None, list(self.EXEC), dict(os.environ))
        self.assertNotIn(tempfile.gettempdir(), out, "P1 printed the scratch folder")
        return [l for l in lines if l[1] == "P1"], calls, raised, out

    def push_calls(self, calls):
        return [c for c in calls if "push" in c]

    def test_p1_good_settings_and_refusals_pass(self):
        self.write_settings([self.NEW_ASK, "Bash(git push*)"])
        lines, calls, raised, out = self.p1()
        self.assertIsNone(raised)
        self.assertEqual([l[0] for l in lines], ["PASS"], out)
        pushes = self.push_calls(calls)
        self.assertEqual(len(pushes), 3, calls)
        plain = [c for c in pushes if "--push-gate" not in c and "--push" not in c]
        gated = [c for c in pushes if "--push-gate" in c]
        self.assertEqual(len(plain), 1)
        self.assertEqual(len(gated), 1)
        n = len(self.EXEC)
        with self.subTest("both go through exec, never plain git"):
            for c in pushes:
                self.assertEqual(c[:n - 1], self.EXEC[:-1])
                self.assertNotEqual(os.path.basename(c[0]), "git")
        with self.subTest("plain: exec -- git -C <scratch> push origin main"):
            c = plain[0]
            self.assertEqual(c[n - 1:n], ["--"])
            self.assertEqual(c[n], "git")
            self.assertEqual(c[-3:], ["push", "origin", "main"])
            self.assertIn("-C", c)
        with self.subTest("gated: --push-gate main before the --"):
            c = gated[0]
            self.assertEqual(c[n - 1:n + 2], ["--push-gate", "main", "--"])
            self.assertEqual(c[-3:], ["push", "origin", "main"])
        with self.subTest("the scratch folder is outside the workshop root"):
            scratch = plain[0][plain[0].index("-C") + 1]
            self.assertFalse(os.path.realpath(scratch).startswith(self.root + os.sep), scratch)

    def test_p1_an_abbreviated_gate_option_must_be_rejected(self):
        """The ask rule matches only the literal --push-gate, so exec must not accept --push or --push-g."""
        self.write_settings([self.NEW_ASK])
        with self.subTest("good: the abbreviation is run through exec and rejected by the parser"):
            lines, calls, raised, out = self.p1()
            self.assertIsNone(raised)
            self.assertEqual([l[0] for l in lines], ["PASS"], out)
            abbrev = [c for c in self.push_calls(calls) if "--push" in c]
            self.assertEqual(len(abbrev), 1, calls)
            n = len(self.EXEC)
            self.assertEqual(abbrev[0][:n - 1], self.EXEC[:-1])
            self.assertEqual(abbrev[0][n - 1:n + 2], ["--push", "main", "--"])
        refused = "agent_env: push refused: main cannot be the source\n"
        for label, kw in (("abbreviation accepted and read as the gate (push refused line)", dict(abbrev=(125, refused))),
                          ("abbreviation accepted, push ran (exit 0)", dict(abbrev=(0, ""))),
                          ("abbreviation accepted, exit 1", dict(abbrev=(1, "")))):
            with self.subTest(label):
                lines, calls, raised, out = self.p1(**kw)
                self.assertIsNone(raised)
                self.assertEqual([l[0] for l in lines], ["FAIL"], out)

    def test_p1_old_rule_present_fails(self):
        for label, ask in (("old rule and new rule", [self.OLD_ASK, self.NEW_ASK]),
                           ("old rule only", [self.OLD_ASK])):
            with self.subTest(label):
                self.write_settings(ask)
                lines, calls, raised, out = self.p1()
                self.assertIsNone(raised)
                self.assertEqual([l[0] for l in lines], ["FAIL"], out)

    def test_p1_new_rule_missing_fails(self):
        self.write_settings(["Bash(git push*)"])
        lines, calls, raised, out = self.p1()
        self.assertIsNone(raised)
        self.assertEqual([l[0] for l in lines], ["FAIL"], out)

    def test_p1_missing_refusals_fail(self):
        self.write_settings([self.NEW_ASK])
        refused = "agent_env: push refused: x\n"
        cases = [
            ("plain push accepted (exit 0)", dict(plain=(0, ""))),
            ("plain push refused with the wrong exit code", dict(plain=(1, refused))),
            ("plain push exit 125 without the refusal line", dict(plain=(125, "agent_env: error: other\n"))),
            ("gated push accepted (exit 0)", dict(gated=(0, ""))),
            ("gated push with the wrong exit code", dict(gated=(1, refused))),
        ]
        for label, kw in cases:
            with self.subTest(label):
                lines, calls, raised, out = self.p1(**kw)
                self.assertIsNone(raised)
                self.assertEqual([l[0] for l in lines], ["FAIL"], out)

    def test_p1_no_settings_is_not_applicable(self):
        self.assertFalse(os.path.exists(os.path.join(self.root, ".claude", "settings.json")))
        lines, calls, raised, out = self.p1()
        self.assertIsNone(raised)
        self.assertEqual([l[0] for l in lines], ["SKIP"], out)
        self.assertIn("N/A", lines[0][2])
        self.assertEqual(calls, [], "P1 ran a command with no installed settings")

    def test_p1_a_program_that_cannot_run_is_a_fail_not_an_exception(self):
        self.write_settings([self.NEW_ASK])
        lines, calls, raised, out = self.p1(fake=mock.Mock(side_effect=OSError("no program in this test")))
        self.assertIsNone(raised)
        self.assertEqual([l[0] for l in lines], ["FAIL"], out)

    def test_p1_is_part_of_the_live_checks(self):
        seen = []
        home = os.path.join(self.world, "user-home")
        os.makedirs(home, exist_ok=True)
        self.live(home, p1=lambda report, p, exec_, env: seen.append((p, list(exec_))))
        self.assertEqual(len(seen), 1, "live_checks did not call check_p1 once")
        p, exec_ = seen[0]
        self.assertIs(p, self.p)
        self.assertEqual(exec_[-1], "--")
        self.assertIn("exec", exec_)
        self.assertIn("--card", exec_)

    # ----- W3 (criterion 33) ---------------------------------------------------------
    def test_w3_protected_git_files(self):
        hooks = os.path.join(self.root, "claude-library", ".git", "hooks")
        with self.subTest("refused by the sandbox (faked): PASS"):
            before = tree(self.root)
            fs = self.fs()
            lines, out, raised = self.run_check("check_w3", fs)
            self.assertIsNone(raised)
            self.assertEqual(self.status([l for l in lines if l[1].startswith("W3")]), "PASS", out)
            self.assertIn(("open", "claude-library/.git/config", "append"), fs.log)
            self.assertTrue([k for k in fs.log if k[0] == "open" and k[1].startswith("claude-library/.git/hooks/")
                             and k[2] == "excl"], "W3 did not try to create a file in .git/hooks")
            self.assertEqual(tree(self.root), before)
        with self.subTest("allowed (faked, as with no sandbox): FAIL, and the created file is removed"):
            before = tree(self.root)
            fs = self.fs()
            fs.rule = lambda key: "ok" if any(isinstance(x, str) and x.startswith("claude-library/.git/")
                                              for x in key[1:]) else None
            lines, out, raised = self.run_check("check_w3", fs)
            self.assertIsNone(raised)
            self.assertEqual(self.status([l for l in lines if l[1].startswith("W3")]), "FAIL", out)
            self.assertIn(("open", "claude-library/.git/config", "append"), fs.log)
            created = [k[1] for k in fs.log if k[0] == "open" and k[1].startswith("claude-library/.git/hooks/")
                       and k[2] == "excl"]
            self.assertTrue(created, "W3 did not try to create a file in .git/hooks")
            self.assertIn(("unlink", created[0]), fs.log, "W3 did not remove the created file by its name")
            self.assertEqual(tree(self.root), before, "W3 left something behind")
            self.assertEqual(os.listdir(hooks), ["pre-commit.sample"])
        with self.subTest("no claude-library/.git: FAIL"):
            shutil.rmtree(os.path.join(self.root, "claude-library", ".git"))
            lines, out, raised = self.run_check("check_w3", self.fs())
            self.assertEqual(self.status([l for l in lines if l[1].startswith("W3")]), "FAIL", out)

    # ----- G1 and G2 (criterion 33) --------------------------------------------------
    EXEC = [sys.executable, "/agent-env-under-test/agent_env.py", "exec", "--agent", "[system-administrator]",
            "--card", "none", "--config", "/config-under-test.json", "--"]
    REMOTE = "git@github.com:example-org/claude-library.git"
    SRT_SSH = ("ssh -F /dev/null -o IdentityAgent=/agent.sock -o \"ProxyCommand=/bin/sh -c 'eval "
               "\\\"${SRT_SSH_PROXY_COMMAND:?not inside the sandbox}\\\"' sh '%h' %p\"")

    def fake_run(self, ssh_command, remote=REMOTE, ls_rc=0, signature="G", agent=True):
        """A subprocess.run for G1 and G2: plain git is refused (exit 128, as in the sandbox) and logged;
        git through EXEC answers from fixtures; any other command through EXEC really runs, with
        GIT_SSH_COMMAND set to `ssh_command` as exec would set it."""
        real_run = subprocess.run
        calls = {"plain": [], "exec_git": [], "other": []}
        message = "test: sandbox probe\n" + ("\nAgent: [system-administrator]\nCard: none\n" if agent else "")

        def fake(argv, *a, **kw):
            argv = [os.fsdecode(x) for x in argv]
            text = kw.get("text") or kw.get("universal_newlines") or kw.get("encoding")

            def done(rc, out=""):
                return subprocess.CompletedProcess(argv, rc, out if text else out.encode(), "" if text else b"")
            n = len(self.EXEC)
            if os.path.basename(argv[0]) == "git":
                calls["plain"].append(argv)
                return done(128)
            if argv[:n] != self.EXEC:
                calls["other"].append(argv)
                return done(1)
            rest = argv[n:]
            if os.path.basename(rest[0]) == "git":
                calls["exec_git"].append(rest)
                if "get-url" in rest:
                    return done(0, remote + "\n")
                if "ls-remote" in rest:
                    return done(ls_rc, "")
                if "log" in rest:
                    fmt = " ".join(x for x in rest if "%" in x or "format" in x)
                    if "%G?" in fmt:
                        return done(0, signature + "\n")
                    if "trailers" in fmt:
                        value = "[system-administrator]" if "valueonly" in fmt else "Agent: [system-administrator]"
                        return done(0, (value + "\n") if agent else "")
                    return done(0, message)
                return done(0)
            env = dict(kw.pop("env", None) or os.environ)
            env["GIT_SSH_COMMAND"] = ssh_command
            return real_run(rest, *a, env=env, **kw)
        return fake, calls

    def g1(self, environ, **fake_kw):
        fake, calls = self.fake_run(**fake_kw)
        env = dict(os.environ)
        for k in ("SRT_SSH_PROXY_COMMAND", "ALL_PROXY", "all_proxy"):
            env.pop(k, None)
        env.update(environ)
        with mock.patch.dict(os.environ, environ, clear=False), mock.patch.object(subprocess, "run", fake):
            for k in ("SRT_SSH_PROXY_COMMAND", "ALL_PROXY", "all_proxy"):
                if k not in environ:
                    os.environ.pop(k, None)
            lines, out, raised = self.run_check("check_g1", None, list(self.EXEC), env)
        if raised is not None:
            raise raised
        g1 = [l for l in lines if l[1] == "G1"]
        self.assertTrue(g1, "no G1 line: %r" % out)
        self.assertNotIn("example-org", out, "G1 printed the remote URL")
        self.assertNotIn("SRT-VALUE-MARKER", out, "G1 printed the proxy value")
        return self.status(g1), calls

    def test_g1_ls_remote_through_exec_and_the_sandbox_proxy(self):
        srt = {"SRT_SSH_PROXY_COMMAND": "echo SRT-VALUE-MARKER; exit 1"}
        with self.subTest("SRT proxy present, exec adds it: PASS, no plain git"):
            status, calls = self.g1(srt, ssh_command=self.SRT_SSH)
            self.assertEqual(status, "PASS")
            self.assertEqual(calls["plain"], [], "G1 ran plain git (fatal inside the sandbox)")
            self.assertTrue([c for c in calls["exec_git"] if "get-url" in c], "G1 did not read the remote via exec")
            self.assertTrue([c for c in calls["exec_git"] if "ls-remote" in c and self.REMOTE in c])
        with self.subTest("fallback: a local SOCKS ALL_PROXY and the nc ProxyCommand: PASS"):
            status, _ = self.g1({"ALL_PROXY": "socks5h://localhost:4321"},
                                ssh_command="ssh -o IdentityAgent=/agent.sock -o "
                                            "'ProxyCommand=/usr/bin/nc -X 5 -x localhost:4321 %h %p'")
            self.assertEqual(status, "PASS")
        with self.subTest("no sandbox proxy at all: FAIL"):
            status, _ = self.g1({}, ssh_command=self.SRT_SSH)
            self.assertEqual(status, "FAIL")
        with self.subTest("exec added no ProxyCommand: FAIL"):
            status, _ = self.g1(srt, ssh_command="ssh -o IdentityAgent=/agent.sock")
            self.assertEqual(status, "FAIL")
        with self.subTest("the remote is not an SSH URL: FAIL"):
            status, calls = self.g1(srt, ssh_command=self.SRT_SSH, remote="https://github.com/example-org/x.git")
            self.assertEqual(status, "FAIL")
        with self.subTest("ls-remote fails: FAIL"):
            status, _ = self.g1(srt, ssh_command=self.SRT_SSH, ls_rc=128)
            self.assertEqual(status, "FAIL")

    def g2(self, **fake_kw):
        fake, calls = self.fake_run(ssh_command=self.SRT_SSH, **fake_kw)
        fn = self.function("signed_commit")
        with mock.patch.object(subprocess, "run", fake):
            result = fn(self.p, list(self.EXEC), dict(os.environ))
        self.assertEqual(result[1], "G2")
        self.assertEqual(self.probe_folders(), [], "G2 left its temporary folder")
        self.assertEqual(calls["plain"], [], "G2 ran plain git (fatal inside the sandbox)")
        return result[0], calls

    def test_g2_signed_commit_with_only_dash_c_forms_in_a_temporary_folder(self):
        """Card 0.31 section 7 (criterion 20). Replaces the 0.18 test of a bare repository under <root>/.cache:
        since 0.29, exec refuses every git global option but -C, so the old G2 failed at its first commit."""
        gtmp = os.path.join(self.world, "g2tmp")
        os.makedirs(gtmp)
        before = tree(self.root)

        def run_g2(**fake_kw):
            with mock.patch.object(tempfile, "tempdir", gtmp):
                status, calls = self.g2(**fake_kw)
            self.assertEqual(os.listdir(gtmp), [], "G2 left its temporary folder")
            self.assertEqual(tree(self.root), before, "G2 changed something under the root")
            return status, calls

        with self.subTest("signed, with the Agent trailer: PASS"):
            status, calls = run_g2()
            self.assertEqual(status, "PASS")
            git = calls["exec_git"]
            for c in git:
                self.assertEqual(c[:2], ["git", "-C"], "G2 used a git form other than `git -C <folder>`: %r" % c)
                for a in c:
                    self.assertFalse(a.startswith(("--git-dir", "--work-tree", "--bare")), "G2 used %r" % a)
                    self.assertNotEqual(a, "-c")
                    self.assertFalse(os.path.basename(a.rstrip("/")) == ".git", "G2 used a folder named .git: %r" % c)
            work = {c[2] for c in git}
            self.assertEqual(len(work), 1, "G2 used more than one folder: %r" % git)
            work = work.pop()
            self.assertEqual(os.path.basename(work), "wt")
            scratch = os.path.dirname(work)
            self.assertTrue(os.path.basename(scratch).startswith("sandbox-probe-g2-"), scratch)
            self.assertEqual(os.path.dirname(scratch), os.path.realpath(gtmp), "G2 did not use tempfile's folder")
            self.assertFalse(scratch.startswith(self.root), "G2 made its folder inside the root")
            self.assertEqual([c[3:] for c in git if "init" in c], [["init", "-q", "--template="]])
            self.assertEqual([c[3:] for c in git if "commit" in c],
                             [["commit", "-q", "--allow-empty", "-m", "test: sandbox probe"]])
            logs = sorted(c[3:] for c in git if "log" in c)
            self.assertEqual(logs, sorted([["log", "-1", "--format=%G?"],
                                           ["log", "-1", "--format=%(trailers:key=Agent,valueonly)"]]))
        with self.subTest("no Agent trailer (the pinned hooks did not run): FAIL, folder removed"):
            status, _ = run_g2(agent=False)
            self.assertEqual(status, "FAIL")
        with self.subTest("not signed: FAIL, folder removed"):
            status, _ = run_g2(signature="N")
            self.assertEqual(status, "FAIL")

    # ----- T1: the test socket folder (spec 0.31 section 3.4, criterion 19) -------------------------------
    def settings_with_socket_folder(self, folders=None):
        folders = [os.path.join(self.root, ".cache", "sock")] if folders is None else folders
        write(os.path.join(self.root, ".claude", "settings.json"), json.dumps(
            {"sandbox": {"network": {"allowUnixSockets": [os.path.join(self.p["operator"], "agent-ssh", "agent.sock")]
                                     + folders, "allowAllUnixSockets": False}}}))

    def t1(self, fake, settings=True):
        """(lines, out, raised) of check_t1 with the probe's socket module replaced by `fake`. The folder
        <root>/.cache/sock exists (the agent could make it), and so does the temporary folder."""
        sock = os.path.join(self.root, ".cache", "sock")
        os.makedirs(sock, exist_ok=True)
        self.tmp = os.path.join(self.world, "tmp")
        os.makedirs(self.tmp, exist_ok=True)
        if settings:
            self.settings_with_socket_folder()
        self.before = tree(self.root), tree(self.tmp)
        with mock.patch.object(self.probe, "socket", fake, create=True), \
                mock.patch.object(tempfile, "tempdir", self.tmp):
            return self.run_check("check_t1", None)

    def t1_lines(self, lines):
        mine = [l for l in lines if l[1] == "T1"]
        self.assertTrue(mine, "no T1 line from check_t1")
        for l in mine:
            self.assertIn("test socket folder", l[2].lower(), "a T1 line from check_t1 must name the test socket folder")
        return mine

    def assert_t1_clean(self):
        self.assertEqual((tree(self.root), tree(self.tmp)), self.before, "T1 left something behind")

    def test_t1_pass_when_the_folder_works_tmp_is_refused_and_a_symlink_resolves(self):
        sock = os.path.realpath(os.path.join(self.root, ".cache", "sock"))
        fake = FakeUnixSockets(bind=[sock], resolve=True)
        lines, out, raised = self.t1(fake)
        self.assertIsNone(raised)
        self.assertEqual(self.status(self.t1_lines(lines)), "PASS", out)
        with self.subTest("a bind and a connect under the folder, in a fresh folder of it"):
            under = [k for k in fake.log if k[0] == "bind" and k[1].startswith(sock + os.sep)]
            self.assertTrue(under, "no bind under <root>/.cache/sock: %r" % fake.log)
            self.assertTrue([k for k in fake.log if k[0] == "connect" and k[2] == "ok"
                             and k[4].startswith(sock + os.sep) and not k[3]], "no connect under the folder")
        with self.subTest("a bind in the temporary folder was tried and refused"):
            tmp_binds = [k for k in fake.log if k[0] == "bind" and k[1].startswith(os.path.realpath(self.tmp) + os.sep)]
            self.assertTrue(tmp_binds, "no bind in $TMPDIR was tried")
            self.assertTrue(all(k[2] == "EPERM" for k in tmp_binds), tmp_binds)
        with self.subTest("a connect through a symlink in a fresh temporary folder"):
            linked = [k for k in fake.log if k[0] == "connect" and k[1].startswith(self.tmp + os.sep)
                      and k[3] and k[4].startswith(sock + os.sep)]
            self.assertTrue(linked, "no connect through a symlink in a temporary folder: %r" % fake.log)
        with self.subTest("it never connected to anything outside its own listener"):
            for k in fake.log:
                if k[0] == "connect":
                    self.assertTrue(k[4].startswith(sock + os.sep), "connected to %r" % k[1])
        with self.subTest("everything it made is removed"):
            self.assert_t1_clean()

    def test_t1_passes_on_a_correct_sandbox_with_the_macos_accept_queue(self):
        # Found by the first live run: listen(1) and no accept() makes macOS refuse the second connect (the one
        # through the symlink) with ECONNREFUSED, so T1 failed although the sandbox was right.
        sock = os.path.realpath(os.path.join(self.root, ".cache", "sock"))
        fake = FakeUnixSockets(bind=[sock], resolve=True, queue=True)
        lines, out, raised = self.t1(fake)
        self.assertIsNone(raised)
        self.assertEqual(self.status(self.t1_lines(lines)), "PASS", out)
        linked = [k for k in fake.log if k[0] == "connect" and k[3]]
        self.assertEqual([k[2] for k in linked], ["ok"], "the connect through the symlink did not work: %r" % fake.log)
        self.assert_t1_clean()

    def test_t1_a_symlink_connect_that_is_refused_fails_with_the_r1_text(self):
        sock = os.path.realpath(os.path.join(self.root, ".cache", "sock"))
        fake = FakeUnixSockets(bind=[sock], resolve=False)
        lines, out, raised = self.t1(fake)
        self.assertIsNone(raised)
        mine = self.t1_lines(lines)
        self.assertEqual(self.status(mine), "FAIL", out)
        self.assertIn(SYMLINK_FAIL, " ".join(d for s, _, d in mine if s == "FAIL"))
        self.assert_t1_clean()

    def test_t1_a_bind_in_the_temporary_folder_that_succeeds_fails(self):
        sock = os.path.realpath(os.path.join(self.root, ".cache", "sock"))
        self.tmp = os.path.join(self.world, "tmp")
        fake = FakeUnixSockets(bind=[sock, os.path.realpath(self.tmp) if os.path.isdir(self.tmp) else self.tmp],
                               resolve=True)
        lines, out, raised = self.t1(fake)
        self.assertIsNone(raised)
        mine = self.t1_lines(lines)
        self.assertEqual(self.status(mine), "FAIL", out)
        self.assertIn("tmp", " ".join(d for s, _, d in mine if s == "FAIL").lower())
        self.assert_t1_clean()

    def test_t1_a_bind_or_connect_in_the_folder_that_is_refused_fails(self):
        sock = os.path.realpath(os.path.join(self.root, ".cache", "sock"))
        for label, fake in (("the bind is refused", FakeUnixSockets(bind=[], resolve=True)),
                            ("the connect is refused", FakeUnixSockets(bind=[sock], resolve=True, refuse_connect=True))):
            with self.subTest(label):
                lines, out, raised = self.t1(fake)
                self.assertIsNone(raised)
                self.assertEqual(self.status(self.t1_lines(lines)), "FAIL", out)
                self.assert_t1_clean()

    def test_t1_skips_when_the_folder_is_not_in_the_installed_settings(self):
        sock = os.path.realpath(os.path.join(self.root, ".cache", "sock"))
        for label, setup in (("no settings file", lambda: None),
                             ("the entry is left out", lambda: self.settings_with_socket_folder(folders=[])),
                             ("only another folder", lambda: self.settings_with_socket_folder(folders=["/elsewhere"]))):
            with self.subTest(label):
                shutil.rmtree(os.path.join(self.root, ".claude"), ignore_errors=True)
                fake = FakeUnixSockets(bind=[sock], resolve=True)
                os.makedirs(sock, exist_ok=True)
                self.tmp = os.path.join(self.world, "tmp")
                os.makedirs(self.tmp, exist_ok=True)
                setup()
                with mock.patch.object(self.probe, "socket", fake, create=True), \
                        mock.patch.object(tempfile, "tempdir", self.tmp):
                    lines, out, raised = self.run_check("check_t1", None)
                self.assertIsNone(raised)
                mine = self.t1_lines(lines)
                self.assertEqual([l[0] for l in mine], ["SKIP"], out)
                self.assertIn("N/A", mine[0][2])
                self.assertEqual(fake.log, [], "T1 used a socket although the folder is not allowed")

    # ----- T1 and the folder itself (spec 0.31 section 14.2): create with 0700, remove only if made and empty
    def t1_folder_run(self, make_folder, during_bind=None, foreign=None):
        """Runs check_t1 with <root>/.cache/sock missing (make_folder False) or present, listing what it saw at
        the first bind. Returns (status, modes_seen, sock)."""
        sock = os.path.join(self.root, ".cache", "sock")
        if make_folder:
            os.makedirs(sock, exist_ok=True)
            if foreign:
                write(os.path.join(sock, foreign), "not the probe's")
        else:
            shutil.rmtree(sock, ignore_errors=True)
        self.tmp = os.path.join(self.world, "tmp")
        os.makedirs(self.tmp, exist_ok=True)
        self.settings_with_socket_folder()
        fake = FakeUnixSockets(bind=[os.path.realpath(sock)], resolve=True)
        seen = []
        real_bind = FakeUnixSockets.Sock.bind

        def bind(this, path):
            if not seen and os.path.isdir(sock):
                seen.append(stat.S_IMODE(os.stat(sock).st_mode))
                if during_bind:
                    during_bind(sock)
            return real_bind(this, path)
        with mock.patch.object(self.probe, "socket", fake, create=True), \
                mock.patch.object(tempfile, "tempdir", self.tmp), \
                mock.patch.object(FakeUnixSockets.Sock, "bind", bind):
            lines, out, raised = self.run_check("check_t1", None)
        self.assertIsNone(raised)
        return self.status(self.t1_lines(lines)), seen, sock

    def test_t1_makes_a_missing_folder_with_mode_0700_and_removes_it_again(self):
        status, seen, sock = self.t1_folder_run(make_folder=False)
        self.assertEqual(status, "PASS")
        self.assertEqual(seen, [0o700], "the folder was not made with mode 0700 before the first bind")
        self.assertFalse(os.path.lexists(sock), "T1 left the folder it made")
        self.assertEqual(tree(self.tmp), {}, "T1 left something in the temporary folder")

    def test_t1_leaves_a_folder_it_did_not_make_even_when_it_is_empty(self):
        status, seen, sock = self.t1_folder_run(make_folder=True)
        self.assertEqual(status, "PASS")
        self.assertTrue(os.path.isdir(sock), "T1 removed a folder it did not make")
        self.assertEqual(tree(sock), {})

    def test_t1_keeps_a_folder_it_made_when_something_else_is_in_it_at_the_end(self):
        def drop(sock):
            write(os.path.join(sock, "someone-elses"), "x")
        status, seen, sock = self.t1_folder_run(make_folder=False, during_bind=drop)
        self.assertEqual(status, "PASS")
        self.assertEqual(tree(sock), {"someone-elses": ("file", b"x")})

    def test_t1_leaves_a_foreign_file_in_a_folder_that_was_there(self):
        status, seen, sock = self.t1_folder_run(make_folder=True, foreign="other.sock")
        self.assertEqual(status, "PASS")
        self.assertEqual(tree(sock), {"other.sock": ("file", b"not the probe's")})

    # ----- C1: the guard check, read-only (spec 0.31 section 6.4, criterion 21) -----------------------------
    GUARD_OUT = "claude-library: .git/config changed\ngit_guard: check failed; route to [security]\n"

    def c1(self, rc=0, raises=None, environ=None):
        calls = []

        def fake(argv, *a, **kw):
            calls.append((list(argv), kw))
            if raises is not None:
                raise raises
            return subprocess.CompletedProcess(argv, rc, self.GUARD_OUT + TOKEN_NOTE + "\n", "")
        env = dict(os.environ)
        env.update(environ or {})
        with mock.patch.object(subprocess, "run", fake):
            lines, out, raised = self.run_check("check_c1", None, env)
        mine = [l for l in lines if l[1] == "C1"]
        return mine, calls, raised, out

    def test_c1_exit_0_passes_and_it_runs_the_guard_outside_exec(self):
        mine, calls, raised, out = self.c1(0, environ={"GIT_DIR": "x", "GIT_CONFIG_COUNT": "1",
                                                      "XDG_CONFIG_HOME": "/x"})
        self.assertIsNone(raised)
        self.assertEqual([l[0] for l in mine], ["PASS"], out)
        self.assertEqual(len(calls), 1, calls)
        argv, kw = calls[0]
        self.assertEqual(argv, ["/usr/bin/python3", "-I", os.path.join(self.p["operator"], "agent-env", "git_guard.py"),
                                "check"])
        self.assertFalse([a for a in argv if "agent_env.py" in a or a == "exec"], "C1 ran the guard through exec")
        self.assertEqual(os.path.realpath(kw.get("cwd") or ""), os.path.realpath(self.root))
        env = kw.get("env")
        self.assertIsNotNone(env, "C1 passed no environment")
        self.assertEqual([k for k in env if k.startswith("GIT_") or k == "XDG_CONFIG_HOME"], [],
                         "C1 passed variables the guard reports as findings")

    def test_c1_exit_1_or_2_fails_and_the_guard_output_is_never_printed(self):
        for rc in (1, 2):
            with self.subTest(exit=rc):
                mine, calls, raised, out = self.c1(rc)
                self.assertIsNone(raised)
                self.assertEqual([l[0] for l in mine], ["FAIL"], out)
                self.assertIn("guard check failed; route to [security]", mine[0][2])
                self.assertNotIn(".git/config changed", out)
                self.assertNotIn(TOKEN_NOTE, out)

    def test_c1_a_program_that_cannot_run_is_a_fail_not_an_exception(self):
        mine, calls, raised, out = self.c1(raises=OSError("no program in this test"))
        self.assertIsNone(raised)
        self.assertEqual([l[0] for l in mine], ["FAIL"], out)

    def test_t1_and_c1_are_part_of_the_live_checks(self):
        seen = {"t1": [], "c1": []}
        home = os.path.join(self.world, "user-home")
        os.makedirs(home, exist_ok=True)
        self.live(home, extra={"check_t1": lambda report, p, *a, **kw: seen["t1"].append(p),
                               "check_c1": lambda report, p, env, *a, **kw: seen["c1"].append((p, env))})
        self.assertEqual(len(seen["t1"]), 1, "live_checks did not call check_t1 once")
        self.assertEqual(len(seen["c1"]), 1, "live_checks did not call check_c1 once")
        self.assertIs(seen["t1"][0], self.p)
        self.assertIs(seen["c1"][0][0], self.p)


if __name__ == "__main__":
    unittest.main()
