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
- Exit codes: 0 clean, 1 a finding, 2 the file list or a listed file cannot
  be read (third amendment, criterion 34), 3 a private source is unreadable
  and no digest exists.

Neutralised identity (GREEN 1ef226f): GIT_CONFIG_GLOBAL=/dev/null, a
GIT_CONFIG_GLOBAL naming a missing file, or no global file at all is an
unreadable source (digest, or exit 3 without one); a readable global file
with no name is "none set" and needs no digest.

Review carry-overs after f70e664: a listed file whose lstat raises an
OSError other than FileNotFoundError exits 2 ("cannot read <rel>"); a
listed file that is gone is still skipped (L1). --write-digest with no
paths.operator, or one naming a missing folder, exits 2 with a message, no
traceback and no absolute path (stage 4 low 2).

Fourth amendment (section 7, M1, criterion 44): the history pass runs a
fake `gitleaks` first on PATH that logs its arguments and git environment and
prints a scripted output holding a fixture marker. Pinned: "gitleaks history
scan failed: <reason>" and "gitleaks history scan did not run: <reason>" as
the spec words them; PASS and FAIL lines are matched with any spacing after
the word. That the scan's own os.environ is unchanged is checked through the
`gitleaks dir` call, which still sees the test's GIT_CONFIG_GLOBAL. Most
--history cases use the fake gitleaks; the cases named "real gitleaks"
(49l, 50e, 51c, 51d, 52e) run the installed one and are skipped without it.
Without --history, a gitleaks missing from PATH is a SKIP (criterion 44).

Fifth amendment (section 7, M-1 and L3, criterion 44): `gitleaks git` gets
--no-color; coloured output (ANSI escape bytes, as gitleaks 8.30.1 prints
it) is parsed; the summary's count must equal `git rev-list --all --count`
whatever it is, else "commit count mismatch (<n> of <count>)" (this replaces
the "0 commits scanned" reason); a repository with .git/shallow fails with
"gitleaks history scan failed: shallow repository" and gitleaks is not started.

Sixth amendment (criterion 49, criterion 44 addition): with --history, a
.git/info/attributes of any type, a .gitattributes anywhere in the work tree
(any case, tracked, untracked or ignored) or in any commit of `git log --all`
exits 2 with one exact line per hit ("attributes file present: <path>" or
"attributes file in history: <path>", in the section 7 order), then the
closing line, and no `gitleaks git` call. The check runs after the shallow
check and the commit count. A failing `git log` is "cannot list the history
of <repo folder name>". `gitleaks git` gets GIT_ATTR_NOSYSTEM=1 and no
GIT_ATTR_SOURCE. gitleaks output that is not valid UTF-8 exits 2 with
"gitleaks history scan failed: gitleaks output unreadable", no traceback.

Seventh amendment (criterion 49, items 49i to 49l): with --history, a
symlink in the work tree whose target is a folder is a hit
("symlinked folder in work tree: <path>"; dangling links and links to files
are not), and the walk never follows it. A .gitattributes added only by a
merge commit is "attributes file in history". `gitleaks git` gets
--log-opts "--full-history --all --text --no-textconv --no-ext-diff" and
GIT_CONFIG_COUNT=1, GIT_CONFIG_KEY_0=core.attributesFile,
GIT_CONFIG_VALUE_0=/dev/null. With the real gitleaks installed, history_pass
with the attributes pre-check patched out must still report a made-up token
hidden by .git/info/attributes.

Eighth amendment (criterion 50): the --history order is the shallow check,
the history-rewrite check (`privacy_scan.rewrite_check(repo)`), the commit
count, the attributes check, then gitleaks. A ref under refs/replace/ (loose
or packed) prints "history rewrite present: refs/replace/<sha>", and a
.git/info/grafts of any type prints "history rewrite present:
.git/info/grafts" (replace lines first), then "gitleaks history scan did not
run: history rewrite found; do not commit": exit 2, no `gitleaks git` call. A
failing `git for-each-ref` is "cannot list the refs of <repo folder name>".
gitleaks and the scan's rev-list and log listing get GIT_NO_REPLACE_OBJECTS=1.
Caller GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE never redirect the scan, and
none of SCRUBBED_GIT_VARS reaches gitleaks. With the real gitleaks,
history_pass with rewrite_check patched out must report a made-up token
hidden behind a replace ref.

Ninth amendment (criterion 51; 49k's expected --log-opts value and argument
list change with it): `gitleaks git` gets exactly the GL_GIT_ARGS list (with
--ignore-gitleaks-allow and --diff-merges=first-parent), runs with the
repository as its working folder and with no GITLEAKS_* variable; the fake
gitleaks also logs $0, its working folder and the names of its GITLEAKS_*
variables. A .gitleaks.toml or .gitleaksignore (any case) in the work tree,
the index or the history prints "gitleaks config present: <path>" or
"gitleaks config in history: <path>" after the attributes group, then
"gitleaks history scan did not run: gitleaks config found; do not commit".
With the real gitleaks: an evil merge's content and a `gitleaks:allow` line
are reported; history_pass is patched through `privacy_scan.commit_count`.

Tenth amendment (criterion 52): `privacy_scan.ref_check(repo, env)` runs
after rewrite_check and before commit_count; a ref that does not peel to a
commit prints "ref does not point to a commit: <refname>", then REF_CLOSING
(exit 2, no gitleaks). `privacy_scan.history_patterns(repo, env)` runs the
scan's PATTERNS over the added lines of HISTORY_PATTERN_ARGS's patch after
the gitleaks history line and prints one "PASS  <name> (history)" or
"FAIL  <name> (history) found in: <hash> <path>, ..." line per pattern.
Every FAIL line names files only, never a value, and every printed path,
ref and folder name goes through `privacy_scan.shown` (control characters
as \\xNN). The direct real-gitleaks cases (49l, 50e, 51c, 51d) patch
history_patterns to return 0, so they still test gitleaks alone. Made-up
tokens, emails, paths, IPs and keys are built at run time, and no assertion
message shows one.

