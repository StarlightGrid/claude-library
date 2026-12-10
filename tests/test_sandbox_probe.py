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
"""

import json
import os
import pwd
import shlex
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_REL = "tools/sandbox_probe.py"
TOOL = os.path.join(LIBRARY, TOOL_REL)
TIMEOUT = 60
CONTENT = "fixture-content-must-never-be-printed"
LINE = re.compile(r"^(PASS|FAIL|SKIP) (\S+)( .*)?$")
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
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None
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


if __name__ == "__main__":
    unittest.main()
