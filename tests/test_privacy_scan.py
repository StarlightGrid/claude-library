"""Acceptance tests for the privacy digest in tools/privacy_scan.py
(specs/0.18-agent-sandbox.md section 7, criterion 14; card 0.18).

Run from the workspace root:

    python3 -m unittest discover -s claude-library/tests

Standard library only. The scan runs as a subprocess. Every test builds a
throwaway world in a new temporary folder: a config file passed with
--config, a secrets file holding a made-up denylist, an operator folder for
the digest, a fake HOME with a fake global git identity, and fixture
repositories. No test reads the real operator/ folder, secrets file, HOME
or git identity. USER and LOGNAME are set to a made-up name, so the scan's
user-name check uses that instead of the real one.

Pinned by these tests (spec 0.18 section 7 leaves them open):
- `privacy_scan.py --write-digest --config <file>` and
  `privacy_scan.py <repo> --config <file>` read the paths from <file>; the
  digest is <paths.operator>/privacy-digest.json.
- A digest match is reported as the file name followed by its line number
  (for example `notes.txt:3` or `notes.txt line 3`), never the value.
- Exit codes: 0 clean, 1 a finding, 3 a private source is unreadable and no
  digest exists.

If privacy_scan.py has no --config or --write-digest option yet, every test
fails before running it: without --config it would read the real operator
config and secrets file.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(LIBRARY, "tools", "privacy_scan.py")
TIMEOUT = 120

# Made-up private values. None of them may appear in the digest or in any output.
DENYLIST = ["Zorblax Quintavus", "Plimbrook"]
GIT_NAME = "Fake Scanner Person"
GIT_EMAIL = "scanner@example.invalid"
FAKE_USER = "fakescanuser"
SECRET_WORDS = ["zorblax", "quintavus", "plimbrook", "fake scanner person", "scanner@example.invalid",
                FAKE_USER]
DIGEST_HINT = "--write-digest"
ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


def require_tool():
    if not os.path.isfile(TOOL):
        raise AssertionError("privacy_scan.py not found")
    with open(TOOL, encoding="utf-8") as f:
        source = f.read()
    for option in ("--config", "--write-digest"):
        if option not in source:
            raise AssertionError("privacy_scan.py has no %s option (spec 0.18 section 7); not run, because "
                                 "without --config it would read the real operator config" % option)


@unittest.skipIf(ROOT, "mode 000 does not stop root")
class PrivacyDigestTest(unittest.TestCase):

    maxDiff = None

    def setUp(self):
        require_tool()
        self.world = os.path.realpath(tempfile.mkdtemp(prefix="ps-"))
        self.addCleanup(self.cleanup)
        self.operator = os.path.join(self.world, "operator")
        self.secrets = os.path.join(self.world, "secrets")
        self.secrets_file = os.path.join(self.secrets, "test.secrets.env")
        self.home = os.path.join(self.world, "home")
        self.digest = os.path.join(self.operator, "privacy-digest.json")
        self.config = os.path.join(self.world, "config.json")
        os.makedirs(self.operator)
        write(self.secrets_file, "# test fixture\nSCAN_DENYLIST=%s\n" % ",".join(DENYLIST), 0o600)
        write(os.path.join(self.home, ".gitconfig"),
              "[user]\n\tname = %s\n\temail = %s\n" % (GIT_NAME, GIT_EMAIL))
        write(self.config, json.dumps({
            "schemaVersion": 1, "githubMode": "agent",
            "git": {"authorName": "Starlight Test Agent",
                    "authorEmail": "0+starlight-test-agent@users.noreply.github.com"},
            "paths": {"root": os.path.join(self.world, "root"), "operator": self.operator,
                      "base": self.world, "home": os.path.join(self.world, "starlight-home"),
                      "secrets": self.secrets, "secretsFile": self.secrets_file},
        }, indent=2) + "\n")

    def cleanup(self):
        if os.path.exists(self.secrets_file):
            os.chmod(self.secrets_file, 0o600)
        shutil.rmtree(self.world, ignore_errors=True)

    def env(self):
        drop = ("GIT_", "GH_", "GITHUB_", "SSH_", "CLAUDE", "STARLIGHT_", "XDG_")
        env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
        env.pop("EMAIL", None)
        env.update({"HOME": self.home, "XDG_CONFIG_HOME": os.path.join(self.home, ".config"),
                    "GIT_CONFIG_GLOBAL": os.path.join(self.home, ".gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
                    "USER": FAKE_USER, "LOGNAME": FAKE_USER, "LNAME": FAKE_USER, "USERNAME": FAKE_USER,
                    "LANG": "C", "LC_ALL": "C"})
        return env

    def run_scan(self, *args):
        return subprocess.run([sys.executable, TOOL] + list(args), cwd=self.world, env=self.env(),
                              capture_output=True, text=True, timeout=TIMEOUT)

    def write_digest(self):
        return self.run_scan("--write-digest", "--config", self.config)

    def scan(self, repo):
        return self.run_scan(repo, "--config", self.config)

    def repo(self, name, text):
        path = os.path.join(self.world, name)
        env = self.env()
        env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        subprocess.run(["git", "init", "-q", path], env=env, check=True, capture_output=True)
        write(os.path.join(path, "notes.txt"), text)
        return path

    def assert_no_value(self, text, label):
        low = text.lower()
        for w in SECRET_WORDS:
            self.assertNotIn(w, low, "%s shows a private value" % label)

    def lock_denylist(self):
        os.chmod(self.secrets_file, 0)

    # 14 --------------------------------------------------------------------
    def test_ac14a_write_digest_holds_no_plain_value(self):
        r = self.write_digest()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_no_value(r.stdout + r.stderr, "--write-digest output")
        self.assertTrue(os.path.isfile(self.digest), "no <operator>/privacy-digest.json")
        self.assertEqual(stat.S_IMODE(os.stat(self.digest).st_mode), 0o600)
        with open(self.digest, encoding="utf-8") as f:
            raw = f.read()
        self.assert_no_value(raw, "the digest")
        data = json.loads(raw)
        self.assertEqual(data.get("schema"), 1)
        self.assertRegex(data.get("salt", ""), r"^[0-9a-f]{32}$")
        values = data.get("values")
        self.assertIsInstance(values, list)
        self.assertTrue(values)
        for v in values:
            self.assertEqual(sorted(v), ["sha256", "words"])
            self.assertIsInstance(v["words"], int)
            self.assertGreaterEqual(v["words"], 1)
            self.assertRegex(v["sha256"], r"^[0-9a-f]{64}$")
        words = [v["words"] for v in values]
        self.assertIn(2, words, "no two-word entry (the denylisted 'Zorblax Quintavus')")
        self.assertIn(3, words, "no three-word entry (the global git name)")

    def test_ac14b_digest_fallback_finds_a_value_without_printing_it(self):
        r = self.write_digest()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        dirty = self.repo("dirty", "first line\nsecond line\nwe met Zorblax,  QUINTAVUS today\n")
        clean = self.repo("clean", "first line\nnothing private here\n")
        self.lock_denylist()
        with self.subTest("a denylisted two-word value is found by file and line"):
            r = self.scan(dirty)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 1, out)
            self.assertRegex(out, r"notes\.txt\W+(line\W+)?3\b")
            self.assert_no_value(out, "the scan output")
        with self.subTest("control: a clean repository passes on the digest"):
            r = self.scan(clean)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_ac14c_unreadable_source_and_no_digest_exits_3(self):
        clean = self.repo("clean", "first line\nnothing private here\n")
        self.lock_denylist()
        r = self.scan(clean)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn(DIGEST_HINT, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(self.digest), "the scan wrote a digest itself")

    def test_ac14e_unreadable_git_identity_and_no_digest_exits_3(self):
        # Spec 0.18 section 7 fails closed for every private source, not only the denylist.
        clean = self.repo("clean", "first line\nnothing private here\n")
        gitconfig = os.path.join(self.home, ".gitconfig")
        os.chmod(gitconfig, 0)
        try:
            r = self.scan(clean)
        finally:
            os.chmod(gitconfig, 0o644)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn(DIGEST_HINT, r.stdout + r.stderr)
        self.assert_no_value(r.stdout + r.stderr, "the scan output")
        self.assertFalse(os.path.exists(self.digest), "the scan wrote a digest itself")

    def test_ac14d_readable_sources_work_as_before(self):
        dirty = self.repo("dirty", "first line\nwe met Zorblax Quintavus today\n")
        clean = self.repo("clean", "first line\nnothing private here\n")
        with self.subTest("denylisted value found, no digest needed"):
            r = self.scan(dirty)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 1, out)
            self.assertIn("notes.txt", out)
            self.assert_no_value(out, "the scan output")
        with self.subTest("global git name found"):
            r = self.scan(self.repo("gitname", "signed by Fake Scanner Person\n"))
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        with self.subTest("clean repository passes, no digest needed"):
            r = self.scan(clean)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(self.digest))


if __name__ == "__main__":
    unittest.main()