Eleventh amendment (criterion 53; 52f's argument-list check changes with
it): the history patch is split on "\\n" only, so FF, a lone CR, U+2028,
U+0085 or a forged `commit 0` inside an added line cannot hide what follows
it, and a CRLF line still matches. HISTORY_PATTERN_ARGS gains
--encoding=UTF-8 and --root right after `log`, so a fixture's own
i18n.logOutputEncoding=UTF-16 or log.showRoot=false (written by the test in
its temporary world) cannot blind the step. The step is
`privacy_scan.history_patterns(repo, env, count)` and fails closed ("no
commits read from <name>" or "commit count mismatch (<read> of <count>)")
unless it read every commit. One trailing tab is removed from a `+++` name.

If privacy_scan.py has no --config or --write-digest option yet, every test
fails before running it: without --config it would read the real operator
config and secrets file.
"""

import json
import os
import re
import shlex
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
# In every scripted gitleaks output (criterion 44). It must never appear in the scan's output.
GL_MARKER = "GLEAKS-FIXTURE-OUTPUT-never-printed"
# Criterion 49: in every planted attributes file; it must never appear in the scan's output.
ATTR_MARKER = "ATTR-CONTENT-MARKER-never-printed"
ATTR_TEXT = "secret.txt -diff\n# %s\n" % ATTR_MARKER
ATTR_CLOSING = "gitleaks history scan did not run: attributes file found; do not commit"
ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
# Criterion 50 (eighth amendment).
REWRITE_CLOSING = "gitleaks history scan did not run: history rewrite found; do not commit"
SCRUBBED_GIT_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                     "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_REPLACE_REF_BASE",
                     "GIT_GRAFT_FILE")
# Criterion 51 (ninth amendment).
GL_LOG_OPTS = "--full-history --all --text --no-textconv --no-ext-diff --diff-merges=first-parent"
GLCONFIG_CLOSING = "gitleaks history scan did not run: gitleaks config found; do not commit"
GLCONFIG_MARKER = "GLCONFIG-CONTENT-MARKER-never-printed"
# Criterion 52 (tenth amendment).
REF_CLOSING = "gitleaks history scan did not run: non-commit ref found; do not commit"
PATTERN_NAMES = ("email address", "personal path", "private IP", "token", "private key")     # PATTERNS order
# Criterion 53 (eleventh amendment): --encoding=UTF-8 and --root right after `log` (52f expects this list too).
HISTORY_PATTERN_ARGS = ["git", "log", "--encoding=UTF-8", "--root", "--all", "-p", "--text", "--no-textconv",
                        "--no-ext-diff", "--diff-merges=first-parent", "--no-color", "--no-relative",
                        "--no-show-signature", "--src-prefix=a/", "--dst-prefix=b/", "--format=commit %h"]


def gl_git_args(repo):
    """The `gitleaks git` arguments after the program (criterion 51a)."""
    return ["git", repo, "--no-banner", "--redact", "--exit-code", "1", "--log-level", "info", "--no-color",
            "--ignore-gitleaks-allow", "--log-opts", GL_LOG_OPTS]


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

    # 34 (third amendment): the file list fails closed -------------------------
    def real_git(self):
        git = shutil.which("git", path=self.env().get("PATH", ""))
        self.assertTrue(git, "fixture: git not found")
        return git

    def fake_git(self, body):
        """A folder holding a fake `git` (a shell script ending in `body`), for putting first on PATH."""
        folder = os.path.join(self.world, "fakebin-git")
        write(os.path.join(folder, "git"), "#!/bin/sh\n" + body, 0o755)
        return folder

    def scan_with(self, repo, path):
        env = self.env()
        env["PATH"] = path
        return subprocess.run([sys.executable, TOOL, repo, "--config", self.config], cwd=self.world, env=env,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def raw_repo(self, name, files):
        """A repository whose working tree holds exactly `files` ({name: bytes})."""
        path = os.path.join(self.world, name)
        env = self.env()
        env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        subprocess.run(["git", "init", "-q", path], env=env, check=True, capture_output=True)
        for n, data in files.items():
            with open(os.path.join(path, n), "wb") as f:
                f.write(data)
        return path

    def assert_not_clean(self, r, code, text, label):
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, code, "%s: %s" % (label, out))
        self.assertIn(text, out, label)
        self.assertNotIn("CLEAN", out, "%s: the scan says CLEAN" % label)

    def test_ac34a_ls_files_failing_exits_2(self):
        repo = self.repo("repo", "first line\nnothing private here\n")
        fake = self.fake_git('for a in "$@"; do [ "$a" = ls-files ] && exit 128; done\nexec %s "$@"\n'
                             % shlex.quote(self.real_git()))
        r = self.scan_with(repo, fake + os.pathsep + self.env()["PATH"])
        self.assert_not_clean(r, 2, "cannot list the files", "git ls-files exits 128")

    def test_ac34b_git_that_cannot_start_exits_2(self):
        r = self.write_digest()      # so an identity lookup that cannot start git still has the digest
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        repo = self.repo("repo", "first line\nnothing private here\n")
        empty = os.path.join(self.world, "empty-path")
        os.makedirs(empty)
        r = self.scan_with(repo, empty)
        self.assert_not_clean(r, 2, "git did not start", "no git on PATH")
        # the whole section 7 message: the file list failed, and why
        self.assertIn("cannot list the files", r.stdout + r.stderr, "no git on PATH")

    @unittest.skipIf(ROOT, "mode 000 does not stop root")
    def test_ac34c_unreadable_listed_file_exits_2(self):
        repo = self.raw_repo("repo", {"notes.txt": b"nothing private here\n", "locked.txt": b"locked\n"})
        locked = os.path.join(repo, "locked.txt")
        os.chmod(locked, 0)
        try:
            r = self.scan(repo)
        finally:
            os.chmod(locked, 0o644)
        self.assert_not_clean(r, 2, "cannot read locked.txt", "a listed file of mode 000")

    def test_ac34d_binary_file_is_skipped(self):
        repo = self.raw_repo("repo", {"notes.txt": b"nothing private here\n", "blob.bin": b"\xff\xfe\x00\x81binary"})
        r = self.scan(repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_ac34e_no_listed_file_readable_as_text_exits_2(self):
        repo = self.raw_repo("repo", {"blob.bin": b"\xff\xfe\x00\x81binary"})
        r = self.scan(repo)
        self.assert_not_clean(r, 2, "scanned 0 of 1 files", "only an invalid UTF-8 file listed")

    def test_ac34f_ls_files_runs_without_personal_git_configuration(self):
        log = os.path.join(self.world, "git-env.log")
        fake = self.fake_git('{ printf "%%s " "$@"; printf "| GLOBAL=%%s NOSYSTEM=%%s\\n" '
                             '"${GIT_CONFIG_GLOBAL-unset}" "${GIT_CONFIG_NOSYSTEM-unset}"; } >> %s\n'
                             'exec %s "$@"\n' % (shlex.quote(log), shlex.quote(self.real_git())))
        repo = self.repo("dirty", "first line\nwe met Zorblax Quintavus today\n")
        r = self.scan_with(repo, fake + os.pathsep + self.env()["PATH"])
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, "the denylisted value was not found: " + out)
        self.assertIn("notes.txt", out)
        self.assert_no_value(out, "the scan output")
        with open(log, encoding="utf-8") as f:
            calls = [l for l in f.read().splitlines() if "ls-files" in l.split("|")[0]]
        self.assertTrue(calls, "the scan did not run git ls-files")
        for c in calls:
            self.assertIn("GLOBAL=/dev/null NOSYSTEM=1", c, "git ls-files ran with the personal git configuration")

    def test_ac34g_unreadable_identity_uses_the_digest_and_still_scans(self):
        r = self.write_digest()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        repo = self.repo("clean", "first line\nnothing private here\n")
        gitconfig = os.path.join(self.home, ".gitconfig")
        os.chmod(gitconfig, 0)
        try:
            r = self.scan(repo)
        finally:
            os.chmod(gitconfig, 0o644)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertRegex(out, r"Scanning [1-9][0-9]* files", "the scan listed no file")
        self.assertRegex(out, r"digest \([^)]*global git[^)]*unreadable\)", "no digest line for the git identity")
        self.assert_no_value(out, "the scan output")

    # Neutralised global git identity (spec 0.18 section 7; GREEN 1ef226f) ---------
    def scan_env(self, repo, **changes):
        """The scan with env changes; a value of None removes the variable."""
        env = self.env()
        for k, v in changes.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        return subprocess.run([sys.executable, TOOL, repo, "--config", self.config], cwd=self.world, env=env,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def neutralised(self):
        """(label, env changes, prepare) for each way the global identity is neutralised. `prepare` runs
        after the digest is written (which needs the identity) and before the scan."""
        gitconfig = os.path.join(self.home, ".gitconfig")
        return (("GIT_CONFIG_GLOBAL=/dev/null", {"GIT_CONFIG_GLOBAL": "/dev/null"}, lambda: None),
                ("GIT_CONFIG_GLOBAL names a missing file",
                 {"GIT_CONFIG_GLOBAL": os.path.join(self.world, "no-such-gitconfig")}, lambda: None),
                ("no global file at all", {"GIT_CONFIG_GLOBAL": None}, lambda: os.remove(gitconfig)))

    def test_ac14f_neutralised_identity_uses_the_digest(self):
        for label, changes, prepare in self.neutralised():
            with self.subTest(label):
                if os.path.exists(self.digest):
                    os.remove(self.digest)
                write(os.path.join(self.home, ".gitconfig"),
                      "[user]\n\tname = %s\n\temail = %s\n" % (GIT_NAME, GIT_EMAIL))
                r = self.write_digest()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                prepare()
                clean = self.repo("clean-%d" % len(os.listdir(self.world)), "first line\nnothing private here\n")
                dirty = self.repo("dirty-%d" % len(os.listdir(self.world)),
                                  "first line\nsigned by Fake Scanner Person\n")
                r = self.scan_env(clean, **changes)
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 0, "%s: %s" % (label, out))
                self.assertRegex(out, r"digest \([^)]*global git[^)]*unreadable\)",
                                 "%s: the identity was not treated as unreadable" % label)
                r = self.scan_env(dirty, **changes)
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 1, "%s: the git name was not found through the digest: %s"
                                 % (label, out))
                self.assertRegex(out, r"notes\.txt\W+(line\W+)?2\b")
                self.assert_no_value(out, "%s: the scan output" % label)

    def test_ac14g_neutralised_identity_without_a_digest_exits_3(self):
        for label, changes, prepare in self.neutralised():
            with self.subTest(label):
                write(os.path.join(self.home, ".gitconfig"), "[user]\n\tname = %s\n" % GIT_NAME)
                prepare()
                clean = self.repo("clean-%d" % len(os.listdir(self.world)), "first line\nnothing private here\n")
                r = self.scan_env(clean, **changes)
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 3, "%s: %s" % (label, out))
                self.assertIn(DIGEST_HINT, out)
                self.assertNotIn("CLEAN", out)
                self.assertFalse(os.path.exists(self.digest), "the scan wrote a digest itself")

    def test_ac14h_readable_global_file_without_a_name_is_none_set(self):
        clean = self.repo("clean", "first line\nnothing private here\n")
        for label, text in (("a [core] section only", "[core]\n\tautocrlf = false\n"),
                            ("an empty file", "")):
            with self.subTest(label):
                write(os.path.join(self.home, ".gitconfig"), text)
                r = self.scan(clean)
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 0, "%s: %s" % (label, out))
                self.assertNotIn("digest", out.lower(), "%s: a readable file with no name used the digest" % label)
                self.assertFalse(os.path.exists(self.digest))

    # Review carry-over L1 (GREEN 1ef226f): a listed file whose lstat fails --------
    @unittest.skipIf(ROOT, "mode 000 does not stop root")
    def test_ac34h_listed_file_that_cannot_be_checked_exits_2(self):
        repo = self.raw_repo("repo", {"notes.txt": b"nothing private here\n"})
        sub = os.path.join(repo, "sub")
        write(os.path.join(sub, "locked.txt"), "locked\n")
        env = self.env()
        env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        subprocess.run(["git", "-C", repo, "add", "sub/locked.txt"], env=env, check=True, capture_output=True)
        os.chmod(sub, 0o600)            # listable, not searchable: lstat of sub/locked.txt raises EACCES
        try:
            self.assertRaises(PermissionError, os.lstat, os.path.join(sub, "locked.txt"))
            r = self.scan(repo)
        finally:
            os.chmod(sub, 0o755)
        self.assert_not_clean(r, 2, "cannot read sub/locked.txt", "lstat of a listed file raises EACCES")

    def test_ac34i_listed_file_that_is_gone_is_skipped(self):
        repo = self.raw_repo("repo", {"notes.txt": b"nothing private here\n", "gone.txt": b"soon gone\n"})
        env = self.env()
        env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        subprocess.run(["git", "-C", repo, "add", "gone.txt"], env=env, check=True, capture_output=True)
        os.remove(os.path.join(repo, "gone.txt"))     # still listed by ls-files -c: FileNotFoundError
        r = self.scan(repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    # Stage 4 review low 2: --write-digest with no usable paths.operator ------------
    def test_ac14i_write_digest_without_the_operator_folder_exits_2(self):
        missing = os.path.join(self.world, "no-such-operator")
        with open(self.config, encoding="utf-8") as f:
            cfg = json.load(f)
        for label, value in (("paths.operator names a missing folder", missing), ("no paths.operator", None)):
            with self.subTest(label):
                if value is None:
                    cfg["paths"].pop("operator", None)
                else:
                    cfg["paths"]["operator"] = value
                write(self.config, json.dumps(cfg))
                r = self.write_digest()
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 2, "%s: %s" % (label, out))
                self.assertNotIn("Traceback", out, "%s: a traceback" % label)
                self.assertNotIn(self.world, out, "%s: the message holds an absolute path" % label)
                self.assertFalse(os.path.exists(missing), "%s: the operator folder was created" % label)
                self.assertFalse(os.path.exists(self.digest), "%s: a digest was written" % label)
                self.assert_no_value(out, "%s: the output" % label)

    # 44 (fourth amendment, M1): the history pass fails closed -------------------
    def history_repo(self, name, commits):
        """A fixture repository with `commits` commits made by the real git, with no personal configuration."""
        path = self.raw_repo(name, {"notes.txt": b"first line\nnothing private here\n"})
        env = self.env()
        env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "Starlight Test Agent",
                    "GIT_AUTHOR_EMAIL": "0+starlight-test-agent@users.noreply.github.com",
                    "GIT_COMMITTER_NAME": "Starlight Test Agent",
                    "GIT_COMMITTER_EMAIL": "0+starlight-test-agent@users.noreply.github.com",
                    "GIT_CEILING_DIRECTORIES": self.world})
        for i in range(commits):
            with open(os.path.join(path, "notes.txt"), "a", encoding="utf-8") as f:
                f.write("line %d\n" % i)
            for cmd in (["add", "notes.txt"], ["-c", "commit.gpgsign=false", "commit", "-q", "--no-verify",
                                                "-m", "fixture commit %d" % i]):
                subprocess.run(["git", "-C", path] + cmd, env=env, check=True, capture_output=True, timeout=TIMEOUT)
        return path

    def fake_gitleaks(self, output="", code=0, stream="stderr", mode=0o755, raw=b""):
        """A folder holding a fake `gitleaks`: every call logs its arguments and git environment; `gitleaks
        git` prints `raw` (bytes, written with printf octal escapes), then `output` (plus the fixture marker)
        on `stream` and exits `code`; `gitleaks dir` exits 0."""
        folder = os.path.join(self.world, "fakebin-gitleaks")
        shutil.rmtree(folder, ignore_errors=True)
        self.gl_log = os.path.join(self.world, "gitleaks.log")
        self.gl_argv = os.path.join(self.world, "gitleaks-argv.log")    # seventh amendment: one argument per line
        self.gl_envlog = os.path.join(self.world, "gitleaks-env.log")   # eighth amendment: NAME=value per line
        for log in (self.gl_log, self.gl_argv, self.gl_envlog):
            if os.path.exists(log):
                os.remove(log)
        text = "%s\n%s\n" % (GL_MARKER, output) if output else GL_MARKER + "\n"
        redirect = ">&2 " if stream == "stderr" else ""
        raw_line = "printf '%s' %s\n" % ("".join("\\%03o" % b for b in raw), redirect) if raw else ""
        # Eighth amendment: GIT_NO_REPLACE_OBJECTS by value, the scrubbed variables as "set" or "" (never a value).
        env_lines = ("{ printf '%s\\n' '--GLCALL--' \"$1\"; "
                     "printf 'GIT_NO_REPLACE_OBJECTS=%s\\n' \"${GIT_NO_REPLACE_OBJECTS-unset}\"; "
                     + "".join("printf '%s=%%s\\n' \"${%s+set}\"; " % (v, v) for v in SCRUBBED_GIT_VARS)
                     # Ninth amendment: the program path, the working folder, GITLEAKS_* names (never values).
                     + "printf 'ARG0=%s\\n' \"$0\"; printf 'CWD=%s\\n' \"$(pwd -P)\"; "
                     "printf 'GITLEAKS_NAMES=%s\\n' \"$(env | sed -n 's/^\\(GITLEAKS_[A-Za-z0-9_]*\\)=.*/\\1/p' "
                     "| tr '\\n' ' ')\"; "
                     + "} >> " + shlex.quote(self.gl_envlog) + "\n")
        write(os.path.join(folder, "gitleaks"),
              "#!/bin/sh\n"
              "{ printf '%%s ' \"$@\"; printf '| GLOBAL=%%s NOSYSTEM=%%s ATTRNOSYSTEM=%%s ATTRSOURCE=%%s "
              "CFGCOUNT=%%s CFGKEY0=%%s CFGVALUE0=%%s CFGKEY1=%%s CFGVALUE1=%%s CFGPARAMS=%%s\\n' "
              "\"${GIT_CONFIG_GLOBAL-unset}\" \"${GIT_CONFIG_NOSYSTEM-unset}\" \"${GIT_ATTR_NOSYSTEM-unset}\" "
              "\"${GIT_ATTR_SOURCE-unset}\" \"${GIT_CONFIG_COUNT-unset}\" \"${GIT_CONFIG_KEY_0-unset}\" "
              "\"${GIT_CONFIG_VALUE_0-unset}\" \"${GIT_CONFIG_KEY_1+set}\" \"${GIT_CONFIG_VALUE_1+set}\" "
              "\"${GIT_CONFIG_PARAMETERS+set}\"; } >> %s\n"
              "{ printf '%%s\\n' '--GLCALL--'; printf '%%s\\n' \"$@\"; } >> %s\n"
              "%s"
              "if [ \"$1\" = git ]; then\n%scat %s<<'GLEOF'\n%sGLEOF\nexit %d\nfi\nexit 0\n"
              % (shlex.quote(self.gl_log), shlex.quote(self.gl_argv), env_lines, raw_line, redirect, text, code),
              mode)
        return folder

    def gitleaks_env(self):
        """[(first argument, {variable: logged value})] of every fake gitleaks call (eighth amendment)."""
        if not os.path.exists(self.gl_envlog):
            return []
        calls = []
        with open(self.gl_envlog, encoding="utf-8") as f:
            for line in f.read().splitlines():
                if line == "--GLCALL--":
                    calls.append([None, {}])
                elif calls and calls[-1][0] is None:
                    calls[-1][0] = line
                elif calls:
                    k, _, v = line.partition("=")
                    calls[-1][1][k] = v
        return [(c[0], c[1]) for c in calls]

    def gitleaks_argv(self):
        """[[argument, ...]] of every fake gitleaks call, each argument exactly as passed."""
        if not os.path.exists(self.gl_argv):
            return []
        calls = []
        with open(self.gl_argv, encoding="utf-8") as f:
            for line in f.read().splitlines():
                if line == "--GLCALL--":
                    calls.append([])
                elif calls:
                    calls[-1].append(line)
        return calls

    def gitleaks_calls(self):
        """[(arguments, environment part)] of every fake gitleaks call."""
        if not os.path.exists(self.gl_log):
            return []
        with open(self.gl_log, encoding="utf-8") as f:
            return [tuple(part.strip() for part in l.split("|", 1)) for l in f.read().splitlines()]

    def git_only_path(self):
        """A PATH folder holding only the real git (so no gitleaks is found)."""
        folder = os.path.join(self.world, "bin-git-only")
        if not os.path.isdir(folder):
            os.makedirs(folder)
            os.symlink(self.real_git(), os.path.join(folder, "git"))
        return folder

    def history_scan(self, repo, *path, history=True, env_changes=None, timeout=TIMEOUT):
        args = [repo, "--config", self.config] + (["--history"] if history else [])
        env = self.env()
        env["PATH"] = os.pathsep.join(path)
        env.update(env_changes or {})
        try:
            r = subprocess.run([sys.executable, TOOL] + args, cwd=self.world, env=env, capture_output=True,
                               text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail("the scan did not finish within %d seconds (it hangs)" % timeout)
        self.assertNotIn(GL_MARKER, r.stdout + r.stderr, "the scan printed gitleaks output")
        self.assert_no_value(r.stdout + r.stderr, "the scan output")
        return r

    def assert_history_fails_closed(self, r, text, label):
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 2, "%s: %s" % (label, out))
        self.assertIn(text, out, label)
        self.assertNotIn("CLEAN", out, "%s: the scan says CLEAN" % label)
        self.assertNotRegex(out, r"PASS\s+gitleaks \(history", "%s: the history pass says PASS" % label)

    def test_ac44a_gitleaks_git_runs_without_personal_configuration(self):
        """gitleaks git runs with GIT_CONFIG_GLOBAL=/dev/null and GIT_CONFIG_NOSYSTEM=1; gitleaks dir is
        unchanged.

        Limit (best effort): the "scan's own environment is not changed" check reads only the environment
        the `gitleaks dir` call saw. That call runs before the history pass, so it cannot see a change the
        history pass makes to os.environ afterwards; it catches only a change made before or around the
        dir pass (for example a module-level os.environ edit)."""
        repo = self.history_repo("repo", 2)
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertRegex(out, r"PASS\s+gitleaks \(history, 2 commits\)")
        calls = self.gitleaks_calls()
        git_calls = [c for c in calls if c[0].split()[:1] == ["git"]]
        dir_calls = [c for c in calls if c[0].split()[:1] == ["dir"]]
        self.assertEqual(len(git_calls), 1, calls)
        args, envpart = git_calls[0]
        self.assertRegex(args, r"(^| )--exit-code[= ]1( |$)")
        self.assertRegex(args, r"(^| )--log-level[= ]info( |$)")
        self.assertIn("GLOBAL=/dev/null NOSYSTEM=1", envpart, "gitleaks git ran with the personal git configuration")
        # gitleaks dir is unchanged, and the scan's own environment is not changed (best effort: see the
        # docstring; the dir call runs before the history pass).
        self.assertEqual(len(dir_calls), 1, calls)
        self.assertEqual(dir_calls[0][0].split()[1:], [repo, "--no-banner", "--redact"])
        self.assertIn("GLOBAL=%s " % os.path.join(self.home, ".gitconfig"), dir_calls[0][1] + " ")

    def test_ac44b_scripted_gitleaks_results(self):
        repo = self.history_repo("repo", 2)
        fails_closed = (
            # Fifth amendment, round 2: a summary of 0 with a count of 2 is a count mismatch (replaces the
            # fourth amendment's "0 commits scanned" reason).
            ("0 commits scanned", "10:00AM INF 0 commits scanned.", 0, "commit count mismatch (0 of 2)"),
            ("no summary line", "10:00AM INF scan finished", 0, "no commit count"),
            ("an ERR line", "10:00AM ERR [git] fatal: not a git repository\n10:00AM INF 2 commits scanned.", 0,
             "error reported"),
            ("an FTL line", "10:00AM FTL fatal error\n10:00AM INF 2 commits scanned.", 0, "error reported"),
            ("exit 126", "10:00AM INF 2 commits scanned.", 126, "exit 126"),
        )
        for label, output, code, text in fails_closed:
            with self.subTest(label):
                fake = self.fake_gitleaks(output, code)
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                self.assert_history_fails_closed(r, text, label)
                self.assertIn("gitleaks history scan failed", r.stdout + r.stderr, label)
        with self.subTest("exit 1: a finding"):
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.\n10:00AM WRN leaks found: 1", 1)
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 1, out)
            self.assertRegex(out, r"FAIL\s+gitleaks \(history\)")
            self.assertNotIn("CLEAN", out)
        with self.subTest("the summary line on stdout"):
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.", 0, stream="stdout")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(r.stdout + r.stderr, r"PASS\s+gitleaks \(history, 2 commits\)")

    def test_ac44c_commits_cannot_be_counted(self):
        repo = self.history_repo("repo", 2)
        fake_gl = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        fake_git = self.fake_git('for a in "$@"; do [ "$a" = rev-list ] && exit 128; done\nexec %s "$@"\n'
                                 % shlex.quote(self.real_git()))
        r = self.history_scan(repo, fake_git, fake_gl, os.environ.get("PATH", ""))
        self.assert_history_fails_closed(r, "cannot count the commits", "git rev-list exits 128")

    def test_ac44d_a_repository_with_no_commits_passes(self):
        repo = self.history_repo("empty", 0)
        fake = self.fake_gitleaks("10:00AM INF 0 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertRegex(out, r"PASS\s+gitleaks \(history, 0 commits\)")

    def test_ac44e_without_history_no_gitleaks_git_call(self):
        repo = self.history_repo("repo", 2)
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""), history=False)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([c for c in self.gitleaks_calls() if c[0].split()[:1] == ["git"]], [])

    def test_ac44f_history_without_a_usable_gitleaks_exits_2(self):
        repo = self.history_repo("repo", 2)
        with self.subTest("no gitleaks on PATH"):
            r = self.history_scan(repo, self.git_only_path())
            self.assert_history_fails_closed(r, "gitleaks not installed", "no gitleaks")
            self.assertIn("gitleaks history scan did not run", r.stdout + r.stderr)
            self.assertFalse([l for l in (r.stdout + r.stderr).splitlines() if "SKIP" in l and "history" in l])
        with self.subTest("a gitleaks that cannot be executed (mode 0644)"):
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.", mode=0o644)
            r = self.history_scan(repo, fake, self.git_only_path())
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 2, out)
            self.assertTrue("gitleaks not installed" in out or "gitleaks did not start" in out, out)
            self.assertNotIn("CLEAN", out)
            self.assertNotRegex(out, r"PASS\s+gitleaks \(history")

    def test_ac44g_history_needs_a_real_git_folder(self):
        for kind in ("gitfile", "symlink"):
            with self.subTest(kind):
                repo = self.history_repo("repo-" + kind, 2)
                away = os.path.join(self.world, "away-%s.git" % kind)
                os.rename(os.path.join(repo, ".git"), away)
                if kind == "gitfile":
                    write(os.path.join(repo, ".git"), "gitdir: %s\n" % away)
                else:
                    os.symlink(away, os.path.join(repo, ".git"))
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                self.assert_history_fails_closed(r, ".git is not a folder", kind)

    def test_ac44h_without_history_a_missing_gitleaks_is_a_skip(self):
        repo = self.history_repo("repo", 2)
        r = self.history_scan(repo, self.git_only_path(), history=False)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("SKIP", out)
        self.assertIn("CLEAN", out)

    # 44 (fifth amendment, M-1 and L3): --no-color, colour codes, count equality, shallow ----------
    def git_calls_args(self):
        return [c[0] for c in self.gitleaks_calls() if c[0].split()[:1] == ["git"]]

    def test_ac44i_gitleaks_git_gets_no_color(self):
        repo = self.history_repo("repo", 2)
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        calls = self.git_calls_args()
        self.assertEqual(len(calls), 1, self.gitleaks_calls())
        self.assertRegex(calls[0], r"(^| )--no-color( |$)", "gitleaks git ran without --no-color")

    def test_ac44j_coloured_output_is_parsed(self):
        """Output scripted as gitleaks 8.30.1 prints it through a pipe, with the ANSI escape bytes."""
        repo = self.history_repo("repo", 2)
        summary = "10:00AM \x1b[32mINF\x1b[0m \x1b[1m2 commits scanned.\x1b[0m"
        for stream in ("stderr", "stdout"):
            with self.subTest("a coloured summary on " + stream):
                fake = self.fake_gitleaks(summary, 0, stream=stream)
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 0, out)
                self.assertRegex(out, r"PASS\s+gitleaks \(history, 2 commits\)")
        with self.subTest("a coloured ERR line with the coloured summary"):
            fake = self.fake_gitleaks("10:00AM \x1b[31mERR\x1b[0m [git] fatal: not a git repository\n" + summary, 0)
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_history_fails_closed(r, "error reported", "a coloured ERR line")
            self.assertIn("gitleaks history scan failed", r.stdout + r.stderr)
        with self.subTest("a coloured FTL line with the coloured summary"):
            fake = self.fake_gitleaks("10:00AM \x1b[1;31mFTL\x1b[0m fatal error\n" + summary, 0)
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_history_fails_closed(r, "error reported", "a coloured FTL line")

    def test_ac44k_commit_count_must_equal_the_scan_count(self):
        repo = self.history_repo("repo", 2)
        cases = (
            ("3 of 2, plain", "10:00AM INF 3 commits scanned.", "commit count mismatch (3 of 2)"),
            ("3 of 2, coloured", "10:00AM \x1b[32mINF\x1b[0m \x1b[1m3 commits scanned.\x1b[0m",
             "commit count mismatch (3 of 2)"),
            ("0 of 2, plain", "10:00AM INF 0 commits scanned.", "commit count mismatch (0 of 2)"),
            ("0 of 2, coloured", "10:00AM \x1b[32mINF\x1b[0m \x1b[1m0 commits scanned.\x1b[0m",
             "commit count mismatch (0 of 2)"),
        )
        for label, output, text in cases:
            with self.subTest(label):
                fake = self.fake_gitleaks(output, 0)
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                self.assert_history_fails_closed(r, text, label)
                self.assertIn("gitleaks history scan failed: " + text, r.stdout + r.stderr, label)
        empty = self.history_repo("empty", 0)
        for label, output in (("1 of 0, plain", "10:00AM INF 1 commit scanned."),
                              ("1 of 0, coloured", "10:00AM \x1b[32mINF\x1b[0m \x1b[1m1 commit scanned.\x1b[0m")):
            with self.subTest(label):
                fake = self.fake_gitleaks(output, 0)
                r = self.history_scan(empty, fake, os.environ.get("PATH", ""))
                self.assert_history_fails_closed(r, "commit count mismatch (1 of 0)", label)
        with self.subTest("0 of 0, coloured, passes"):
            fake = self.fake_gitleaks("10:00AM \x1b[32mINF\x1b[0m \x1b[1m0 commits scanned.\x1b[0m", 0)
            r = self.history_scan(empty, fake, os.environ.get("PATH", ""))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(r.stdout + r.stderr, r"PASS\s+gitleaks \(history, 0 commits\)")
        with self.subTest("0 of 0 with no summary line passes"):
            fake = self.fake_gitleaks("10:00AM INF scan finished", 0)
            r = self.history_scan(empty, fake, os.environ.get("PATH", ""))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(r.stdout + r.stderr, r"PASS\s+gitleaks \(history, 0 commits\)")

    def test_ac44l_a_shallow_repository_fails_closed_without_gitleaks(self):
        repo = self.history_repo("repo", 2)
        env = self.env()
        env["GIT_CONFIG_GLOBAL"] = "/dev/null"
        head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], env=env, check=True, capture_output=True,
                              text=True, timeout=TIMEOUT).stdout.strip()
        write(os.path.join(repo, ".git", "shallow"), head + "\n")
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        self.assert_history_fails_closed(r, "gitleaks history scan failed: shallow repository", "a shallow repository")
        self.assertEqual(self.git_calls_args(), [], "gitleaks git was started on a shallow repository")

    # 44 (sixth amendment): gitleaks output that is not valid UTF-8 --------------------------------
    def test_ac44m_gitleaks_output_that_is_not_utf8_exits_2(self):
        repo = self.history_repo("repo", 2)
        for stream in ("stderr", "stdout"):
            with self.subTest("invalid UTF-8 on " + stream):
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.", 0, stream=stream, raw=b"\xff\xfe")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                out = r.stdout + r.stderr
                self.assert_history_fails_closed(r, "gitleaks history scan failed: gitleaks output unreadable",
                                                 stream)
                self.assertNotIn("Traceback", out, "%s: a traceback" % stream)
                self.assertEqual(len(self.git_calls_args()), 1, self.gitleaks_calls())

    # 49 (sixth amendment): attributes files fail closed before gitleaks starts --------------------
    def fixture_git(self, repo, *args):
        env = self.env()
        env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "Starlight Test Agent",
                    "GIT_AUTHOR_EMAIL": "0+starlight-test-agent@users.noreply.github.com",
                    "GIT_COMMITTER_NAME": "Starlight Test Agent",
                    "GIT_COMMITTER_EMAIL": "0+starlight-test-agent@users.noreply.github.com",
                    "GIT_CEILING_DIRECTORIES": self.world})
        subprocess.run(["git", "-C", repo, "-c", "commit.gpgsign=false"] + list(args), env=env, check=True,
                       capture_output=True, timeout=TIMEOUT)

    def commit_change(self, repo, message, add=(), remove=()):
        """One fixture commit that adds `add` (repo-relative paths, harmless content) and removes `remove`."""
        for rel in add:
            self.plant(os.path.join(repo, rel))
            self.fixture_git(repo, "add", "--", rel)
        for rel in remove:
            self.fixture_git(repo, "rm", "-q", "--", rel)
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", message)

    def attributes_lines(self, r):
        """Every output line that mentions an attributes file (hit lines and the closing line)."""
        return [l.strip() for l in (r.stdout + r.stderr).splitlines() if "attributes file" in l]

    def assert_attributes_refused(self, r, expected, label):
        """Spec 0.18 section 7, criterion 49: exit 2, never PASS or CLEAN; the hit lines exactly `expected`, in
        that order, each alone on its line with nothing after it; then the closing line; no `gitleaks git` call;
        no attributes file content in the output."""
        out = r.stdout + r.stderr
        self.assert_history_fails_closed(r, ATTR_CLOSING, label)
        got = self.attributes_lines(r)
        self.assertEqual(got, list(expected) + [ATTR_CLOSING], "%s: the attributes lines" % label)
        self.assertEqual(self.git_calls_args(), [], "%s: gitleaks git was started" % label)
        self.assertNotIn(ATTR_MARKER, out, "%s: the attributes file content was printed" % label)

    def plant(self, path):
        """An attributes file that would hide secret.txt from the diff, with the content marker."""
        write(path, ATTR_TEXT)

    def test_ac49a_info_attributes_of_any_type_is_refused(self):
        def regular(p):
            self.plant(p)

        def empty(p):
            write(p, "")

        def dangling_symlink(p):
            os.symlink(os.path.join(self.world, "no-such-attributes"), p)

        def folder(p):
            os.makedirs(p)

        for label, make in (("a file holding secret.txt -diff", regular), ("an empty file", empty),
                            ("a dangling symlink", dangling_symlink), ("a folder", folder)):
            with self.subTest(label):
                repo = self.history_repo("info-%d" % len(os.listdir(self.world)), 2)
                info = os.path.join(repo, ".git", "info")
                os.makedirs(info, exist_ok=True)
                make(os.path.join(info, "attributes"))
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                self.assert_attributes_refused(r, ["attributes file present: .git/info/attributes"], label)

    def test_ac49b_gitattributes_in_the_work_tree_is_refused(self):
        def untracked(repo):
            self.plant(os.path.join(repo, ".gitattributes"))
            return ".gitattributes"

        def untracked_mixed_case_nested(repo):
            self.plant(os.path.join(repo, "sub", ".GitAttributes"))
            return "sub/.GitAttributes"

        def ignored(repo):
            write(os.path.join(repo, ".gitignore"), ".gitattributes\n")
            self.plant(os.path.join(repo, ".gitattributes"))
            return ".gitattributes"

        def staged_nested(repo):
            self.plant(os.path.join(repo, "sub", ".gitattributes"))
            self.fixture_git(repo, "add", "--", "sub/.gitattributes")      # in the index, in no commit
            return "sub/.gitattributes"

        def upper_case_deep(repo):
            self.plant(os.path.join(repo, "a", "b", ".GITATTRIBUTES"))
            return "a/b/.GITATTRIBUTES"

        def a_folder(repo):
            os.makedirs(os.path.join(repo, "dir", ".gitattributes"))   # any type matches
            return "dir/.gitattributes"

        for label, make in (("untracked at the top", untracked),
                            ("untracked sub/.GitAttributes", untracked_mixed_case_nested),
                            ("listed in .gitignore", ignored), ("staged and nested", staged_nested),
                            ("upper case, two folders down", upper_case_deep), ("a folder", a_folder)):
            with self.subTest(label):
                repo = self.history_repo("tree-%d" % len(os.listdir(self.world)), 2)
                rel = make(repo)
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                self.assert_attributes_refused(r, ["attributes file present: " + rel], label)

    def test_ac49c_gitattributes_in_any_commit_is_refused(self):
        with self.subTest("added, then deleted, at the top"):
            repo = self.history_repo("hist-deleted", 1)
            self.commit_change(repo, "add attributes", add=[".gitattributes"])
            self.commit_change(repo, "drop attributes", remove=[".gitattributes"])
            fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_attributes_refused(r, ["attributes file in history: .gitattributes"], "added then deleted")
        with self.subTest("nested, on another branch only"):
            repo = self.history_repo("hist-branch", 1)
            self.fixture_git(repo, "checkout", "-q", "-b", "side")
            self.commit_change(repo, "side attributes", add=["docs/.gitattributes"])
            self.fixture_git(repo, "checkout", "-q", "-")
            self.assertFalse(os.path.lexists(os.path.join(repo, "docs", ".gitattributes")), "fixture: still in tree")
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_attributes_refused(r, ["attributes file in history: docs/.gitattributes"], "another branch")
        with self.subTest("mixed case, added then deleted"):
            repo = self.history_repo("hist-case", 1)
            self.commit_change(repo, "add attributes", add=[".GitAttributes"])
            self.commit_change(repo, "drop attributes", remove=[".GitAttributes"])
            fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_attributes_refused(r, ["attributes file in history: .GitAttributes"], "mixed case")

    def test_ac49d_staged_then_deleted_is_caught_through_the_index(self):
        repo = self.history_repo("staged-deleted", 2)
        self.plant(os.path.join(repo, ".gitattributes"))
        self.fixture_git(repo, "add", "--", ".gitattributes")
        os.remove(os.path.join(repo, ".gitattributes"))
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        self.assert_attributes_refused(r, ["attributes file present: .gitattributes"], "staged, then deleted")

    def test_ac49e_combined_hits_in_the_section_7_order(self):
        repo = self.history_repo("combined", 1)
        self.commit_change(repo, "add attributes", add=[".gitattributes"])
        self.commit_change(repo, "drop attributes", remove=[".gitattributes"])
        self.plant(os.path.join(repo, ".git", "info", "attributes"))
        self.plant(os.path.join(repo, "sub", ".gitattributes"))
        self.plant(os.path.join(repo, ".gitattributes"))
        fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        self.assert_attributes_refused(r, ["attributes file present: .git/info/attributes",
                                           "attributes file present: .gitattributes",
                                           "attributes file present: sub/.gitattributes",
                                           "attributes file in history: .gitattributes"], "combined")

    def test_ac49f_history_that_cannot_be_listed_exits_2(self):
        repo = self.history_repo("repo", 2)
        fake_gl = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        fake_git = self.fake_git('for a in "$@"; do [ "$a" = log ] && exit 128; done\nexec %s "$@"\n'
                                 % shlex.quote(self.real_git()))
        r = self.history_scan(repo, fake_git, fake_gl, os.environ.get("PATH", ""))
        self.assert_history_fails_closed(r, "gitleaks history scan did not run: cannot list the history of repo",
                                         "git log exits 128")
        self.assertEqual(self.git_calls_args(), [], "gitleaks git was started without the history listing")

    def test_ac49g_the_attributes_check_runs_after_the_count_and_the_shallow_check(self):
        with self.subTest("rev-list fails: cannot count the commits, no attributes line"):
            repo = self.history_repo("count", 2)
            self.plant(os.path.join(repo, ".gitattributes"))
            fake_gl = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            fake_git = self.fake_git('for a in "$@"; do [ "$a" = rev-list ] && exit 128; done\nexec %s "$@"\n'
                                     % shlex.quote(self.real_git()))
            r = self.history_scan(repo, fake_git, fake_gl, os.environ.get("PATH", ""))
            self.assert_history_fails_closed(r, "cannot count the commits", "rev-list fails")
            self.assertEqual(self.attributes_lines(r), [], "the attributes check ran before the count")
        with self.subTest("shallow: shallow repository, no attributes line"):
            repo = self.history_repo("shallow", 2)
            self.plant(os.path.join(repo, ".gitattributes"))
            write(os.path.join(repo, ".git", "shallow"), "0" * 40 + "\n")
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_history_fails_closed(r, "shallow repository", "shallow")
            self.assertEqual(self.attributes_lines(r), [], "the attributes check ran before the shallow check")

    def test_ac49h_a_clean_repository_passes_and_gitleaks_ignores_other_attributes(self):
        repo = self.history_repo("repo", 1)
        write(os.path.join(repo, "gitattributes"), "*.txt text\n")             # near names never match
        write(os.path.join(repo, ".gitattributes.txt"), "*.txt text\n")
        self.fixture_git(repo, "add", "--", "gitattributes", ".gitattributes.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "near names")
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""), env_changes={"GIT_ATTR_SOURCE": "HEAD"})
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertRegex(out, r"PASS\s+gitleaks \(history, 2 commits\)")
        self.assertEqual(self.attributes_lines(r), [])
        calls = self.gitleaks_calls()
        git_calls = [c for c in calls if c[0].split()[:1] == ["git"]]
        dir_calls = [c for c in calls if c[0].split()[:1] == ["dir"]]
        self.assertEqual(len(git_calls), 1, calls)
        envpart = git_calls[0][1] + " "
        self.assertIn("GLOBAL=/dev/null NOSYSTEM=1 ", envpart)
        self.assertIn("ATTRNOSYSTEM=1 ", envpart, "gitleaks git ran without GIT_ATTR_NOSYSTEM=1")
        self.assertIn("ATTRSOURCE=unset ", envpart, "gitleaks git ran with GIT_ATTR_SOURCE")
        # the scan's own environment is unchanged (best effort, as in test_ac44a: the dir call runs first)
        self.assertEqual(len(dir_calls), 1, calls)
        self.assertIn("ATTRSOURCE=HEAD ", dir_calls[0][1] + " ")

    # 49 (seventh amendment): symlinked folders, merge commits, the gitleaks git call --------------
    def refused_lines(self, r):
        """Every output line about a symlinked folder or an attributes file (hit lines and the closing line)."""
        return [l.strip() for l in (r.stdout + r.stderr).splitlines()
                if "attributes file" in l or "symlinked folder" in l]

    def assert_symlink_refused(self, r, expected, label):
        out = r.stdout + r.stderr
        self.assert_history_fails_closed(r, ATTR_CLOSING, label)
        self.assertEqual(self.refused_lines(r), list(expected) + [ATTR_CLOSING], "%s: the refusal lines" % label)
        self.assertEqual(self.git_calls_args(), [], "%s: gitleaks git was started" % label)
        self.assertNotIn(ATTR_MARKER, out, "%s: the attributes file content was printed" % label)

    def test_ac49i_symlinked_folder_in_the_work_tree_is_refused(self):
        def outside(repo, n):
            target = os.path.join(self.world, "outside-%d" % n)       # outside the repo, inside the test world
            self.plant(os.path.join(target, ".gitattributes"))
            try:
                os.mkfifo(os.path.join(target, "pipe"))               # a walk that follows the link must not hang
            except (AttributeError, OSError):
                pass
            os.symlink(os.path.join("..", "outside-%d" % n), os.path.join(repo, "sub"))
            return "sub"

        def into_git(repo, n):
            target = os.path.join(repo, ".git", "y")
            self.plant(os.path.join(target, ".gitattributes"))
            os.symlink(os.path.join(".git", "y"), os.path.join(repo, "sub"))
            return "sub"

        def nested(repo, n):
            write(os.path.join(repo, "c", "plain.txt"), "nothing private here\n")
            os.makedirs(os.path.join(repo, "a", "b"))
            os.symlink(os.path.join("..", "..", "c"), os.path.join(repo, "a", "b", "s"))
            return "a/b/s"

        def loop(repo, n):
            os.symlink("l", os.path.join(repo, "l"))       # stat raises ELOOP: fail closed, a hit
            return "l"

        for label, make in (("sub -> ../x outside the repo", outside), ("sub -> .git/y", into_git),
                            ("a/b/s -> a folder in the work tree", nested), ("l -> l, a loop", loop)):
            with self.subTest(label):
                n = len(os.listdir(self.world))
                repo = self.history_repo("link-%d" % n, 2)
                rel = make(repo, n)
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""), timeout=60)
                self.assert_symlink_refused(r, ["symlinked folder in work tree: " + rel], label)

    def load_scan(self):
        """privacy_scan imported from the tool's file, for the in-process cases."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("privacy_scan", TOOL)
        scan = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scan)
        return scan

    def test_ac49i_the_walk_never_lists_through_a_link(self):
        import contextlib
        import io
        from unittest import mock
        scan = self.load_scan()
        repo = self.history_repo("walk", 2)
        outside = os.path.join(self.world, "x")
        self.plant(os.path.join(outside, ".gitattributes"))
        os.symlink(os.path.join("..", "x"), os.path.join(repo, "sub"))
        self.plant(os.path.join(repo, ".git", "y", ".gitattributes"))
        os.symlink(os.path.join(".git", "y"), os.path.join(repo, "suby"))
        listed, real_scandir = [], os.scandir

        def recording_scandir(path="."):
            listed.append(os.fsdecode(path) if not isinstance(path, int) else path)
            return real_scandir(path)

        env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
        out = io.StringIO()
        with mock.patch("os.scandir", recording_scandir), contextlib.redirect_stdout(out):
            with self.assertRaises(scan.ScanError):
                scan.attributes_check(repo, [], env)
        for p in listed:
            self.assertIsInstance(p, str, "os.scandir was called with a file descriptor: %r" % (listed,))
            norm = os.path.normpath(p)
            for through in (os.path.join(repo, "sub"), os.path.join(repo, "suby"), outside,
                            os.path.join(repo, ".git", "y")):
                self.assertFalse(norm == through or norm.startswith(through + os.sep),
                                 "the walk listed %s through a link" % os.path.relpath(norm, self.world))
        lines = [l.strip() for l in out.getvalue().splitlines() if l.strip()]
        self.assertIn("symlinked folder in work tree: sub", lines)
        self.assertIn("symlinked folder in work tree: suby", lines)
        self.assertNotIn("attributes file present: sub/.gitattributes", lines)

    def test_ac49i_combined_order(self):
        repo = self.history_repo("combined-link", 1)
        self.commit_change(repo, "add attributes", add=[".gitattributes"])
        self.commit_change(repo, "drop attributes", remove=[".gitattributes"])
        self.plant(os.path.join(repo, ".git", "info", "attributes"))
        self.plant(os.path.join(self.world, "x", ".gitattributes"))
        os.symlink(os.path.join("..", "x"), os.path.join(repo, "sub"))
        fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""), timeout=60)
        self.assert_symlink_refused(r, ["attributes file present: .git/info/attributes",
                                        "symlinked folder in work tree: sub",
                                        "attributes file in history: .gitattributes"], "combined with a link")

    def test_ac49i_dangling_and_file_symlinks_still_pass(self):
        repo = self.history_repo("links-ok", 2)
        os.symlink("missing", os.path.join(repo, "d"))
        os.symlink("notes.txt", os.path.join(repo, "f"))
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""), timeout=60)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertRegex(out, r"PASS\s+gitleaks \(history, 2 commits\)")
        self.assertEqual(self.refused_lines(r), [])

    def test_ac49j_gitattributes_added_only_by_a_merge_commit_is_refused(self):
        repo = self.history_repo("merge", 1)
        self.fixture_git(repo, "checkout", "-q", "-b", "side")
        write(os.path.join(repo, "side.txt"), "side branch\n")
        self.fixture_git(repo, "add", "--", "side.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "side change")
        self.fixture_git(repo, "checkout", "-q", "-")
        # The .gitattributes appears only in the merge commit: no parent of it holds the file.
        self.fixture_git(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
        self.plant(os.path.join(repo, ".gitattributes"))
        self.fixture_git(repo, "add", "--", ".gitattributes")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "merge side")
        # Not a later removing commit (spec 49j): `log --name-only` lists a deletion, so the case would no
        # longer depend on -m. Switching to `side` takes the file out of the work tree and the index instead.
        self.fixture_git(repo, "checkout", "-q", "side")
        self.assertFalse(os.path.lexists(os.path.join(repo, ".gitattributes")), "fixture: still in the work tree")
        env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
        listing = subprocess.run(["git", "-C", repo, "log", "--all", "--format=", "--name-only"], env=env,
                                 check=True, capture_output=True, text=True, timeout=TIMEOUT).stdout
        self.assertNotIn(".gitattributes", listing.splitlines(), "fixture: listed without -m, so not merge-only")
        fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        self.assert_attributes_refused(r, ["attributes file in history: .gitattributes"], "added by a merge commit")

    def test_ac49k_gitleaks_git_gets_text_log_opts_and_no_attributes_file(self):
        repo = self.history_repo("repo", 2)
        elsewhere = os.path.join(self.world, "no-such-attributes-file")
        overrides = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.pager", "GIT_CONFIG_VALUE_0": "x",
                     "GIT_CONFIG_KEY_1": "core.attributesFile", "GIT_CONFIG_VALUE_1": elsewhere,
                     "GIT_CONFIG_PARAMETERS": "'core.attributesFile'='%s'" % elsewhere}
        for label, changes in (("the clean pass", {}), ("with GIT_CONFIG_* and GIT_CONFIG_PARAMETERS set", overrides)):
            with self.subTest(label):
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""),
                                      env_changes=dict(changes, GIT_ATTR_SOURCE="HEAD"))
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 0, "%s: %s" % (label, out))
                self.assertRegex(out, r"PASS\s+gitleaks \(history, 2 commits\)")
                argv = self.gitleaks_argv()
                git_argv = [a for a in argv if a[:1] == ["git"]]
                dir_argv = [a for a in argv if a[:1] == ["dir"]]
                self.assertEqual(len(git_argv), 1, argv)
                args = git_argv[0]
                self.assertEqual(args.count("--log-opts"), 1, "%s: gitleaks git --log-opts: %r" % (label, args))
                i = args.index("--log-opts")
                self.assertLess(i + 1, len(args), "%s: --log-opts has no value" % label)
                self.assertEqual(args[i + 1], GL_LOG_OPTS, "%s: the --log-opts value" % label)
                self.assertEqual(args, gl_git_args(repo), "%s: the gitleaks git argument list" % label)
                self.assertEqual(len(dir_argv), 1, argv)
                self.assertFalse([a for a in dir_argv[0] if a.startswith("--log-opts")],
                                 "%s: gitleaks dir got --log-opts" % label)
                calls = self.gitleaks_calls()
                envpart = [c[1] for c in calls if c[0].split()[:1] == ["git"]][0] + " "
                for want in ("CFGCOUNT=1 ", "CFGKEY0=core.attributesFile ", "CFGVALUE0=/dev/null ",
                             "GLOBAL=/dev/null NOSYSTEM=1 ", "ATTRNOSYSTEM=1 ", "ATTRSOURCE=unset ",
                             "CFGKEY1= ", "CFGVALUE1= ", "CFGPARAMS= "):
                    self.assertIn(want, envpart, "%s: gitleaks git environment" % label)
                if changes:
                    # the scan's own environment is unchanged (best effort, as in test_ac44a: dir runs first)
                    direnv = [c[1] for c in calls if c[0].split()[:1] == ["dir"]][0] + " "
                    for want in ("CFGCOUNT=2 ", "CFGKEY0=core.pager ", "CFGVALUE0=x ", "CFGKEY1=set ",
                                 "CFGVALUE1=set ", "CFGPARAMS=set "):
                        self.assertIn(want, direnv, "%s: the scan's own environment changed" % label)

    @unittest.skipUnless(shutil.which("gitleaks"), "the real gitleaks is not installed")
    def test_ac49l_real_gitleaks_sees_a_leak_behind_info_attributes(self):
        """The gitleaks call itself (history_pass with the attributes pre-check bypassed) must report a token
        hidden from the diff by .git/info/attributes. The token is made up, built at run time, never printed."""
        import contextlib
        import io
        import secrets
        from unittest import mock
        scan = self.load_scan()
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        token = "gh" + "p_" + "".join(secrets.choice(alphabet) for _ in range(36))
        gitleaks = shutil.which("gitleaks")

        def fixture(name):
            repo = self.history_repo(name, 0)
            write(os.path.join(repo, "secret.txt"), "token = %s\n" % token)
            self.fixture_git(repo, "add", "--", "secret.txt", "notes.txt")
            self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture secret")
            with open(os.path.join(repo, "notes.txt"), "a", encoding="utf-8") as f:
                f.write("changed\n")
            self.fixture_git(repo, "add", "--", "notes.txt")
            self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture change")
            files = subprocess.run(["git", "-C", repo, "ls-files", "-c", "-o", "--exclude-standard", "-z"],
                                   env=dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null"), check=True,
                                   capture_output=True, timeout=TIMEOUT).stdout.decode("utf-8").split("\0")
            return repo, [f for f in files if f]

        def history_pass(repo, files):
            out = io.StringIO()
            # Tenth amendment: history_patterns returns 0, so the case still tests gitleaks alone (no create).
            with mock.patch.dict(os.environ, self.env(), clear=True), \
                    mock.patch.object(scan, "attributes_check", lambda *a, **k: None), \
                    mock.patch.object(scan, "history_patterns", lambda *a, **k: 0), \
                    contextlib.redirect_stdout(out):
                try:
                    code = scan.history_pass(repo, gitleaks, files)
                except scan.ScanError as e:
                    code = "ScanError: %s" % e
            self.assertFalse(token in out.getvalue(), "the token was printed")    # assertNotIn would show it
            return code, out.getvalue().replace(token, "<token>")

        def assert_reported(code, out, label):
            self.assertEqual(code, 1, "%s: the leak was not reported: %s" % (label, out))
            self.assertIn("FAIL  gitleaks (history)", out.splitlines(), label)
            self.assertNotRegex(out, r"PASS\s+gitleaks \(history", label)

        repo, files = fixture("real-leak")
        with self.subTest("control: without an attributes file the leak is found"):
            code, out = history_pass(repo, files)
            self.assertEqual(code, 1, "fixture: gitleaks did not find the planted token: " + out)
        write(os.path.join(repo, ".git", "info", "attributes"), "secret.txt -diff\n")
        with self.subTest(".git/info/attributes marks secret.txt -diff"):
            assert_reported(*history_pass(repo, files), "secret.txt -diff")

        repo2, files2 = fixture("real-leak-textconv")
        marker = os.path.join(self.world, "textconv-ran")
        write(os.path.join(repo2, ".git", "info", "attributes"), "* -diff\nsecret.txt diff=x\n")
        self.fixture_git(repo2, "config", "diff.x.textconv", "touch %s && cat" % shlex.quote(marker))
        with self.subTest("* -diff with a textconv driver for secret.txt"):
            assert_reported(*history_pass(repo2, files2), "textconv")
            self.assertFalse(os.path.exists(marker), "the textconv driver ran")

        with self.subTest("without the bypass, the full scan still refuses the attributes file"):
            env = self.env()
            env["PATH"] = os.environ.get("PATH", "")
            r = subprocess.run([sys.executable, TOOL, repo, "--config", self.config, "--history"], cwd=self.world,
                               env=env, capture_output=True, text=True, timeout=TIMEOUT)
            out = (r.stdout + r.stderr).replace(token, "<token>")      # the file scan names the token; never shown
            self.assertEqual(r.returncode, 2, out)
            self.assertIn("attributes file present: .git/info/attributes", out.splitlines())
            self.assertNotIn("CLEAN", out)

    # 50 (eighth amendment): history rewrites fail closed, and the caller's git environment is dropped ------
    def rev(self, repo, spec):
        env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
        return subprocess.run(["git", "-C", repo, "rev-parse", "--verify", spec + "^{commit}"], env=env, check=True,
                              capture_output=True, text=True, timeout=TIMEOUT).stdout.strip()

    def rewrite_lines(self, r):
        """Every output line about a history rewrite (hit lines and the closing line)."""
        return [l.strip() for l in (r.stdout + r.stderr).splitlines() if "history rewrite" in l]

    def assert_rewrite_refused(self, r, expected, label):
        self.assert_history_fails_closed(r, REWRITE_CLOSING, label)
        self.assertEqual(self.rewrite_lines(r), list(expected) + [REWRITE_CLOSING], "%s: the rewrite lines" % label)
        self.assertEqual(self.git_calls_args(), [], "%s: gitleaks git was started" % label)

    def replaced_repo(self, name):
        """Three commits; the middle one replaced by the root (no cycle). Returns (repo, replaced sha)."""
        repo = self.history_repo(name, 3)
        old, new = self.rev(repo, "HEAD~1"), self.rev(repo, "HEAD~2")
        self.fixture_git(repo, "replace", old, new)
        return repo, old

    def test_ac50a_a_replace_ref_is_refused(self):
        for label, packed in (("a loose replace ref", False), ("a packed replace ref", True)):
            with self.subTest(label):
                repo, old = self.replaced_repo("replace-%d" % len(os.listdir(self.world)))
                if packed:
                    self.fixture_git(repo, "pack-refs", "--all")
                    self.assertFalse(os.path.lexists(os.path.join(repo, ".git", "refs", "replace", old)),
                                     "fixture: the replace ref is still loose")
                fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                self.assert_rewrite_refused(r, ["history rewrite present: refs/replace/" + old], label)

    def test_ac50b_grafts_of_any_type_is_refused(self):
        for label, make in (("a file", lambda p, sha: write(p, sha + "\n")), ("an empty file", lambda p, sha: write(p, "")),
                            ("a folder", lambda p, sha: os.makedirs(p))):
            with self.subTest(label):
                repo = self.history_repo("grafts-%d" % len(os.listdir(self.world)), 2)
                os.makedirs(os.path.join(repo, ".git", "info"), exist_ok=True)
                make(os.path.join(repo, ".git", "info", "grafts"), self.rev(repo, "HEAD"))
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                self.assert_rewrite_refused(r, ["history rewrite present: .git/info/grafts"], label)
        with self.subTest("a replace ref and grafts: the replace lines first"):
            repo, old = self.replaced_repo("replace-and-grafts")
            write(os.path.join(repo, ".git", "info", "grafts"), "")
            fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_rewrite_refused(r, ["history rewrite present: refs/replace/" + old,
                                            "history rewrite present: .git/info/grafts"], "both")

    @unittest.skipIf(ROOT, "mode 000 does not stop root")
    def test_ac50b_grafts_that_cannot_be_checked_exits_2(self):
        repo = self.history_repo("grafts-locked", 2)
        info = os.path.join(repo, ".git", "info")
        os.makedirs(info, exist_ok=True)
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        os.chmod(info, 0o600)          # listable, not searchable: lstat of info/grafts raises EACCES
        try:
            self.assertRaises(PermissionError, os.lstat, os.path.join(info, "grafts"))
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        finally:
            os.chmod(info, 0o755)
        self.assert_history_fails_closed(r, "gitleaks history scan did not run: cannot check .git/info/grafts",
                                         "lstat of .git/info/grafts raises EACCES")
        self.assertNotIn("Traceback", r.stdout + r.stderr)
        self.assertEqual(self.git_calls_args(), [], "gitleaks git was started")

    def test_ac50_refs_that_cannot_be_listed_exit_2(self):
        repo = self.history_repo("repo", 2)
        for label, body in (
                ("for-each-ref exits 128", 'for a in "$@"; do [ "$a" = for-each-ref ] && exit 128; done\n'),
                ("for-each-ref prints invalid UTF-8",
                 'for a in "$@"; do [ "$a" = for-each-ref ] && { printf \'\\377\\376 refs/replace/x\\n\'; exit 0; }; done\n')):
            with self.subTest(label):
                fake_gl = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                fake_git = self.fake_git(body + 'exec %s "$@"\n' % shlex.quote(self.real_git()))
                r = self.history_scan(repo, fake_git, fake_gl, os.environ.get("PATH", ""))
                self.assert_history_fails_closed(r, "cannot list the refs of repo", label)
                self.assertNotIn("Traceback", r.stdout + r.stderr, label)
                self.assertEqual(self.git_calls_args(), [], "%s: gitleaks git was started" % label)

    def test_ac50_the_rewrite_check_runs_after_shallow_and_before_the_count_and_attributes(self):
        with self.subTest("shallow wins: no rewrite line"):
            repo, _ = self.replaced_repo("order-shallow")
            write(os.path.join(repo, ".git", "shallow"), self.rev(repo, "HEAD") + "\n")
            fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_history_fails_closed(r, "shallow repository", "shallow")
            self.assertEqual(self.rewrite_lines(r), [], "the rewrite check ran before the shallow check")
        with self.subTest("rev-list fails: the rewrite refusal comes first"):
            repo, old = self.replaced_repo("order-count")
            fake_gl = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
            fake_git = self.fake_git('for a in "$@"; do [ "$a" = rev-list ] && exit 128; done\nexec %s "$@"\n'
                                     % shlex.quote(self.real_git()))
            r = self.history_scan(repo, fake_git, fake_gl, os.environ.get("PATH", ""))
            self.assert_rewrite_refused(r, ["history rewrite present: refs/replace/" + old], "rev-list fails")
            self.assertNotIn("cannot count the commits", r.stdout + r.stderr, "the count ran before the rewrite check")
        with self.subTest("a .gitattributes too: the rewrite refusal, no attributes line"):
            repo, old = self.replaced_repo("order-attributes")
            self.plant(os.path.join(repo, ".gitattributes"))
            fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_rewrite_refused(r, ["history rewrite present: refs/replace/" + old], "with attributes")
            self.assertEqual(self.attributes_lines(r), [], "the attributes check ran before the rewrite check")

    def test_ac50c_clean_repository_passes_with_replace_objects_off(self):
        repo = self.history_repo("repo", 2)
        log = os.path.join(self.world, "git-noreplace.log")
        fake_git = self.fake_git('{ printf "%%s " "$@"; printf "| NOREPLACE=%%s\\n" "${GIT_NO_REPLACE_OBJECTS-unset}"; '
                                 '} >> %s\nexec %s "$@"\n' % (shlex.quote(log), shlex.quote(self.real_git())))
        fake_gl = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake_git, fake_gl, os.environ.get("PATH", ""))
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertRegex(out, r"PASS\s+gitleaks \(history, 2 commits\)")
        self.assertEqual(self.rewrite_lines(r), [])
        git_env = [e for a, e in self.gitleaks_env() if a == "git"]
        self.assertEqual(len(git_env), 1, self.gitleaks_env())
        self.assertEqual(git_env[0].get("GIT_NO_REPLACE_OBJECTS"), "1", "gitleaks git ran with replace objects on")
        with open(log, encoding="utf-8") as f:
            calls = [l.split("|", 1) for l in f.read().splitlines()]
        for label, pick in (("rev-list --count", lambda a: "rev-list" in a and "--count" in a),
                            ("the log listing", lambda a: "log" in a and "--name-only" in a)):
            picked = [c for c in calls if pick(c[0].split())]
            self.assertTrue(picked, "the scan did not run %s" % label)
            for c in picked:
                self.assertEqual(c[1].strip(), "NOREPLACE=1", "%s ran with replace objects on" % label)
        caller = {"GIT_NO_REPLACE_OBJECTS": "0", "GIT_REPLACE_REF_BASE": "refs/replace/",
                  "GIT_GRAFT_FILE": os.path.join(repo, ".git", "info", "grafts")}
        with self.subTest("the caller sets GIT_NO_REPLACE_OBJECTS=0, GIT_REPLACE_REF_BASE and GIT_GRAFT_FILE"):
            code, calls, before, after = self.recorded_history_pass(repo, caller, 2)
            self.assertEqual(code, 0, "the scan did not pass")
            self.assertTrue(after == before, "os.environ changed during the scan")      # no diff: never print env
            self.assertTrue(all(before.get(k) == v for k, v in caller.items()),
                            "fixture: the caller's variables are not set")
            self.assert_git_calls_env(calls, ["GIT_REPLACE_REF_BASE", "GIT_GRAFT_FILE"], "replace caller")

    def recorded_history_pass(self, repo, caller, count):
        """history_pass run in-process with os.environ = the fixture environment plus `caller`, every
        subprocess.run recorded. Returns (code, [(argv, env)], os.environ before, os.environ after)."""
        import contextlib
        import io
        from unittest import mock
        scan = self.load_scan()
        gitleaks = os.path.join(self.fake_gitleaks("10:00AM INF %d commits scanned." % count), "gitleaks")
        files = subprocess.run(["git", "-C", repo, "ls-files", "-c", "-o", "--exclude-standard", "-z"],
                               env=dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null"), check=True, capture_output=True,
                               timeout=TIMEOUT).stdout.decode("utf-8").split("\0")
        files = [f for f in files if f]
        calls = []
        self.recorded_cwds = []         # ninth amendment: the cwd of each recorded call, in the same order
        real_run = subprocess.run

        def recording_run(args, *a, **k):
            env = k.get("env")
            calls.append((list(args), dict(os.environ if env is None else env)))
            self.recorded_cwds.append(k.get("cwd"))
            return real_run(args, *a, **k)

        with mock.patch.dict(os.environ, dict(self.env(), **caller), clear=True), \
                mock.patch.object(scan.subprocess, "run", recording_run), \
                contextlib.redirect_stdout(io.StringIO()):
            before = dict(os.environ)
            try:
                code = scan.history_pass(repo, gitleaks, files)
            except scan.ScanError as e:
                code = "ScanError: %s" % e
            after = dict(os.environ)
        return code, calls, before, after

    def assert_git_calls_env(self, calls, absent, label):
        """rev-list --count, the log listing and gitleaks git each ran, and every recorded call ran with
        GIT_NO_REPLACE_OBJECTS=1 and none of `absent`."""
        for name, pick in (("rev-list --count", lambda a: "rev-list" in a and "--count" in a),
                           ("the log listing", lambda a: "log" in a and "--name-only" in a),
                           ("gitleaks git", lambda a: os.path.basename(a[0]) == "gitleaks" and a[1:2] == ["git"])):
            self.assertTrue([c for c in calls if pick(c[0])], "%s: the scan did not run %s" % (label, name))
        for argv, env in calls:
            what = "%s: %s" % (label, " ".join(argv[:3]))
            self.assertEqual(env.get("GIT_NO_REPLACE_OBJECTS"), "1", "%s ran with replace objects on" % what)
            for var in absent:
                self.assertNotIn(var, env, "%s got %s" % (what, var))

    def other_repo(self):
        """A fixture repository the caller's GIT_* variables point at: 5 commits and a committed .gitattributes."""
        other = self.history_repo("other", 4)
        self.commit_change(other, "add attributes", add=[".gitattributes"])
        return other

    def test_ac50d_caller_git_variables_do_not_redirect_the_history_scan(self):
        other = self.other_repo()
        repo = self.history_repo("named", 2)
        env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
        count = int(subprocess.run(["git", "-C", repo, "rev-list", "--all", "--count"], env=env, check=True,
                                   capture_output=True, text=True, timeout=TIMEOUT).stdout.strip())
        other_count = int(subprocess.run(["git", "-C", other, "rev-list", "--all", "--count"], env=env, check=True,
                                         capture_output=True, text=True, timeout=TIMEOUT).stdout.strip())
        self.assertNotEqual(count, other_count, "fixture: the two repositories have the same count")
        three = {"GIT_DIR": os.path.join(other, ".git"), "GIT_WORK_TREE": other,
                 "GIT_INDEX_FILE": os.path.join(other, ".git", "index")}
        nine = dict(three, GIT_OBJECT_DIRECTORY=os.path.join(repo, ".git", "objects"),
                    GIT_ALTERNATE_OBJECT_DIRECTORIES=os.path.join(repo, ".git", "objects"),
                    GIT_COMMON_DIR=os.path.join(repo, ".git"), GIT_NAMESPACE="fixture-namespace",
                    GIT_REPLACE_REF_BASE="refs/replace/", GIT_GRAFT_FILE=os.path.join(repo, ".git", "info", "grafts"))
        cases = [("%s alone at another repository" % var, {var: value}) for var, value in three.items()]
        cases += [("GIT_DIR, GIT_WORK_TREE and GIT_INDEX_FILE at another repository", three),
                  ("all nine variables set", nine)]
        for label, changes in cases:
            with self.subTest(label):
                fake = self.fake_gitleaks("10:00AM INF %d commits scanned." % count)
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""), env_changes=changes)
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 0, "%s: %s" % (label, out))
                self.assertRegex(out, r"PASS\s+gitleaks \(history, %d commits\)" % count)
                self.assertEqual(self.attributes_lines(r), [], "%s: the other repository was checked" % label)
                git_env = [e for a, e in self.gitleaks_env() if a == "git"]
                self.assertEqual(len(git_env), 1, self.gitleaks_env())
                for var in SCRUBBED_GIT_VARS:
                    self.assertEqual(git_env[0].get(var), "", "%s: gitleaks git got %s" % (label, var))
                code, calls, before, after = self.recorded_history_pass(repo, changes, count)
                self.assertEqual(code, 0, "%s: the in-process scan did not pass" % label)
                self.assertTrue(after == before, "%s: os.environ changed during the scan" % label)
                self.assert_git_calls_env(calls, list(changes), label)

    def test_ac50f_caller_git_variables_do_not_redirect_the_file_scan(self):
        """Files are read from the named path, so the named repository holds a file the other does not."""
        finding = "fixture.person" + "@" + "corp-fixture.net"        # an email finding, built at run time
        other = self.raw_repo("other", {"notes.txt": b"nothing private here\n",
                                        "leak.txt": ("contact %s\n" % finding).encode()})
        three = {"GIT_DIR": os.path.join(other, ".git"), "GIT_WORK_TREE": other,
                 "GIT_INDEX_FILE": os.path.join(other, ".git", "index")}
        with self.subTest("the named repository is clean, the other is not"):
            repo = self.raw_repo("named-clean", {"notes.txt": b"nothing private here\n",
                                                 "named.txt": b"named only\n"})
            r = self.scan_env(repo, **three)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 0, out)
            self.assertIn("Scanning 2 files in named-clean", out, "the other repository's files were listed")
            self.assertNotIn("leak.txt", out)
        with self.subTest("the named repository has a finding the other has not"):
            repo = self.raw_repo("named-dirty", {"notes.txt": b"nothing private here\n",
                                                 "named.txt": ("contact %s\n" % finding).encode()})
            r = self.scan_env(repo, **three)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 1, "the named repository's finding was missed: " + out)
            self.assertIn("named.txt", out)

    @unittest.skipUnless(shutil.which("gitleaks"), "the real gitleaks is not installed")
    def test_ac50e_real_gitleaks_sees_a_leak_behind_a_replace_ref(self):
        """history_pass with rewrite_check patched out must report a token hidden by a replace ref. The token is
        made up, built at run time, never printed."""
        import contextlib
        import io
        import secrets
        from unittest import mock
        scan = self.load_scan()
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        token = "gh" + "p_" + "".join(secrets.choice(alphabet) for _ in range(36))
        gitleaks = shutil.which("gitleaks")
        repo = self.history_repo("replace-leak", 1)          # the clean commit
        clean = self.rev(repo, "HEAD")
        write(os.path.join(repo, "secret.txt"), "token = %s\n" % token)
        self.fixture_git(repo, "add", "--", "secret.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture secret")
        secret_commit = self.rev(repo, "HEAD")
        self.fixture_git(repo, "rm", "-q", "--", "secret.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture removal")
        self.fixture_git(repo, "replace", secret_commit, clean)
        env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
        for label, extra, listed in (("replace on", {}, False), ("replace off", {"GIT_NO_REPLACE_OBJECTS": "1"}, True)):
            listing = subprocess.run(["git", "-C", repo, "log", "--all", "--format=", "--name-only"],
                                     env=dict(env, **extra), check=True, capture_output=True, text=True,
                                     timeout=TIMEOUT).stdout.splitlines()
            self.assertEqual("secret.txt" in listing, listed, "fixture: %s" % label)
        files = subprocess.run(["git", "-C", repo, "ls-files", "-c", "-o", "--exclude-standard", "-z"], env=env,
                               check=True, capture_output=True, timeout=TIMEOUT).stdout.decode("utf-8").split("\0")
        files = [f for f in files if f]

        with self.subTest("rewrite_check patched out: gitleaks reports the hidden token"):
            out = io.StringIO()
            # Tenth amendment: history_patterns returns 0, so the case still tests gitleaks alone (no create).
            with mock.patch.dict(os.environ, self.env(), clear=True), \
                    mock.patch.object(scan, "rewrite_check", lambda *a, **k: None, create=True), \
                    mock.patch.object(scan, "history_patterns", lambda *a, **k: 0), \
                    contextlib.redirect_stdout(out):
                try:
                    code = scan.history_pass(repo, gitleaks, files)
                except scan.ScanError as e:
                    code = "ScanError: %s" % e
            self.assertFalse(token in out.getvalue(), "the token was printed")    # assertNotIn would show it
            text = out.getvalue().replace(token, "<token>")
            self.assertEqual(code, 1, "the leak behind the replace ref was not reported: %s" % text)
            self.assertIn("FAIL  gitleaks (history)", text.splitlines())
            self.assertNotRegex(text, r"PASS\s+gitleaks \(history")

        with self.subTest("control: without the patch the full scan refuses the replace ref"):
            run_env = self.env()
            run_env["PATH"] = os.environ.get("PATH", "")
            r = subprocess.run([sys.executable, TOOL, repo, "--config", self.config, "--history"], cwd=self.world,
                               env=run_env, capture_output=True, text=True, timeout=TIMEOUT)
            self.assertFalse(token in r.stdout + r.stderr, "the token was printed")
            out = (r.stdout + r.stderr).replace(token, "<token>")
            self.assertEqual(r.returncode, 2, out)
            lines = [l.strip() for l in out.splitlines()]
            self.assertIn("history rewrite present: refs/replace/" + secret_commit, lines)
            self.assertIn(REWRITE_CLOSING, lines)
            self.assertNotIn("CLEAN", out)

    # 51 (ninth amendment): merge content and gitleaks allowlists -------------------------------------
    def test_ac51a_gitleaks_git_call_ignores_allowlists_and_runs_in_the_repository(self):
        repo = self.history_repo("repo", 2)
        markers = {"GITLEAKS_CONFIG": "GLVAR-MARKER-config-never-printed",
                   "GITLEAKS_CONFIG_TOML": "GLVAR-MARKER-toml-never-printed",
                   "GITLEAKS_EXTRA": "GLVAR-MARKER-extra-never-printed"}
        for label, changes in (("the clean pass", {}), ("with GITLEAKS_* set by the caller", markers)):
            with self.subTest(label):
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""), env_changes=changes)
                out = r.stdout + r.stderr
                for value in markers.values():
                    self.assertNotIn(value, out, "%s: a GITLEAKS_* value was printed" % label)
                self.assertEqual(r.returncode, 0, "%s: %s" % (label, out))
                self.assertRegex(out, r"PASS\s+gitleaks \(history, 2 commits\)")
                git_argv = [a for a in self.gitleaks_argv() if a[:1] == ["git"]]
                self.assertEqual(len(git_argv), 1, self.gitleaks_argv())
                git_env = [e for a, e in self.gitleaks_env() if a == "git"]
                self.assertEqual(len(git_env), 1, self.gitleaks_env())
                env = git_env[0]
                self.assertEqual([env.get("ARG0")] + git_argv[0], [os.path.join(fake, "gitleaks")] + gl_git_args(repo),
                                 "%s: the gitleaks git argument list" % label)
                self.assertEqual(git_argv[0].count("--log-opts"), 1, label)
                self.assertEqual(env.get("CWD"), os.path.realpath(repo), "%s: gitleaks git working folder" % label)
                self.assertEqual(env.get("GITLEAKS_NAMES", "").split(), [],
                                 "%s: gitleaks git got GITLEAKS_* variables" % label)
                # the other values of 49k and 50c are still there
                self.assertEqual(env.get("GIT_NO_REPLACE_OBJECTS"), "1", label)
                envpart = [c[1] for c in self.gitleaks_calls() if c[0].split()[:1] == ["git"]][0] + " "
                for want in ("CFGCOUNT=1 ", "CFGKEY0=core.attributesFile ", "CFGVALUE0=/dev/null ",
                             "GLOBAL=/dev/null NOSYSTEM=1 ", "ATTRNOSYSTEM=1 ", "ATTRSOURCE=unset "):
                    self.assertIn(want, envpart, "%s: gitleaks git environment" % label)
                if changes:
                    # the scan's own environment is unchanged (best effort, as in test_ac44a: dir runs first)
                    dir_env = [e for a, e in self.gitleaks_env() if a == "dir"]
                    self.assertEqual(len(dir_env), 1, self.gitleaks_env())
                    self.assertEqual(sorted(dir_env[0].get("GITLEAKS_NAMES", "").split()), sorted(markers),
                                     "%s: the scan's own environment changed" % label)
        with self.subTest("in-process: os.environ unchanged, the gitleaks git call's env and cwd"):
            code, calls, before, after = self.recorded_history_pass(repo, markers, 2)
            self.assertEqual(code, 0, "the in-process scan did not pass")
            self.assertTrue(after == before, "os.environ changed during the scan")    # no diff: never print env
            self.assertTrue(all(before.get(k) == v for k, v in markers.items()), "fixture: GITLEAKS_* not set")
            picked = [i for i, (a, e) in enumerate(calls) if os.path.basename(a[0]) == "gitleaks" and a[1:2] == ["git"]]
            self.assertEqual(len(picked), 1, "gitleaks git calls: %d" % len(picked))
            argv, env = calls[picked[0]]
            self.assertEqual(argv[1:], gl_git_args(repo), "the in-process gitleaks git argument list")
            self.assertEqual([k for k in env if k.startswith("GITLEAKS_")], [], "gitleaks git got GITLEAKS_*")
            cwd = self.recorded_cwds[picked[0]]
            self.assertTrue(cwd is not None and os.path.realpath(cwd) == os.path.realpath(repo),
                            "gitleaks git cwd: %r" % (cwd,))

    def plant_config(self, path):
        """A gitleaks config file holding the content marker."""
        write(path, "# %s\n" % GLCONFIG_MARKER)

    def config_lines(self, r):
        """Every refusal line of the attributes check (attributes, symlinked folders, gitleaks config)."""
        return [l.strip() for l in (r.stdout + r.stderr).splitlines()
                if "attributes file" in l or "symlinked folder" in l or "gitleaks config" in l]

    def assert_config_refused(self, r, expected, label, closing=(GLCONFIG_CLOSING,)):
        out = r.stdout + r.stderr
        self.assert_history_fails_closed(r, GLCONFIG_CLOSING, label)
        self.assertEqual(self.config_lines(r), list(expected) + list(closing), "%s: the refusal lines" % label)
        for line in list(expected) + list(closing):
            self.assertIn(line, out.splitlines(), "%s: not exactly on its own line: %s" % (label, line))
        if ATTR_CLOSING not in closing:
            self.assertNotIn(ATTR_CLOSING, out, "%s: an attributes closing line" % label)
        self.assertEqual(self.git_calls_args(), [], "%s: gitleaks git was started" % label)
        self.assertNotIn(GLCONFIG_MARKER, out, "%s: the gitleaks config content was printed" % label)

    def add_then_remove(self, repo, rel):
        """A commit that adds `rel` (a gitleaks config file) and a later commit that removes it."""
        self.plant_config(os.path.join(repo, rel))
        self.fixture_git(repo, "add", "--", rel)
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "add " + rel)
        self.fixture_git(repo, "rm", "-q", "--", rel)
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "remove " + rel)

    def test_ac51b_gitleaks_config_files_are_refused(self):
        def untracked_top(repo):
            self.plant_config(os.path.join(repo, ".gitleaks.toml"))
            return ["gitleaks config present: .gitleaks.toml"]

        def untracked_sub(repo):
            self.plant_config(os.path.join(repo, "sub", ".GitLeaksIgnore"))
            return ["gitleaks config present: sub/.GitLeaksIgnore"]

        def ignored_sub(repo):
            write(os.path.join(repo, ".gitignore"), "sub/.GitLeaksIgnore\n")
            self.plant_config(os.path.join(repo, "sub", ".GitLeaksIgnore"))
            return ["gitleaks config present: sub/.GitLeaksIgnore"]

        def staged_then_deleted(repo):
            self.plant_config(os.path.join(repo, ".gitleaksignore"))
            self.fixture_git(repo, "add", "--", ".gitleaksignore")
            os.remove(os.path.join(repo, ".gitleaksignore"))
            return ["gitleaks config present: .gitleaksignore"]

        def in_history(repo):
            self.add_then_remove(repo, ".gitleaks.toml")
            self.assertFalse(os.path.lexists(os.path.join(repo, ".gitleaks.toml")), "fixture: still in the work tree")
            return ["gitleaks config in history: .gitleaks.toml"]

        for i, (label, make) in enumerate((("an untracked .gitleaks.toml at the top", untracked_top),
                                           ("an untracked sub/.GitLeaksIgnore", untracked_sub),
                                           ("sub/.GitLeaksIgnore listed in .gitignore", ignored_sub),
                                           ("a .gitleaksignore staged, then deleted", staged_then_deleted),
                                           ("a .gitleaks.toml added, then removed", in_history))):
            with self.subTest(label):
                repo = self.history_repo("glconfig-%d" % i, 2)       # fixed name per subtest (section 17 item 16b)
                expected = make(repo)
                count = subprocess.run(["git", "-C", repo, "rev-list", "--all", "--count"],
                                       env=dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null"), check=True,
                                       capture_output=True, text=True, timeout=TIMEOUT).stdout.strip()
                fake = self.fake_gitleaks("10:00AM INF %s commits scanned." % count)
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                self.assert_config_refused(r, expected, label)
        with self.subTest("combined: info/attributes, an untracked .gitleaks.toml, a history .gitleaksignore"):
            repo = self.history_repo("glconfig-combined", 2)
            self.add_then_remove(repo, ".gitleaksignore")
            self.plant(os.path.join(repo, ".git", "info", "attributes"))
            self.plant_config(os.path.join(repo, ".gitleaks.toml"))
            fake = self.fake_gitleaks("10:00AM INF 4 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_config_refused(r, ["attributes file present: .git/info/attributes",
                                           "gitleaks config present: .gitleaks.toml",
                                           "gitleaks config in history: .gitleaksignore"],
                                       "combined", closing=(ATTR_CLOSING, GLCONFIG_CLOSING))
            self.assertNotIn(ATTR_MARKER, r.stdout + r.stderr, "combined: the attributes content was printed")
        with self.subTest("near names pass: gitleaks.toml and .gitleaks.toml.bak"):
            repo = self.history_repo("glconfig-near", 2)
            self.plant_config(os.path.join(repo, "gitleaks.toml"))
            self.plant_config(os.path.join(repo, ".gitleaks.toml.bak"))
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 0, out)
            self.assertRegex(out, r"PASS\s+gitleaks \(history, 2 commits\)")
            self.assertEqual(self.config_lines(r), [])
            self.assertNotIn(GLCONFIG_MARKER, out)

    def fake_token(self):
        """A made-up GitHub-style token, built at run time; never in the source, never printed."""
        import secrets
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        return "gh" + "p_" + "".join(secrets.choice(alphabet) for _ in range(36))

    def ls_files(self, repo):
        files = subprocess.run(["git", "-C", repo, "ls-files", "-c", "-o", "--exclude-standard", "-z"],
                               env=dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null"), check=True, capture_output=True,
                               timeout=TIMEOUT).stdout.decode("utf-8").split("\0")
        return [f for f in files if f]

    def real_gitleaks_env(self):
        """The environment for a direct real-gitleaks control call (51c, 51d, 52e): no GITLEAKS_* variable,
        no personal git configuration, replace objects off."""
        env = {k: v for k, v in self.env().items() if not k.startswith("GITLEAKS_")}
        env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1")
        return env

    def direct_history_pass(self, scan, repo, files, token, patches=()):
        """history_pass run in-process with the real gitleaks and `patches` ((name, value) on the module).
        Returns (code or "ScanError: ...", output with the token replaced). The token is never shown."""
        import contextlib
        import io
        from unittest import mock
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, self.env(), clear=True))
            for name, value in patches:
                stack.enter_context(mock.patch.object(scan, name, value))      # no create: must exist
            stack.enter_context(contextlib.redirect_stdout(out))
            try:
                code = scan.history_pass(repo, shutil.which("gitleaks"), files)
            except scan.ScanError as e:
                code = "ScanError: %s" % e
        self.assertFalse(token in out.getvalue(), "the token was printed")    # assertNotIn would show it
        return code, out.getvalue().replace(token, "<token>")

    def full_history_scan(self, repo, token):
        env = self.env()
        env["PATH"] = os.environ.get("PATH", "")
        r = subprocess.run([sys.executable, TOOL, repo, "--config", self.config, "--history"], cwd=self.world,
                           env=env, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertFalse(token in r.stdout + r.stderr, "the token was printed")
        return r.returncode, (r.stdout + r.stderr).replace(token, "<token>")

    def assert_history_finding(self, code, out, label):
        self.assertEqual(code, 1, "%s: the leak was not reported: %s" % (label, out))
        self.assertIn("FAIL  gitleaks (history)", out.splitlines(), label)
        self.assertNotRegex(out, r"PASS\s+gitleaks \(history", label)
        self.assertNotIn("CLEAN", out, label)

    def evil_merge_repo(self, name, content):
        """Five commits: notes.txt; `side` changes notes.txt; main adds other.txt; a --no-ff merge of `side`
        whose resolution adds secret.txt holding `content`; a last commit removes secret.txt."""
        repo = self.history_repo(name, 0)
        self.fixture_git(repo, "add", "--", "notes.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture notes")
        self.fixture_git(repo, "checkout", "-q", "-b", "side")
        with open(os.path.join(repo, "notes.txt"), "a", encoding="utf-8") as f:
            f.write("side change\n")
        self.fixture_git(repo, "add", "--", "notes.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "side change")
        self.fixture_git(repo, "checkout", "-q", "-")
        write(os.path.join(repo, "other.txt"), "main change\n")
        self.fixture_git(repo, "add", "--", "other.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "main change")
        self.fixture_git(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
        write(os.path.join(repo, "secret.txt"), content)
        self.fixture_git(repo, "add", "--", "secret.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "merge side")
        self.fixture_git(repo, "rm", "-q", "--", "secret.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "remove secret")
        env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
        count = subprocess.run(["git", "-C", repo, "rev-list", "--all", "--count"], env=env, check=True,
                               capture_output=True, text=True, timeout=TIMEOUT).stdout.strip()
        self.assertEqual(count, "5", "fixture: commit count")
        return repo

    @unittest.skipIf(not shutil.which("gitleaks"), "the real gitleaks is not installed")
    def test_ac51c_real_gitleaks_sees_content_only_in_a_merge_commit(self):
        scan = self.load_scan()
        token = self.fake_token()
        repo = self.evil_merge_repo("evil-merge", "token = %s\n" % token)
        env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
        shown = subprocess.run(["git", "-C", repo, "show", "HEAD~1:secret.txt"], env=env, check=True,
                               capture_output=True, text=True, timeout=TIMEOUT).stdout
        self.assertTrue(token in shown, "fixture: the merge commit does not hold the token")
        # The removal commit's patch shows the token as a removed line, which gitleaks does not scan; what must
        # be missing without a merge diff option is an added line holding it (spec 51c, read with that limit).
        patch_log = subprocess.run(["git", "-C", repo, "log", "--all", "-p"], env=env, check=True,
                                   capture_output=True, text=True, timeout=TIMEOUT).stdout
        added = [l for l in patch_log.splitlines() if l.startswith("+") and not l.startswith("+++")]
        self.assertFalse(any(token in l for l in added),
                         "fixture: git log -p adds the token without a merge diff option")
        self.assertTrue(any(l.startswith("-") and token in l for l in patch_log.splitlines()),
                        "fixture: the removal commit does not show the token as removed")
        files = self.ls_files(repo)

        with self.subTest("control: the real gitleaks without --diff-merges misses the merge content"):
            # Section 17 item 16a: the case depends on --diff-merges=first-parent.
            old_opts = GL_LOG_OPTS.replace(" --diff-merges=first-parent", "")
            self.assertNotEqual(old_opts, GL_LOG_OPTS, "fixture: the option was not removed")
            args = [shutil.which("gitleaks")] + [old_opts if a == GL_LOG_OPTS else a for a in gl_git_args(repo)]
            control = subprocess.run(args, cwd=repo, env=self.real_gitleaks_env(), capture_output=True,
                                     timeout=TIMEOUT)
            self.assertFalse(token.encode() in control.stdout + control.stderr, "the token was printed")
            self.assertEqual(control.returncode, 0, "fixture: gitleaks found the merge content without the option")

        with self.subTest("attributes_check, commit_count and history_patterns patched: history_pass reports it"):
            # Tenth amendment: history_patterns returns 0, so this still tests gitleaks alone.
            code, out = self.direct_history_pass(scan, repo, files, token,
                                                 (("attributes_check", lambda *a, **k: None),
                                                  ("commit_count", lambda *a, **k: 5),
                                                  ("history_patterns", lambda *a, **k: 0)))
            self.assertFalse(isinstance(code, str), "history_pass raised %s" % code)
            self.assert_history_finding(code, out, "evil merge, bypassed")

        with self.subTest("without the patches the full scan reports it (exit 1 before the count)"):
            code, out = self.full_history_scan(repo, token)
            self.assert_history_finding(code, out, "evil merge, full scan")

        with self.subTest("known limit: a merge without a token fails closed on the count"):
            plain = self.evil_merge_repo("plain-merge", "nothing private here\n")
            code, out = self.full_history_scan(plain, token)
            self.assertEqual(code, 2, out)
            self.assertIn("commit count mismatch (", out)
            self.assertNotRegex(out, r"PASS\s+gitleaks \(history")
            self.assertNotIn("CLEAN", out)

    @unittest.skipIf(not shutil.which("gitleaks"), "the real gitleaks is not installed")
    def test_ac51d_real_gitleaks_ignores_gitleaks_allow(self):
        scan = self.load_scan()
        token = self.fake_token()
        gitleaks = shutil.which("gitleaks")
        repo = self.history_repo("allow-leak", 0)
        self.fixture_git(repo, "add", "--", "notes.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture notes")
        write(os.path.join(repo, "secret.txt"), token + " # gitleaks" + ":allow\n")
        self.fixture_git(repo, "add", "--", "secret.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture secret")
        self.fixture_git(repo, "rm", "-q", "--", "secret.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "remove secret")
        files = self.ls_files(repo)

        # control: without --ignore-gitleaks-allow the real gitleaks honours the comment
        args = [gitleaks] + [a for a in gl_git_args(repo) if a != "--ignore-gitleaks-allow"]
        control = subprocess.run(args, cwd=repo, env=self.real_gitleaks_env(), capture_output=True, timeout=TIMEOUT)
        self.assertFalse(token.encode() in control.stdout + control.stderr, "the token was printed")
        self.assertEqual(control.returncode, 0, "fixture: gitleaks reported the allowed line without the flag")

        with self.subTest("history_pass, only history_patterns patched (returns 0), reports the allowed line"):
            # Tenth amendment: history_patterns returns 0, so this still tests gitleaks alone.
            code, out = self.direct_history_pass(scan, repo, files, token, (("history_patterns", lambda *a, **k: 0),))
            self.assertFalse(isinstance(code, str), "history_pass raised %s" % code)
            self.assert_history_finding(code, out, "gitleaks:allow, in-process")

        with self.subTest("the full scan reports it"):
            code, out = self.full_history_scan(repo, token)
            self.assert_history_finding(code, out, "gitleaks:allow, full scan")

    # 52 (tenth amendment): non-commit refs, history patterns, no printed values, escaped paths ---------
    def git_out(self, repo, *args):
        """stdout of a fixture git call (no personal configuration), stripped."""
        env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
        return subprocess.run(["git", "-C", repo] + list(args), env=env, check=True, capture_output=True, text=True,
                              timeout=TIMEOUT).stdout.strip()

    def count_of(self, repo):
        return int(self.git_out(repo, "rev-list", "--all", "--count"))

    def blob_of(self, name, text):
        """A file named `name` (fixed by the caller) outside every fixture repository, holding `text`; returns
        its path. A name that already exists is a fixture error, never overwritten."""
        path = os.path.join(self.world, name)
        self.assertFalse(os.path.lexists(path), "fixture: %s already exists" % name)
        write(path, text)
        return path

    def tag_blob(self, repo, name, text):
        """`git hash-object -w` of a file holding `text` (never committed), then a lightweight tag on it."""
        loose = "loose-%s-%s.txt" % (os.path.basename(repo), name)
        blob = self.git_out(repo, "hash-object", "-w", self.blob_of(loose, text))
        self.fixture_git(repo, "tag", name, blob)
        self.assertEqual(self.git_out(repo, "cat-file", "-t", name), "blob", "fixture: not a blob tag")

    def fake_key(self):
        """(header line, body line) of a made-up private key, built at run time; never in the source."""
        import secrets
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        return ("-----BEGIN " + "RSA PRIV" + "ATE KEY-----", "".join(secrets.choice(alphabet) for _ in range(40)))

    def planted_values(self):
        """{label: value} of made-up values for each pattern, built at run time; never in the source."""
        header, body = self.fake_key()
        return {"token": self.fake_token(), "email": "person" + "@" + "mail.test",
                "path": "/" + "Users" + "/" + "fixturehome", "ip": ".".join(["10", "20", "30", "40"]),
                "key header": header, "key body": body}

    def assert_absent(self, text, values, label):
        """None of `values` appears in `text`; the message never shows a value."""
        for name in sorted(values):
            self.assertFalse(values[name] in text, "%s: the planted %s was printed" % (label, name))

    def masked(self, text, values):
        for v in values.values():
            text = text.replace(v, "<planted>")
        return text

    def ref_lines(self, out):
        """Every output line of ref_check (hit lines and the closing line)."""
        return [l.strip() for l in out.splitlines() if "ref does not point to a commit" in l or "non-commit ref" in l]

    def pattern_lines(self, out):
        """Every `PASS|FAIL  <pattern name> (history)` line, in output order."""
        rx = re.compile(r"^(PASS|FAIL)  (%s) \(history\)" % "|".join(re.escape(n) for n in PATTERN_NAMES))
        return [l for l in out.splitlines() if rx.match(l)]

    def assert_patterns(self, out, label, fails=None):
        """Exactly one line per pattern, in PATTERNS order, after the gitleaks history line: PASS, or the FAIL
        line given in `fails` ({name: whole line})."""
        fails = fails or {}
        lines = out.splitlines()
        expected = [fails.get(n, "PASS  %s (history)" % n) for n in PATTERN_NAMES]
        self.assertEqual(self.pattern_lines(out), expected, "%s: the history pattern lines" % label)
        gl = [i for i, l in enumerate(lines) if re.match(r"(PASS|FAIL)\s+gitleaks \(history", l)]
        self.assertEqual(len(gl), 1, "%s: the gitleaks history line" % label)
        first = min(i for i, l in enumerate(lines) if l in expected)
        self.assertGreater(first, gl[0], "%s: a pattern line before the gitleaks line" % label)

    def assert_clean_history(self, r, count, label):
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, "%s: %s" % (label, out))
        self.assertIn("PASS  gitleaks (history, %d commits)" % count, out.splitlines(), label)
        self.assert_patterns(out, label)
        self.assertIn("CLEAN", out, label)
        self.assertEqual(self.ref_lines(out), [], "%s: a ref line" % label)

    def assert_ref_refused(self, r, expected, label):
        out = r.stdout + r.stderr
        self.assert_history_fails_closed(r, REF_CLOSING, label)
        self.assertEqual(self.ref_lines(out), list(expected) + [REF_CLOSING], "%s: the ref lines" % label)
        for line in list(expected) + [REF_CLOSING]:
            self.assertIn(line, out.splitlines(), "%s: not exactly on its own line: %s" % (label, line))
        self.assertEqual(self.git_calls_args(), [], "%s: gitleaks git was started" % label)
        self.assertEqual(self.pattern_lines(out), [], "%s: history pattern lines" % label)

    def main_in_process(self, scan, repo, fake, history=True, patches=(), run=None):
        """privacy_scan.main() in-process with os.environ = the fixture environment (PATH: `fake` first), the
        module patches ((name, value), no create: each must exist) and subprocess.run replaced by `run`.
        Returns (exit code, stdout and stderr). os.environ is restored afterwards."""
        import contextlib
        import io
        from unittest import mock
        env = self.env()
        env["PATH"] = fake + os.pathsep + os.environ.get("PATH", "")
        argv = [TOOL, repo, "--config", self.config] + (["--history"] if history else [])
        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
            stack.enter_context(mock.patch.object(sys, "argv", argv))
            for name, value in patches:
                stack.enter_context(mock.patch.object(scan, name, value))
            if run is not None:
                stack.enter_context(mock.patch.object(scan.subprocess, "run", run))
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(out))
            try:
                code = scan.main()
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def test_ac52a_a_lightweight_tag_on_a_blob_is_refused(self):
        from unittest import mock
        token = self.fake_token()
        repo = self.history_repo("blob-tag", 2)
        self.tag_blob(repo, "lb", "token = %s\n" % token)
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        out = r.stdout + r.stderr
        self.assertFalse(token in out, "the token was printed")
        self.assert_ref_refused(r, ["ref does not point to a commit: refs/tags/lb"], "a blob tag")
        self.assertIn("PASS  token", out.splitlines(), "the file pass is not clean (the blob is not in the work tree)")
        with self.subTest("commit_count is not called"):
            scan = self.load_scan()
            counter = mock.Mock(wraps=scan.commit_count)
            code, text = self.main_in_process(scan, repo, fake, patches=(("commit_count", counter),))
            self.assertFalse(token in text, "the token was printed")
            self.assertEqual(code, 2, text)
            self.assertIn(REF_CLOSING, text.splitlines())
            self.assertFalse(counter.called, "commit_count was called with a blob tag in place")

    def test_ac52b_an_annotated_tag_on_a_tree_is_refused(self):
        with self.subTest("a tag on the first commit's tree"):
            repo = self.history_repo("tree-tag", 2)
            self.fixture_git(repo, "tag", "-a", "tt", self.git_out(repo, "rev-parse", "HEAD~1^{tree}"), "-m", "tt")
            self.assertEqual(self.git_out(repo, "cat-file", "-t", "tt^{}"), "tree", "fixture: not a tree tag")
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_ref_refused(r, ["ref does not point to a commit: refs/tags/tt"], "a tree tag")
        with self.subTest("a tag of that tag: both refs, in for-each-ref order"):
            repo = self.history_repo("tree-tag-tag", 2)
            self.fixture_git(repo, "tag", "-a", "tt", self.git_out(repo, "rev-parse", "HEAD~1^{tree}"), "-m", "tt")
            self.fixture_git(repo, "tag", "-a", "ttt", "tt", "-m", "ttt")
            order = [l for l in self.git_out(repo, "for-each-ref", "--format=%(refname)").splitlines()
                     if l.startswith("refs/tags/")]
            self.assertEqual(sorted(order), ["refs/tags/tt", "refs/tags/ttt"], "fixture: the tags")
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_ref_refused(r, ["ref does not point to a commit: " + ref for ref in order], "a tag of a tag")

    def test_ac52c_tags_of_tags_of_a_commit_pass(self):
        repo = self.history_repo("commit-tags", 2)
        self.fixture_git(repo, "tag", "-a", "t1", "-m", "t1")
        self.fixture_git(repo, "tag", "-a", "t2", "t1", "-m", "t2")
        self.fixture_git(repo, "tag", "light")
        self.fixture_git(repo, "branch", "second")
        self.assertEqual(self.git_out(repo, "cat-file", "-t", "t2"), "tag", "fixture: t2 is not a tag object")
        self.assertEqual(self.git_out(repo, "cat-file", "-t", "t2^{}"), "commit", "fixture: t2 does not peel to a commit")
        fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
        r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
        self.assert_clean_history(r, 2, "tags of tags of a commit")

    def test_ac52d_ref_check_order_and_failures(self):
        with self.subTest("a replace ref and a blob tag: only the rewrite lines"):
            repo, old = self.replaced_repo("rewrite-and-blob")
            self.tag_blob(repo, "lb", "nothing private here\n")
            fake = self.fake_gitleaks("10:00AM INF 3 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_rewrite_refused(r, ["history rewrite present: refs/replace/" + old], "rewrite and blob tag")
            self.assertEqual(self.ref_lines(r.stdout + r.stderr), [], "ref_check ran before rewrite_check")

        with self.subTest("ref_check runs after rewrite_check and before commit_count"):
            scan = self.load_scan()
            repo = self.history_repo("ref-order", 2)
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            order = []

            def recorded(name):
                real = getattr(scan, name)              # AttributeError while the step does not exist

                def call(*a, **k):
                    order.append(name)
                    return real(*a, **k)
                return call

            patches = [(n, recorded(n)) for n in ("rewrite_check", "ref_check", "commit_count")]
            code, text = self.main_in_process(scan, repo, fake, patches=patches)
            self.assertEqual(code, 0, text)
            self.assertEqual(order, ["rewrite_check", "ref_check", "commit_count"])

        with self.subTest("GIT_DIR names another repository with a blob tag: the named one still passes"):
            other = self.history_repo("other-blob", 3)
            self.tag_blob(other, "lb", "nothing private here\n")
            repo = self.history_repo("named-clean", 2)
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""),
                                  env_changes={"GIT_DIR": os.path.join(other, ".git")})
            self.assert_clean_history(r, 2, "GIT_DIR at another repository")

        with self.subTest("cat-file exits 128: cannot check the refs"):
            scan = self.load_scan()
            repo = self.history_repo("catfile", 2)
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            real_run = subprocess.run
            seen = []

            def run(args, *a, **k):
                if "cat-file" in list(args):
                    seen.append(True)
                    return subprocess.CompletedProcess(args, 128, b"", b"")
                return real_run(args, *a, **k)

            code, text = self.main_in_process(scan, repo, fake, run=run)
            self.assertTrue(seen, "the scan did not run git cat-file")
            self.assertEqual(code, 2, text)
            self.assertIn("cannot check the refs of catfile; do not commit", text)
            self.assertNotRegex(text, r"PASS\s+gitleaks \(history")
            self.assertEqual(self.pattern_lines(text), [], "history pattern lines after a failed ref check")
            self.assertNotIn("CLEAN", text)
            self.assertNotIn("Traceback", text)
            self.assertEqual(self.git_calls_args(), [], "gitleaks git was started")

    @unittest.skipIf(not shutil.which("gitleaks"), "the real gitleaks is not installed")
    def test_ac52e_real_gitleaks_skips_node_modules_and_the_history_patterns_do_not(self):
        token = self.fake_token()
        repo = self.history_repo("nm", 0)
        os.remove(os.path.join(repo, "notes.txt"))
        write(os.path.join(repo, "README"), "fixture readme\n")
        write(os.path.join(repo, "node_modules", "pkg", "index.js"), "const key = \"%s\";\n" % token)
        write(os.path.join(repo, "package-lock.json"), "{\"key\": \"%s\"}\n" % token)
        self.fixture_git(repo, "add", "--", "README", "node_modules/pkg/index.js", "package-lock.json")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture vendor files")
        h = self.git_out(repo, "rev-parse", "--short", "HEAD")
        self.fixture_git(repo, "rm", "-q", "--", "node_modules/pkg/index.js", "package-lock.json")
        write(os.path.join(repo, "README"), "fixture readme, changed\n")
        self.fixture_git(repo, "add", "--", "README")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "remove vendor files")
        self.assertEqual(self.count_of(repo), 2, "fixture: commit count")

        # control: the real gitleaks, run directly with 51a's arguments, misses both files (its path allowlist)
        control = subprocess.run([shutil.which("gitleaks")] + gl_git_args(repo), cwd=repo,
                                 env=self.real_gitleaks_env(), capture_output=True, timeout=TIMEOUT)
        self.assertFalse(token.encode() in control.stdout + control.stderr, "the token was printed")
        self.assertEqual(control.returncode, 0, "fixture: gitleaks found the vendor files itself")

        code, out = self.full_history_scan(repo, token)
        self.assertEqual(code, 1, out)
        lines = out.splitlines()
        self.assertIn("PASS  gitleaks (history, 2 commits)", lines)
        self.assertIn("FAIL  token (history) found in: %s node_modules/pkg/index.js, %s package-lock.json" % (h, h),
                      lines)
        self.assertNotIn("CLEAN", out)

    def planted_repo(self, name, files):
        """One clean commit, one commit adding `files` ({repo-relative path: text, or bytes written exactly}),
        one commit removing them. Returns (repo, the adding commit's short hash)."""
        repo = self.history_repo(name, 1)
        for rel, text in files.items():
            if isinstance(text, bytes):
                os.makedirs(os.path.dirname(os.path.join(repo, rel)), exist_ok=True)
                with open(os.path.join(repo, rel), "wb") as f:
                    f.write(text)
            else:
                write(os.path.join(repo, rel), text)
            self.fixture_git(repo, "add", "--", rel)
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "plant")
        h = self.git_out(repo, "rev-parse", "--short", "HEAD")
        self.fixture_git(repo, "rm", "-q", "--", *files)
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "remove")
        return repo, h

    def test_ac52f_history_patterns_with_the_fake_gitleaks(self):
        v = self.planted_values()
        token = v["token"]
        found = (
            ("a token", "secret.txt", "token = %s\n" % token, "token"),
            ("an email outside ALLOWED_EMAIL", "notes.txt", "write to %s\n" % v["email"], "email address"),
            ("a personal path", "paths.txt", "home is %s/x\n" % v["path"], "personal path"),
            ("a private key over two lines", "key.txt", "%s\n%s\n" % (v["key header"], v["key body"]), "private key"),
            ("a content line starting with ++", "plus.txt", "++ %s\n" % token, "token"),
        )
        for i, (label, rel, text, name) in enumerate(found):
            with self.subTest(label):
                repo, h = self.planted_repo("planted-%d" % i, {rel: text})
                fake = self.fake_gitleaks("10:00AM INF %d commits scanned." % self.count_of(repo))
                r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
                out = r.stdout + r.stderr
                self.assert_absent(out, v, label)
                out = self.masked(out, v)
                self.assertEqual(r.returncode, 1, "%s: %s" % (label, out))
                self.assert_patterns(out, label, {name: "FAIL  %s (history) found in: %s %s" % (name, h, rel)})
                self.assertNotIn("CLEAN", out, label)

        with self.subTest("an evil merge with a token: found at the merge's short hash"):
            repo = self.evil_merge_repo("planted-merge", "token = %s\n" % token)
            h = self.git_out(repo, "rev-parse", "--short", "HEAD~1")
            fake = self.fake_gitleaks("10:00AM INF 5 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            out = r.stdout + r.stderr
            self.assert_absent(out, v, "evil merge")
            out = self.masked(out, v)
            self.assertEqual(r.returncode, 1, out)
            self.assert_patterns(out, "evil merge", {"token": "FAIL  token (history) found in: %s secret.txt" % h})
            self.assertNotIn("CLEAN", out)

        with self.subTest("passing: lines starting with @unittest.skipIf and an allowed email"):
            repo, _ = self.planted_repo("planted-pass", {
                "deco.py": "".join(line + "\n" for line in ("@unittest.skipIf(True, 'x')",
                                                            "@unittest.skipIf(False, 'y')")),
                "allowed.txt": "write to t" + "@" + "example.invalid\n"})
            count = self.count_of(repo)
            fake = self.fake_gitleaks("10:00AM INF %d commits scanned." % count)
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            self.assert_clean_history(r, count, "skipIf lines and an allowed email")

        with self.subTest("nine files with a token in one commit: 8 pairs, then (and 1 more)"):
            names = ["f%d.txt" % n for n in range(1, 10)]
            repo, h = self.planted_repo("planted-nine", {n: "token = %s\n" % token for n in names})
            fake = self.fake_gitleaks("10:00AM INF %d commits scanned." % self.count_of(repo))
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            out = r.stdout + r.stderr
            self.assert_absent(out, v, "nine files")
            out = self.masked(out, v)
            self.assertEqual(r.returncode, 1, out)
            line = "FAIL  token (history) found in: " + ", ".join("%s %s" % (h, n) for n in names[:8]) + " (and 1 more)"
            self.assert_patterns(out, "nine files", {"token": line})

        for label, failure in (("the git call exits 128", "exit"), ("the git call raises OSError", "oserror")):
            with self.subTest("history_patterns fails: " + label):
                scan = self.load_scan()
                repo = self.history_repo("hp-fails-%s" % failure, 2)
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                real_run = subprocess.run
                seen = []

                def run(args, *a, _failure=failure, **k):
                    args_list = list(args)
                    if "log" in args_list and "-p" in args_list:
                        seen.append(True)
                        if _failure == "oserror":
                            raise OSError("fixture: git did not start")
                        return subprocess.CompletedProcess(args, 128, b"", b"")
                    return real_run(args, *a, **k)

                code, text = self.main_in_process(scan, repo, fake, run=run)
                self.assertTrue(seen, "%s: the scan did not run git log -p" % label)
                self.assertEqual(code, 2, "%s: %s" % (label, text))
                self.assertIn("history pattern scan failed: cannot read the history of hp-fails-%s; do not commit"
                              % failure, text.splitlines(), label)
                self.assertEqual([l for l in self.pattern_lines(text) if l.startswith("PASS")], [],
                                 "%s: a history pattern PASS line" % label)
                self.assertNotIn("CLEAN", text, label)
                self.assertNotIn("Traceback", text, label)

        with self.subTest("the git call: arguments, working folder and environment as section 7"):
            # Eleventh amendment (53 preamble): HISTORY_PATTERN_ARGS is now the list with --encoding and --root.
            self.assert_history_patch_call("hp-call")

    def assert_history_patch_call(self, name):
        """The `git log -p` call of history_patterns, recorded in-process on a fresh 2-commit fixture: its
        argument list is exactly HISTORY_PATTERN_ARGS, its working folder the repository, its environment the
        gitleaks git call's plus core.quotePath (section 7), and os.environ is unchanged afterwards."""
        repo = self.history_repo(name, 2)
        elsewhere = os.path.join(self.world, "no-such-attributes-file")
        caller = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "core.pager", "GIT_CONFIG_VALUE_0": "x",
                  "GIT_CONFIG_KEY_1": "core.attributesFile", "GIT_CONFIG_VALUE_1": elsewhere,
                  "GIT_CONFIG_PARAMETERS": "'core.quotepath'='false'", "GIT_ATTR_SOURCE": "HEAD",
                  "GITLEAKS_CONFIG": os.path.join(self.world, "no-such-gitleaks-config"),
                  "GIT_INDEX_FILE": os.path.join(self.world, "no-such-index")}
        code, calls, before, after = self.recorded_history_pass(repo, caller, 2)
        self.assertEqual(code, 0, "the in-process scan did not pass")
        self.assertTrue(after == before, "os.environ changed during the scan")      # no diff: never print env
        picked = [i for i, (a, e) in enumerate(calls) if a[:2] == ["git", "log"] and "-p" in a]
        self.assertEqual(len(picked), 1, "git log -p calls: %d" % len(picked))
        argv, env = calls[picked[0]]
        self.assertEqual(argv, HISTORY_PATTERN_ARGS, "the history pattern git call's arguments")
        cwd = self.recorded_cwds[picked[0]]
        self.assertTrue(cwd is not None and os.path.realpath(cwd) == os.path.realpath(repo),
                        "the history pattern git call's working folder: %r" % (cwd,))
        gl = [e for a, e in calls if os.path.basename(a[0]) == "gitleaks" and a[1:2] == ["git"]]
        self.assertEqual(len(gl), 1, "gitleaks git calls: %d" % len(gl))
        expected = dict(gl[0], GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_1="core.quotePath", GIT_CONFIG_VALUE_1="true")
        for k, want in (("GIT_CONFIG_COUNT", "2"), ("GIT_CONFIG_KEY_0", "core.attributesFile"),
                        ("GIT_CONFIG_VALUE_0", "/dev/null"), ("GIT_CONFIG_KEY_1", "core.quotePath"),
                        ("GIT_CONFIG_VALUE_1", "true"), ("GIT_CONFIG_GLOBAL", "/dev/null"),
                        ("GIT_CONFIG_NOSYSTEM", "1"), ("GIT_NO_REPLACE_OBJECTS", "1"), ("GIT_ATTR_NOSYSTEM", "1")):
            self.assertEqual(env.get(k), want, "the history pattern git call's %s" % k)
        for k in ("GIT_CONFIG_PARAMETERS", "GIT_ATTR_SOURCE", "GIT_CONFIG_KEY_2") + SCRUBBED_GIT_VARS:
            self.assertNotIn(k, env, "the history pattern git call got %s" % k)
        self.assertEqual([k for k in env if k.startswith("GITLEAKS_")], [], "the git call got GITLEAKS_*")
        differ = sorted(k for k in set(env) | set(expected) if env.get(k) != expected.get(k))
        self.assertEqual(differ, [], "variables that differ from the gitleaks git call's environment")
        return argv

    def test_ac52g_no_raw_value_in_any_fail_line(self):
        v = self.planted_values()
        a_text = "token %s\nmail %s\nhome %s/x\nhost %s\n%s\n%s\n" % (
            v["token"], v["email"], v["path"], v["ip"], v["key header"], v["key body"])
        expected = ["FAIL  token found in: a.txt, b.txt", "FAIL  email address found in: a.txt",
                    "FAIL  personal path found in: a.txt", "FAIL  private IP found in: a.txt",
                    "FAIL  private key found in: a.txt"]

        def check(r, label):
            out = r.stdout + r.stderr
            self.assert_absent(out, v, label)
            out = self.masked(out, v)
            self.assertEqual(r.returncode, 1, "%s: %s" % (label, out))
            lines = out.splitlines()
            for line in expected:
                self.assertIn(line, lines, label)
            for line in lines:
                if "found in:" in line:
                    self.assertNotIn("(", line.split("found in:", 1)[1], "%s: a ( after found in: %s" % (label, line))
            self.assertNotIn("CLEAN", out, label)
            return out

        files = {"a.txt": a_text.encode(), "b.txt": ("again %s\n" % v["token"]).encode()}
        with self.subTest("the file pass"):
            check(self.scan(self.raw_repo("values", files)), "file pass")
        with self.subTest("nine files with a token: 8 names, then (and 1 more)"):
            names = ["f%d.txt" % n for n in range(1, 10)]
            r = self.scan(self.raw_repo("values-nine", {n: ("token %s\n" % v["token"]).encode() for n in names}))
            out = r.stdout + r.stderr
            self.assert_absent(out, v, "nine files")
            out = self.masked(out, v)
            self.assertEqual(r.returncode, 1, out)
            self.assertIn("FAIL  token found in: " + ", ".join(names[:8]) + " (and 1 more)", out.splitlines())
        with self.subTest("with --history, the file-pass lines are the same"):
            repo = self.raw_repo("values-history", files)          # untracked: no commit, count 0
            fake = self.fake_gitleaks("10:00AM INF 0 commits scanned.")
            out = check(self.history_scan(repo, fake, os.environ.get("PATH", "")), "--history")
            self.assertIn("PASS  gitleaks (history, 0 commits)", out.splitlines())

    def test_ac52h_paths_are_printed_escaped(self):
        token = self.fake_token()
        values = {"token": token}
        with self.subTest("a file name holding a newline and a forged PASS line"):
            name = "a\nPASS  x.txt"
            repo = self.raw_repo("escaped-newline", {"notes.txt": b"nothing private here\n",
                                                     name: ("token %s\n" % token).encode()})
            self.fixture_git(repo, "add", "--", name, "notes.txt")
            r = self.scan(repo)
            out = r.stdout + r.stderr
            self.assert_absent(out, values, "newline name")
            out = self.masked(out, values)
            self.assertEqual(r.returncode, 1, out)
            self.assertTrue([l for l in out.splitlines()
                             if l.startswith("FAIL  token found in:") and "a\\x0aPASS  x.txt" in l],
                            "no FAIL token line naming the escaped file: " + out)
            self.assertEqual([l for l in out.splitlines() if l.startswith("PASS  x.txt")], [], "a forged PASS line")
        with self.subTest("ESC, DEL and U+0085 in a file name"):
            name = "e\x1b[2Kd\x7fn\u0085.txt"
            repo = self.raw_repo("escaped-controls", {"notes.txt": b"nothing private here\n",
                                                      name: ("token %s\n" % token).encode()})
            self.fixture_git(repo, "add", "--", name, "notes.txt")
            r = self.scan(repo)
            out = r.stdout + r.stderr
            self.assert_absent(out, values, "control characters")
            out = self.masked(out, values)
            self.assertEqual(r.returncode, 1, ascii(out))
            self.assertIn("e\\x1b[2Kd\\x7fn\\x85.txt", out, ascii(out))
            for ch in ("\x1b", "\x7f", "\u0085"):
                self.assertNotIn(ch, out, "a raw %s in the output" % ascii(ch))
        with self.subTest("--history: an attributes file in a folder named with a forged CLEAN line"):
            repo = self.history_repo("escaped-folder", 2)
            folder = "d\nCLEAN: safe to commit."
            self.plant(os.path.join(repo, folder, ".gitattributes"))
            fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
            r = self.history_scan(repo, fake, os.environ.get("PATH", ""))
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 2, out)
            lines = out.splitlines()
            self.assertIn("attributes file present: d\\x0aCLEAN: safe to commit./.gitattributes", lines)
            self.assertIn(ATTR_CLOSING, lines)
            self.assertNotIn("CLEAN: safe to commit.", lines, "a forged CLEAN line")
            self.assertNotRegex(out, r"PASS\s+gitleaks \(history")
            self.assertEqual(self.git_calls_args(), [], "gitleaks git was started")
            self.assertNotIn(ATTR_MARKER, out)

    def test_ac52h_shown_escapes_control_characters(self):
        scan = self.load_scan()
        controls = list(range(0x00, 0x20)) + [0x7f] + list(range(0x80, 0xa0))
        for cp in controls:
            self.assertEqual(scan.shown(chr(cp)), "\\x%02x" % cp, "U+%04X" % cp)
        self.assertEqual(scan.shown("a\nb\x1b[2K"), "a\\x0ab\\x1b[2K")
        for kept in (" ", "~", "é", "\\", "plain/path.txt", "\u00a0"):
            self.assertEqual(scan.shown(kept), kept, ascii(kept))

    # 53 (eleventh amendment): newline-only split, pinned log output, every commit read -------------
    def counted_scan(self, repo):
        """--history with the fake gitleaks printing the fixture's own commit count (criterion 53)."""
        fake = self.fake_gitleaks("10:00AM INF %d commits scanned." % self.count_of(repo))
        return self.history_scan(repo, fake, os.environ.get("PATH", ""))

    def assert_fail_token(self, r, values, h, path, label):
        """Criterion 53's "FAIL token": exit 1, exactly `FAIL  token (history) found in: <h> <path>`, the other
        patterns PASS, never CLEAN, and no planted value anywhere in the output. Returns the masked output."""
        out = r.stdout + r.stderr
        self.assert_absent(out, values, label)
        out = self.masked(out, values)
        self.assertEqual(r.returncode, 1, "%s: %s" % (label, ascii(out)))
        self.assert_patterns(out, label, {"token": "FAIL  token (history) found in: %s %s" % (h, path)})
        self.assertNotIn("CLEAN", out, label)
        return out

    def tenth_amendment_patch(self, repo):
        """The fixture's patch from the tenth amendment's list (no --encoding, no --root), as bytes. Read in
        memory only, never printed: the controls below show that each case depends on the new options."""
        old = [a for a in HISTORY_PATTERN_ARGS if a not in ("--encoding=UTF-8", "--root")]
        self.assertEqual(len(old), len(HISTORY_PATTERN_ARGS) - 2, "fixture: the options were not removed")
        return subprocess.run(old, cwd=repo, env=dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null"), check=True,
                              capture_output=True, timeout=TIMEOUT).stdout

    def secret_then_removed(self, name, token):
        """Commit 1 (the root) adds notes.txt and secret.txt holding `token`; commit 2 removes secret.txt.
        Returns (repo, commit 1's short hash)."""
        repo = self.history_repo(name, 0)
        write(os.path.join(repo, "secret.txt"), "token = %s\n" % token)
        self.fixture_git(repo, "add", "--", "notes.txt", "secret.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture secret")
        h = self.git_out(repo, "rev-parse", "--short", "HEAD")
        self.fixture_git(repo, "rm", "-q", "--", "secret.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "remove secret")
        self.assertEqual(self.count_of(repo), 2, "fixture: commit count")
        return repo, h

    def test_ac53a_line_breaks_inside_an_added_line(self):
        token = self.fake_token()
        values = {"token": token}
        for label, slug, brk in (("form feed", "ff", "\x0c"), ("lone CR", "cr", "\r"),
                                 ("U+2028", "u2028", "\u2028"), ("U+0085", "u0085", "\u0085")):
            with self.subTest(label):
                repo, h = self.planted_repo("split-" + slug,
                                            {"secret.txt": ("x" + brk + "token = %s\n" % token).encode("utf-8")})
                self.assert_fail_token(self.counted_scan(repo), values, h, "secret.txt", label)
        with self.subTest("a forged `commit 0` after a form feed, then a token later in the same hunk"):
            text = "x\x0ccommit 0\nmiddle line\ntoken = %s\n" % token
            repo, h = self.planted_repo("split-forged-commit", {"secret.txt": text.encode("utf-8")})
            self.assert_fail_token(self.counted_scan(repo), values, h, "secret.txt", "forged commit line")

    def test_ac53b_a_crlf_file(self):
        token = self.fake_token()
        repo, h = self.planted_repo("crlf", {"crlf.txt": ("first line\r\ntoken = %s\r\nlast line\r\n" % token)
                                             .encode("utf-8")})
        self.assert_fail_token(self.counted_scan(repo), {"token": token}, h, "crlf.txt", "CRLF file")

    def test_ac53c_log_output_encoding_utf16_does_not_blind_the_step(self):
        token = self.fake_token()
        repo, h = self.secret_then_removed("utf16", token)
        self.fixture_git(repo, "config", "i18n.logOutputEncoding", "UTF-16")      # the fixture's own .git/config
        self.assertEqual(self.git_out(repo, "config", "--get", "i18n.logOutputEncoding"), "UTF-16", "fixture")
        # control: with the tenth amendment's list git prints no `commit ` header line at all
        old = self.tenth_amendment_patch(repo)
        self.assertFalse(any(l.startswith(b"commit ") for l in old.split(b"\n")),
                         "fixture: the old list still prints commit headers under UTF-16")
        self.assert_fail_token(self.counted_scan(repo), {"token": token}, h, "secret.txt", "UTF-16 log output")

    def test_ac53d_log_show_root_false_does_not_hide_the_root_commit(self):
        token = self.fake_token()
        repo, h = self.secret_then_removed("showroot", token)
        self.assertEqual(self.git_out(repo, "rev-list", "--max-parents=0", "--abbrev-commit", "HEAD"), h,
                         "fixture: the token is not in the root commit")
        self.fixture_git(repo, "config", "log.showRoot", "false")                 # the fixture's own .git/config
        # control: with the tenth amendment's list no added line holds the token (the root diff is hidden)
        old = self.tenth_amendment_patch(repo)
        self.assertFalse(any(l.startswith(b"+") and token.encode() in l for l in old.split(b"\n")),
                         "fixture: the old list shows the root commit's diff")
        self.assert_fail_token(self.counted_scan(repo), {"token": token}, h, "secret.txt", "log.showRoot=false")

    def test_ac53e_every_commit_must_be_read(self):
        body = b"diff --git a/x.txt b/x.txt\nnew file mode 100644\n--- /dev/null\n+++ b/x.txt\n@@ -0,0 +1 @@\n+hello\n"
        for label, name, patch, line in (
                ("a patch with no commit line", "no-headers", body,
                 "history pattern scan failed: no commits read from no-headers; do not commit"),
                ("a patch with one commit line of 2", "one-header", b"commit abc1234\n\n" + body,
                 "history pattern scan failed: commit count mismatch (1 of 2); do not commit")):
            with self.subTest(label):
                scan = self.load_scan()
                repo = self.history_repo(name, 2)
                fake = self.fake_gitleaks("10:00AM INF 2 commits scanned.")
                real_run = subprocess.run
                seen = []

                def run(args, *a, _patch=patch, **k):
                    args_list = list(args)
                    if "log" in args_list and "-p" in args_list:
                        seen.append(True)
                        return subprocess.CompletedProcess(args, 0, _patch, b"")
                    return real_run(args, *a, **k)

                code, text = self.main_in_process(scan, repo, fake, run=run)
                self.assertTrue(seen, "%s: the scan did not run git log -p" % label)
                self.assertEqual(code, 2, "%s: %s" % (label, text))
                self.assertIn(line, text.splitlines(), "%s: %s" % (label, text))
                self.assertEqual(self.pattern_lines(text), [], "%s: a history pattern line" % label)
                self.assertNotIn("CLEAN", text, label)
                self.assertNotIn("Traceback", text, label)

    def test_ac53f_the_git_call_gains_encoding_and_root(self):
        argv = self.assert_history_patch_call("hp-call-53")
        self.assertEqual(argv[1:4], ["log", "--encoding=UTF-8", "--root"], "the options right after log")

    def test_ac53g_a_name_with_a_space_loses_git_s_trailing_tab(self):
        token = self.fake_token()
        values = {"token": token}
        quoted = "x y\u00e9.txt"
        for label, slug, name, path, header in (
                ("foo bar.txt", "plain", "foo bar.txt", "foo bar.txt", b"+++ b/foo bar.txt\t"),
                ("a quoted name", "quoted", quoted, "x y\\303\\251.txt", b'+++ "b/x y\\303\\251.txt"\t')):
            with self.subTest(label):
                repo, h = self.planted_repo("space-" + slug, {name: "token = %s\n" % token})
                # control: git ends this name's +++ line with a tab (core.quotePath on, as the scan pins it)
                env = dict(self.env(), GIT_CONFIG_GLOBAL="/dev/null")
                patch = subprocess.run(["git", "-c", "core.quotePath=true"] + HISTORY_PATTERN_ARGS[1:], cwd=repo,
                                       env=env, check=True, capture_output=True, timeout=TIMEOUT).stdout
                self.assertTrue(header in patch.split(b"\n"), "fixture: no +++ line ending in a tab for %s" % label)
                out = self.assert_fail_token(self.counted_scan(repo), values, h, path, label)
                self.assertNotIn("\\x09", out, "%s: an escaped tab in the output" % label)
                self.assertNotIn("\t", out, "%s: a raw tab in the output" % label)
                self.assertNotIn('"b/', out, "%s: git's quotes kept" % label)

    def test_ac53h_line_breaks_without_a_value_pass(self):
        import contextlib
        import io
        from unittest import mock
        repo = self.history_repo("breaks-clean", 0)
        files = {"ff.txt": b"alpha\x0cbeta\n", "cr.txt": b"alpha\rbeta\n",
                 "ls.txt": "alpha\u2028beta\n".encode("utf-8"), "crlf.txt": b"alpha\r\nbeta\r\n"}
        for rel, data in files.items():
            with open(os.path.join(repo, rel), "wb") as f:
                f.write(data)
        self.fixture_git(repo, "add", "--", "notes.txt")
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture notes")
        self.fixture_git(repo, "add", "--", *files)
        self.fixture_git(repo, "commit", "-q", "--no-verify", "-m", "fixture line breaks")
        count = self.count_of(repo)
        self.assertEqual(count, 2, "fixture: commit count")

        with self.subTest("the full scan: a clean pass"):
            self.assert_clean_history(self.counted_scan(repo), count, "line breaks without a value")

        with self.subTest("history_patterns(repo, env, count) called directly returns 0"):
            scan = self.load_scan()
            out = io.StringIO()
            with mock.patch.dict(os.environ, self.env(), clear=True), contextlib.redirect_stdout(out):
                env = scan.git_env(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
                try:
                    result = scan.history_patterns(repo, env, count)
                except TypeError as e:
                    result = "TypeError: %s" % e
            self.assertEqual(result, 0, "history_patterns(repo, env, count): %s" % out.getvalue())
            self.assertEqual(self.pattern_lines(out.getvalue()), ["PASS  %s (history)" % n for n in PATTERN_NAMES])


if __name__ == "__main__":
    unittest.main()
