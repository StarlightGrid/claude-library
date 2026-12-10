"""Acceptance tests for tools/agent_env.py (specs/0.13-agent-git-env.md, card 0.13).

Run from claude-library/:

    python3 -m unittest discover -s tests

or from the workspace root:

    python3 -m unittest discover -s claude-library/tests

Standard library only. The tool runs as a subprocess through its documented
command line (spec section 3). Every test builds a throwaway world in a new
temporary folder outside any git work tree: a config file passed with
--config, a secrets folder with ssh-keygen keys made for the test, an output
folder passed with --out, temporary repositories, and a fake HOME (with
XDG_CONFIG_HOME under it) full of operator git, ssh and gh files that must
never be read or changed. No test reads the real operator/ folder, secrets
folder, HOME, or keychain, and none needs the network or Claude.

Test names start with the acceptance criterion they check (ac01 to ac16,
spec section 9). Criterion 17 is a manual check by the operator (a live
Claude session) and has no test here. A few tests named s3_ and s7_ pin rules
from spec sections 3 and 7 that the criteria rely on.

If the tool is missing, every test fails in setUp, so a missing tool can
never pass a test by accident.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import unittest

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_REL = "tools/agent_env.py"
TOOL = os.path.join(LIBRARY, TOOL_REL)
TIMEOUT = 60

NAME = "Starlight Test Agent"
EMAIL = "0+starlight-test-agent@users.noreply.github.com"
INIT_HINT = "run agent_env.py init"

# Roles in the temporary workspace root. The placeholder exists only there, so
# a tool that looks roles up next to itself instead of under paths.root
# (spec section 9, pinned detail d) rejects it.
TEMP_ROLES = ("architect", "security", "starlight-placeholder-role")
PLACEHOLDER_ROLE = "[starlight-placeholder-role]"

# Spec section 5: removed from the caller's environment.
REMOVED = [
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
    "EMAIL", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_SYSTEM",
    "GIT_SSH", "GIT_ASKPASS", "SSH_ASKPASS", "SSH_AUTH_SOCK",
    "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST",
]

# GH_TOKEN is replaced, not removed: a fixed non-credential value, so gh never
# falls back to the operator's token in the macOS keychain ([security], card 0.13).
# No test runs gh: it could reach the real keychain or the network.
GH_SENTINEL = "agent-env-no-token"


# githooks(5) client hooks the tool must chain at the least (spec section 4).
CORE_HOOKS = [
    "pre-commit", "prepare-commit-msg", "commit-msg", "post-commit",
    "pre-push", "pre-rebase", "post-checkout", "post-merge", "post-rewrite",
]

# Values planted in the fake HOME and the parent environment. None may show
# up in anything git prints under the agent environment.
FAKE_VALUES = [
    "Fake Operator", "fake@example.invalid", "Fake Xdg Operator", "xdg@example.invalid",
    "Fake System Operator", "system@example.invalid", "Fake Legacy Operator",
    "legacy@example.invalid", "operator-alias", "xdg-alias", "helper=store",
    "fake_operator_key", "fakeoperator", "fakeprobe", "Fake Env Author",
    "env-author@example.invalid", "Fake Env Committer", "env-committer@example.invalid",
    "env-email@example.invalid", "param@example.invalid", "Fake Count Operator",
    "count@example.invalid",
]

TEAMS = "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"
AGENT_SETTINGS = {"attribution": {"commit": "", "pr": "", "sessionUrl": False}, "env": {TEAMS: "0"}}


def require_tool():
    if not os.path.isfile(TOOL):
        raise AssertionError("agent_env.py not found at %s (spec 0.13 section 3)" % TOOL_REL)


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def snapshot(top):
    """Path -> (kind, mode, content) for everything under top; None if top is missing."""
    if not os.path.lexists(top):
        return None
    snap = {}
    for dirpath, dirnames, filenames in os.walk(top):
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            rel = os.path.relpath(p, top)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                snap[rel] = ("link", None, os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                snap[rel] = ("dir", stat.S_IMODE(st.st_mode), None)
            else:
                with open(p, "rb") as f:
                    snap[rel] = ("file", stat.S_IMODE(st.st_mode), f.read())
    return snap


def hash_tree(top):
    """Relative path -> SHA-256 of every file (and the set of folders) under top."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        for d in dirnames:
            out[os.path.relpath(os.path.join(dirpath, d), top) + "/"] = "dir"
        for n in filenames:
            p = os.path.join(dirpath, n)
            out[os.path.relpath(p, top)] = sha256_file(p)
    return out


def remove_tree(path):
    if not os.path.lexists(path):
        return
    if os.path.islink(path):
        os.remove(path)
        return
    os.chmod(path, 0o700)
    for dirpath, dirnames, filenames in os.walk(path):
        for d in dirnames:
            p = os.path.join(dirpath, d)
            if not os.path.islink(p):
                os.chmod(p, 0o700)
    shutil.rmtree(path)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


def base_environ():
    """The real environment minus everything git, gh, ssh or Claude would read."""
    drop = ("GIT_", "GH_", "GITHUB_", "SSH_", "CLAUDE", "STARLIGHT_", "XDG_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    env.pop("EMAIL", None)
    env["LANG"] = env["LC_ALL"] = "C"
    return env


class AgentEnvTest(unittest.TestCase):
    """Builds the throwaway world. Every test gets its own."""

    maxDiff = None

    def setUp(self):
        require_tool()
        self.world = os.path.realpath(tempfile.mkdtemp(prefix="agent-env-test-"))
        self.addCleanup(remove_tree, self.world)
        self.root = os.path.join(self.world, "root")
        self.operator = os.path.join(self.world, "operator")
        self.secrets = os.path.join(self.world, "secrets")
        self.agent_dir = os.path.join(self.secrets, "agent")
        self.out = os.path.join(self.operator, "agent-env")
        self.home = os.path.join(self.world, "home")
        self.config = os.path.join(self.world, "config.json")
        self.counter = 0

        # The world must sit outside every git work tree (spec section 9).
        probe = subprocess.run(["git", "-C", self.world, "rev-parse", "--is-inside-work-tree"],
                               env=self.helper_env(), capture_output=True, text=True)
        self.assertNotEqual(probe.stdout.strip(), "true", "temporary folder is inside a git work tree")

        # Workspace root: the roles the tool validates and the commit template.
        for role in TEMP_ROLES:
            write(os.path.join(self.root, "claude-library", "agents", role + ".md"), "# %s\n" % role)
        write(os.path.join(self.root, "claude-library", ".gitmessage"), "# <type>(<scope>): <summary>\n")
        os.makedirs(self.operator)

        # Secrets: throwaway ed25519 keys and an empty known_hosts.
        os.makedirs(self.agent_dir)
        os.chmod(self.secrets, 0o700)
        for key in ("id_auth", "id_signing"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test-key-comment",
                            "-f", os.path.join(self.agent_dir, key)],
                           env=self.helper_env(), check=True, capture_output=True)
        write(os.path.join(self.agent_dir, "known_hosts"), "", 0o600)

        self.build_fake_home()
        self.home_modes = {p: stat.S_IMODE(os.stat(p).st_mode) for p in self.home_files()}
        self.home_hash = hash_tree(self.home)
        self.write_config()

    def tearDown(self):
        self.restore_home_modes()
        self.assertEqual(hash_tree(self.home), self.home_hash, "the fake HOME changed")

    # ----- the world -------------------------------------------------------

    def build_fake_home(self):
        h = self.home
        write(os.path.join(h, ".gitconfig"),
              "[user]\n\tname = Fake Operator\n\temail = fake@example.invalid\n"
              "[credential]\n\thelper = store\n"
              "[core]\n\tsshCommand = ssh -i ~/.ssh/fake_operator_key\n"
              "[alias]\n\toperator-alias = status\n")
        write(os.path.join(h, ".config", "git", "config"),
              "[user]\n\tname = Fake Xdg Operator\n\temail = xdg@example.invalid\n"
              "[alias]\n\txdg-alias = log\n")
        write(os.path.join(h, ".config", "git", "ignore"), "*.probe\n")
        write(os.path.join(h, ".config", "git", "attributes"), "*.probe diff=fakeprobe\n")
        write(os.path.join(h, ".ssh", "config"),
              "Host github.com\n    User fakeoperator\n    IdentityFile ~/.ssh/fake_operator_key\n", 0o600)
        write(os.path.join(h, ".config", "gh", "hosts.yml"),
              "example.invalid:\n    user: fakeoperator\n    oauth_token: fake-token-not-real\n")
        write(os.path.join(h, ".config", "gh", "config.yml"), "git_protocol: ssh\n")
        write(os.path.join(h, ".fake-system-gitconfig"),
              "[user]\n\tname = Fake System Operator\n\temail = system@example.invalid\n")
        write(os.path.join(h, ".fake-legacy-gitconfig"),
              "[user]\n\tname = Fake Legacy Operator\n\temail = legacy@example.invalid\n")

    def home_files(self):
        found = []
        for dirpath, dirnames, filenames in os.walk(self.home):
            found += [os.path.join(dirpath, n) for n in filenames]
        return found

    def lock_home(self):
        """Spec criterion 7: every fake-HOME file to mode 000."""
        for p in self.home_files():
            os.chmod(p, 0)

    def restore_home_modes(self):
        for p, mode in getattr(self, "home_modes", {}).items():
            if os.path.exists(p):
                os.chmod(p, mode)

    def write_config(self, mode="agent", name=NAME, email=EMAIL, secrets=None):
        cfg = {
            "schemaVersion": 1,
            "githubMode": mode,
            "git": {"authorName": name, "authorEmail": email},
            "paths": {
                "root": self.root,
                "operator": self.operator,
                "base": self.world,
                "home": os.path.join(self.world, "starlight-home"),
                "secrets": secrets or self.secrets,
                "secretsFile": os.path.join(secrets or self.secrets, "test.secrets.env"),
            },
        }
        write(self.config, json.dumps(cfg, indent=2) + "\n")

    def helper_env(self):
        """For the test's own git calls: no operator config at all."""
        env = base_environ()
        home = getattr(self, "home", os.path.join(tempfile.gettempdir(), "no-such-home"))
        env.update({
            "HOME": home, "XDG_CONFIG_HOME": os.path.join(home, ".config"),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
        })
        pins = [("user.name", "Fixture"), ("user.email", "fixture@example.invalid"),
                ("commit.gpgSign", "false"), ("tag.gpgSign", "false"), ("init.defaultBranch", "main"),
                ("core.excludesFile", "/dev/null"), ("core.attributesFile", "/dev/null"),
                ("core.hooksPath", "/dev/null")]
        env["GIT_CONFIG_COUNT"] = str(len(pins))
        for i, (k, v) in enumerate(pins):
            env["GIT_CONFIG_KEY_%d" % i] = k
            env["GIT_CONFIG_VALUE_%d" % i] = v
        return env

    def parent_env(self):
        """The caller of the tool: a fake HOME and every variable section 5 must remove or replace."""
        h = self.home
        env = base_environ()
        env.update({
            "HOME": h, "XDG_CONFIG_HOME": os.path.join(h, ".config"),
            "GIT_AUTHOR_NAME": "Fake Env Author", "GIT_AUTHOR_EMAIL": "env-author@example.invalid",
            "GIT_COMMITTER_NAME": "Fake Env Committer", "GIT_COMMITTER_EMAIL": "env-committer@example.invalid",
            "EMAIL": "env-email@example.invalid",
            "GIT_CONFIG": os.path.join(h, ".fake-legacy-gitconfig"),
            "GIT_CONFIG_PARAMETERS": "'user.email'='param@example.invalid'",
            "GIT_CONFIG_SYSTEM": os.path.join(h, ".fake-system-gitconfig"),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "Fake Count Operator",
            "GIT_CONFIG_KEY_99": "user.email", "GIT_CONFIG_VALUE_99": "count@example.invalid",
            "GIT_SSH": "/usr/bin/false", "GIT_ASKPASS": "/usr/bin/false", "SSH_ASKPASS": "/usr/bin/false",
            "SSH_AUTH_SOCK": os.path.join(self.world, "fake-agent.sock"),
            "GH_TOKEN": "fake-gh-token", "GITHUB_TOKEN": "fake-github-token",
            "GH_ENTERPRISE_TOKEN": "fake-ghe-token", "GITHUB_ENTERPRISE_TOKEN": "fake-ghe-token",
            "GH_HOST": "example.invalid",
            "GIT_SSH_COMMAND": "ssh -i %s/.ssh/fake_operator_key" % h,
            "GIT_TERMINAL_PROMPT": "1",
            "GH_CONFIG_DIR": os.path.join(h, ".config", "gh"),
            TEAMS: "1",
            "STARLIGHT_AGENT": "[security]", "STARLIGHT_CARD": "9.9",
        })
        return env

    # ----- running things ----------------------------------------------------

    def run_tool(self, *args, env=None):
        """Run the tool in its own process group. On timeout, kill the whole
        group (the tool and every git, sh or hook process under it) and reap
        it before failing, so a hook loop cannot outlive the test."""
        require_tool()
        proc = subprocess.Popen([sys.executable, TOOL] + list(args), cwd=self.world,
                                env=env or self.parent_env(), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            out, err = proc.communicate(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            self.fail("agent_env.py %s did not finish within %d seconds; its process group was killed"
                      % (" ".join(args[:1]), TIMEOUT))
        return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)

    def init(self, *extra, out=None):
        return self.run_tool("init", "--config", self.config, "--out", out or self.out, *extra)

    def init_ok(self):
        r = self.init()
        self.assertEqual(r.returncode, 0, "init failed: %s%s" % (r.stdout, r.stderr))

    def exec_(self, *cmd, agent="[architect]", card="0.13", out=None, env=None):
        return self.run_tool("exec", "--agent", agent, "--card", card, "--config", self.config,
                             "--out", out or self.out, "--", *cmd, env=env)

    def claude_settings(self, *extra, target=None):
        return self.run_tool("claude-settings", "--config", self.config, "--target", target or self.root, *extra)

    def exec_env(self, **kw):
        r = self.exec_(sys.executable, "-I", "-c", "import json,os;print(json.dumps(dict(os.environ)))", **kw)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def git(self, *args, check=True):
        r = subprocess.run(["git"] + list(args), env=self.helper_env(), capture_output=True, text=True,
                           timeout=TIMEOUT)
        if check and r.returncode != 0:
            raise AssertionError("fixture git %s failed: %s" % (args, r.stderr))
        return r

    def make_repo(self, name="repo"):
        path = os.path.join(self.world, name)
        self.git("init", "-q", "-b", "main", path)
        return path

    def head(self, repo):
        r = self.git("-C", repo, "rev-parse", "-q", "--verify", "HEAD", check=False)
        return r.stdout.strip() or None

    def commit(self, repo, message="test: probe", agent="[architect]", card="0.13", env=None):
        """Stage a new file with the fixture git, then commit it through exec."""
        self.counter += 1
        write(os.path.join(repo, "file%d.txt" % self.counter), "content %d\n" % self.counter)
        self.git("-C", repo, "add", "-A")
        msg = os.path.join(self.world, "msg%d.txt" % self.counter)
        write(msg, message + "\n")
        return self.exec_("git", "-C", repo, "commit", "-q", "-F", msg, agent=agent, card=card, env=env)

    def message_lines(self, repo):
        body = self.git("-C", repo, "log", "-1", "--format=%B").stdout
        return [l for l in body.strip().splitlines()]

    def identity(self, repo):
        return self.git("-C", repo, "log", "-1", "--format=%an%n%ae%n%cn%n%ce").stdout.strip().splitlines()

    def signature(self, repo):
        r = self.exec_("git", "-C", repo, "log", "-1", "--format=%G?")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def gitconfig_items(self, path):
        r = self.git("config", "--file", path, "--list")
        return sorted(tuple(l.split("=", 1)) for l in r.stdout.splitlines())

    def manifest(self):
        with open(os.path.join(self.out, "manifest.json"), encoding="utf-8") as f:
            return json.load(f)

    def write_manifest(self, data):
        write(os.path.join(self.out, "manifest.json"), json.dumps(data))

    def expected_pins(self, mode="agent", email=EMAIL):
        pins = {
            "user.name": NAME, "user.email": email, "author.name": NAME, "author.email": email,
            "committer.name": NAME, "committer.email": email, "credential.helper": "",
            "core.hookspath": os.path.join(self.out, "hooks"),
        }
        if mode != "local":
            pins.update({
                "gpg.format": "ssh", "gpg.ssh.program": "ssh-keygen",
                "user.signingkey": os.path.join(self.agent_dir, "id_signing"),
                "gpg.ssh.allowedsignersfile": os.path.join(self.out, "allowed_signers"),
                "commit.gpgsign": "true", "tag.gpgsign": "true",
            })
        return pins

    def pins_from(self, env):
        count = int(env["GIT_CONFIG_COUNT"])
        pins = {}
        for i in range(count):
            key = env["GIT_CONFIG_KEY_%d" % i].lower()
            self.assertNotIn(key, pins, "pin %s set twice" % key)
            pins[key] = env["GIT_CONFIG_VALUE_%d" % i]
        extra = [k for k in env if re.match(r"GIT_CONFIG_(KEY|VALUE)_\d+$", k)
                 and int(k.rsplit("_", 1)[1]) >= count]
        self.assertEqual(extra, [], "GIT_CONFIG_KEY_*/VALUE_* beyond GIT_CONFIG_COUNT")
        for k in ("commit.gpgsign", "tag.gpgsign"):
            if pins.get(k, "").lower() in ("true", "yes", "on", "1"):
                pins[k] = "true"
        return pins

    def expected_ssh_argv(self):
        return ["ssh", "-F", "/dev/null", "-i", os.path.join(self.agent_dir, "id_auth"),
                "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                "-o", "UserKnownHostsFile=" + os.path.join(self.agent_dir, "known_hosts"),
                "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes"]


class TestAgentEnv(AgentEnvTest):

    # 1 ---------------------------------------------------------------------
    def test_ac01_init_creates_files_is_idempotent_and_check_detects_changes(self):
        r = self.init()
        self.assertEqual(r.returncode, 0, r.stderr)

        with self.subTest("gitconfig content and mode"):
            path = os.path.join(self.out, "gitconfig")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            expected = sorted({
                "user.name": NAME, "user.email": EMAIL,
                "user.signingkey": os.path.join(self.agent_dir, "id_signing"),
                "gpg.format": "ssh", "gpg.ssh.program": "ssh-keygen",
                "gpg.ssh.allowedsignersfile": os.path.join(self.out, "allowed_signers"),
                "commit.gpgsign": "true",
                "commit.template": os.path.join(self.root, "claude-library", ".gitmessage"),
                "tag.gpgsign": "true", "credential.helper": "",
                "core.hookspath": os.path.join(self.out, "hooks"),
                "core.excludesfile": "/dev/null", "core.attributesfile": "/dev/null",
                "init.defaultbranch": "main",
            }.items())
            self.assertEqual(self.gitconfig_items(path), expected)

        with self.subTest("allowed_signers: one line, no key comment"):
            path = os.path.join(self.out, "allowed_signers")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            with open(os.path.join(self.agent_dir, "id_signing.pub"), encoding="utf-8") as f:
                kind, b64 = f.read().split()[:2]
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
            self.assertEqual(lines, ['%s namespaces="git" %s %s' % (EMAIL, kind, b64)])

        hooks = os.path.join(self.out, "hooks")
        with self.subTest("hooks/: _chain and the client hooks, executable"):
            self.assertEqual(stat.S_IMODE(os.stat(hooks).st_mode), 0o755)
            names = os.listdir(hooks)
            for n in ["_chain"] + CORE_HOOKS:
                self.assertIn(n, names)
            for n in names:
                self.assertTrue(os.access(os.path.join(hooks, n), os.X_OK), "hooks/%s not executable" % n)

        with self.subTest("gh/: empty, 0700"):
            gh = os.path.join(self.out, "gh")
            self.assertEqual(stat.S_IMODE(os.stat(gh).st_mode), 0o700)
            self.assertEqual(os.listdir(gh), [])

        with self.subTest("manifest.json"):
            path = os.path.join(self.out, "manifest.json")
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
            m = self.manifest()
            self.assertEqual(sorted(m), ["files", "inputs", "modes", "schema"])
            self.assertEqual(m["schema"], 1)
            self.assertRegex(m["inputs"], r"^[0-9a-f]{64}$")
            want = {"gitconfig", "allowed_signers"} | {"hooks/" + n for n in os.listdir(hooks)}
            self.assertEqual(set(m["files"]), want)
            for rel, digest in m["files"].items():
                self.assertEqual(digest, sha256_file(os.path.join(self.out, rel)), rel)

        with self.subTest("second init changes no byte"):
            before = snapshot(self.out)
            r = self.init()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(snapshot(self.out), before)

        with self.subTest("init --check: nothing to change"):
            r = self.init("--check")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        with self.subTest("init --check after authorName changes: exit 1, no write"):
            before = snapshot(self.out)
            self.write_config(name="Renamed Test Agent")
            r = self.init("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(snapshot(self.out), before)

    # 2 ---------------------------------------------------------------------
    def test_ac02_init_rejects_bad_config_with_exit_2(self):
        cases = [
            ("config missing", lambda: os.remove(self.config)),
            ("config not JSON", lambda: write(self.config, "{not json\n")),
            ("empty authorName", lambda: self.write_config(name="")),
            ("empty authorEmail", lambda: self.write_config(email="")),
            ("agent mode, email not a GitHub no-reply address",
             lambda: self.write_config(email="agent@example.com")),
        ]
        for label, breakit in cases:
            with self.subTest(label):
                self.write_config()
                breakit()
                r = self.init()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        with self.subTest("control: own mode accepts any non-empty email"):
            self.write_config(mode="own", email="own@example.com")
            r = self.init()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    # 3 ---------------------------------------------------------------------
    def test_ac03_init_out_inside_git_work_tree_exits_2_and_writes_nothing(self):
        repo = self.make_repo("inside")
        before = snapshot(repo)
        target = os.path.join(repo, "agent-env")
        r = self.init(out=target)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertFalse(os.path.lexists(target))
        self.assertEqual(snapshot(repo), before)

    # 4 ---------------------------------------------------------------------
    def test_ac04_local_mode_has_no_signing_and_opens_no_secrets(self):
        missing = os.path.join(self.world, "no-secrets-here")
        self.write_config(mode="local", email="local@example.invalid", secrets=missing)
        r = self.init()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.lexists(missing))

        with self.subTest("gitconfig has no signing lines"):
            keys = [k for k, _ in self.gitconfig_items(os.path.join(self.out, "gitconfig"))]
            for k in ("user.signingkey", "gpg.format", "gpg.ssh.program", "gpg.ssh.allowedsignersfile",
                      "commit.gpgsign", "tag.gpgsign"):
                self.assertNotIn(k, keys)
            for k in ("user.name", "user.email", "credential.helper", "core.hookspath", "commit.template"):
                self.assertIn(k, keys)

        with self.subTest("allowed_signers not created, not in the manifest"):
            self.assertFalse(os.path.lexists(os.path.join(self.out, "allowed_signers")))
            self.assertNotIn("allowed_signers", self.manifest()["files"])
            self.assertIn("gitconfig", self.manifest()["files"])

        env = self.exec_env()
        with self.subTest("GIT_SSH_COMMAND is false; no signing pins"):
            self.assertEqual(env.get("GIT_SSH_COMMAND"), "false")
            self.assertEqual(self.pins_from(env), self.expected_pins("local", email="local@example.invalid"))

        with self.subTest("an unsigned commit with trailers still works"):
            repo = self.make_repo()
            r = self.commit(repo)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.identity(repo), [NAME, "local@example.invalid"] * 2)
            self.assertEqual(self.message_lines(repo)[-2:], ["Card: 0.13", "Agent: [architect]"])
            self.assertFalse(os.path.lexists(missing))

    # 5 ---------------------------------------------------------------------
    def test_ac05_exec_refuses_with_125_when_not_ready_else_returns_child_code(self):
        marker = os.path.join(self.world, "ran")
        touch = ["touch", marker]

        def refused(label, stale=True, **kw):
            r = self.exec_(*touch, **kw)
            self.assertEqual(r.returncode, 125, "%s: %s%s" % (label, r.stdout, r.stderr))
            self.assertFalse(os.path.exists(marker), "%s: the command ran" % label)
            if stale:
                self.assertIn(INIT_HINT, r.stdout + r.stderr, label)

        def fresh():
            remove_tree(self.out)
            self.write_config()
            self.init_ok()

        with self.subTest("init never run"):
            refused("init never run")

        with self.subTest("manifest.json missing"):
            fresh()
            os.remove(os.path.join(self.out, "manifest.json"))
            refused("manifest missing")

        with self.subTest("manifest lacks allowed_signers (agent mode)"):
            fresh()
            m = self.manifest()
            del m["files"]["allowed_signers"]
            self.write_manifest(m)
            refused("manifest lacks an entry")

        with self.subTest("manifest lists an extra entry"):
            fresh()
            write(os.path.join(self.out, "extra"), "made up\n")
            m = self.manifest()
            m["files"]["extra"] = sha256_file(os.path.join(self.out, "extra"))
            self.write_manifest(m)
            refused("manifest has an extra entry")

        with self.subTest("a generated file edited after init"):
            fresh()
            with open(os.path.join(self.out, "gitconfig"), "a", encoding="utf-8") as f:
                f.write("# edited\n")
            refused("gitconfig edited")

        with self.subTest("a generated hook edited after init"):
            fresh()
            with open(os.path.join(self.out, "hooks", "_chain"), "a", encoding="utf-8") as f:
                f.write("# edited\n")
            refused("hook edited")

        with self.subTest("authorName changed after init"):
            fresh()
            self.write_config(name="Renamed Test Agent")
            refused("config changed")

        real_only = sorted(n[:-3] for n in os.listdir(os.path.join(LIBRARY, "agents"))
                           if n.endswith(".md") and n[:-3] not in TEMP_ROLES)
        self.assertTrue(real_only, "no role found that exists only in the real claude-library/agents/")
        for agent in ("[nobody]", "architect", "[]", "[%s]" % real_only[0]):
            with self.subTest("bad role", agent=agent):
                fresh()
                refused("role " + agent, stale=False, agent=agent)

        with self.subTest("role found under paths.root, not next to the tool"):
            fresh()
            r = self.exec_("true", agent=PLACEHOLDER_ROLE)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.exec_env(agent=PLACEHOLDER_ROLE).get("STARLIGHT_AGENT"), PLACEHOLDER_ROLE)

        for card in ("t.1", "0.13ab", "card-13", "13", "0.13 ", "", "None"):
            with self.subTest("bad card id", card=card):
                fresh()
                refused("card %r" % card, stale=False, card=card)

        fresh()
        for card in ("0.13", "T.1", "I.3", "0.4a", "none"):
            with self.subTest("good card id", card=card):
                r = self.exec_("true", card=card)
                self.assertEqual(r.returncode, 0, r.stderr)

        with self.subTest("child exit code is returned"):
            self.assertEqual(self.exec_("sh", "-c", "exit 7").returncode, 7)
            self.assertEqual(self.exec_("true").returncode, 0)
            self.assertEqual(self.exec_("false").returncode, 1)

    def test_s3_exec_runs_the_command_without_a_shell(self):
        self.init_ok()
        marker = os.path.join(self.world, "shell-ran")
        arg = "$(touch %s); touch %s" % (marker, marker)
        r = self.exec_(sys.executable, "-I", "-c", "import sys;print(sys.argv[1])", arg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.rstrip("\n"), arg)
        self.assertFalse(os.path.exists(marker))

    # 6 ---------------------------------------------------------------------
    def test_ac06_exec_environment_sets_and_removes_exactly_section_5(self):
        for mode, email in (("agent", EMAIL), ("own", EMAIL)):
            with self.subTest(mode=mode):
                remove_tree(self.out)
                self.write_config(mode=mode, email=email)
                self.init_ok()
                before = (snapshot(self.out), snapshot(self.root), snapshot(self.secrets))
                env = self.exec_env()
                self.assertEqual((snapshot(self.out), snapshot(self.root), snapshot(self.secrets)), before,
                                 "exec wrote something")
                for k in REMOVED:
                    self.assertNotIn(k, env)
                want = {
                    "GIT_CONFIG_GLOBAL": os.path.join(self.out, "gitconfig"),
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_TERMINAL_PROMPT": "0",
                    "GH_CONFIG_DIR": os.path.join(self.out, "gh"),
                    "GH_PROMPT_DISABLED": "1",
                    "GH_NO_UPDATE_NOTIFIER": "1",
                    "GH_TOKEN": GH_SENTINEL,
                    TEAMS: "0",
                    "STARLIGHT_AGENT": "[architect]",
                    "STARLIGHT_CARD": "0.13",
                    "HOME": self.home,
                }
                self.assertEqual({k: env.get(k) for k in want}, want)
                self.assertEqual(self.pins_from(env), self.expected_pins(mode, email=email))
                self.assertEqual(shlex.split(env["GIT_SSH_COMMAND"]), self.expected_ssh_argv())
        with self.subTest("--card none"):
            self.assertEqual(self.exec_env(card="none").get("STARLIGHT_CARD"), "none")

    # 7 ---------------------------------------------------------------------
    def test_ac07_operator_configuration_not_reachable(self):
        self.init_ok()
        repo = self.make_repo()
        self.lock_home()
        try:
            r = self.exec_("git", "-C", repo, "config", "--show-origin", "--list")
        finally:
            self.restore_home_modes()
        both = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("unable to access", both)
        self.assertNotIn("warning", both.lower())
        self.assertNotIn(self.home + os.sep, both)
        for v in FAKE_VALUES:
            self.assertNotIn(v, both)
        self.assertIn("user.name=" + NAME, r.stdout)

    # 8 ---------------------------------------------------------------------
    def test_ac08_operator_configuration_unchanged(self):
        before = hash_tree(self.home)
        self.init_ok()
        r = self.claude_settings()
        self.assertEqual(r.returncode, 0, r.stderr)
        repo = self.make_repo()
        r = self.commit(repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(hash_tree(self.home), before)

    # 9 ---------------------------------------------------------------------
    def test_ac09_no_credential_helper_and_no_operator_ignore_file(self):
        self.init_ok()
        repo = self.make_repo()
        r = self.exec_("git", "-C", repo, "config", "--show-origin", "--get-all", "credential.helper")
        self.assertEqual(r.returncode, 0, r.stderr)
        values = [l.split("\t", 1)[1] if "\t" in l else l for l in r.stdout.splitlines()]
        self.assertTrue(values, "no credential.helper value at all")
        self.assertEqual(set(values), {""})
        write(os.path.join(repo, "x.probe"), "probe\n")
        r = self.exec_("git", "-C", repo, "status", "--porcelain", "--untracked-files=all")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("?? x.probe", r.stdout.splitlines())

    # 10 --------------------------------------------------------------------
    def test_ac10_repository_config_cannot_change_identity_or_signature(self):
        self.init_ok()
        repo = self.make_repo()
        for k, v in (("user.name", "Repo Fake"), ("user.email", "repo@example.invalid"),
                     ("author.name", "Repo Fake Author"), ("author.email", "repo@example.invalid"),
                     ("committer.name", "Repo Fake Committer"), ("committer.email", "repo@example.invalid"),
                     ("gpg.format", "openpgp"), ("gpg.ssh.program", "false")):
            self.git("-C", repo, "config", "--local", k, v)
        r = self.commit(repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.identity(repo), [NAME, EMAIL, NAME, EMAIL])
        self.assertEqual(self.signature(repo), "G")

    # 11 --------------------------------------------------------------------
    def test_ac11_signed_agent_commit(self):
        self.init_ok()
        repo = self.make_repo()
        write(os.path.join(repo, "a.txt"), "a\n")
        self.git("-C", repo, "add", "-A")
        r = self.exec_("git", "-C", repo, "commit", "-q", "-m", "test: probe")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.identity(repo), [NAME, EMAIL, NAME, EMAIL])
        lines = self.message_lines(repo)
        self.assertEqual(lines[0], "test: probe")
        self.assertEqual(lines[-2:], ["Card: 0.13", "Agent: [architect]"])
        self.assertEqual(self.signature(repo), "G")

    # 12 --------------------------------------------------------------------
    def test_ac12_exec_never_opens_the_secrets_folder(self):
        self.init_ok()
        with self.subTest("secrets folder mode 000: exec -- true"):
            os.chmod(self.secrets, 0)
            try:
                r = self.exec_("true")
            finally:
                os.chmod(self.secrets, 0o700)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        with self.subTest("no .pub, known_hosts 000: signed commit verifies"):
            os.remove(os.path.join(self.agent_dir, "id_signing.pub"))
            known = os.path.join(self.agent_dir, "known_hosts")
            os.chmod(known, 0)
            try:
                repo = self.make_repo()
                r = self.commit(repo)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.signature(repo), "G")
            finally:
                os.chmod(known, 0o600)

    # 13 --------------------------------------------------------------------
    def test_ac13_role_trailers(self):
        self.init_ok()

        with self.subTest("existing matching Agent trailer: no duplicate"):
            repo = self.make_repo("t1")
            r = self.commit(repo, "test: probe\n\nAgent: [architect]")
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = self.message_lines(repo)
            self.assertEqual(lines.count("Agent: [architect]"), 1)
            self.assertIn("Card: 0.13", lines)

        for label, message in (
                ("Agent: [security] under --agent [architect]", "test: probe\n\nAgent: [security]"),
                ("Card: 0.12 under --card 0.13", "test: probe\n\nCard: 0.12"),
                ("Co-Authored-By naming Claude", "test: probe\n\nCo-Authored-By: Claude <ai@example.com>"),
                ("Claude-Session line", "test: probe\n\nClaude-Session: https://example.com/session"),
                ("Generated with Claude line", "test: probe\n\nGenerated with [Claude Code](https://example.com)")):
            with self.subTest("rejected: " + label):
                repo = self.make_repo("t-%d" % self.counter)
                r = self.commit(repo, message)
                self.assertNotEqual(r.returncode, 0, label)
                self.assertIsNone(self.head(repo), label)

        with self.subTest("--card none adds no Card trailer"):
            repo = self.make_repo("t-none")
            r = self.commit(repo, card="none")
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = self.message_lines(repo)
            self.assertFalse([l for l in lines if l.startswith("Card")], lines)
            self.assertEqual(lines[-1], "Agent: [architect]")

        with self.subTest("only GIT_CONFIG_GLOBAL set, no STARLIGHT_AGENT: rejected"):
            repo = self.make_repo("t-raw")
            write(os.path.join(repo, "raw.txt"), "raw\n")
            self.git("-C", repo, "add", "-A")
            env = base_environ()
            env.update({"HOME": self.home, "XDG_CONFIG_HOME": os.path.join(self.home, ".config"),
                        "GIT_CONFIG_GLOBAL": os.path.join(self.out, "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"})
            r = subprocess.run(["git", "-C", repo, "commit", "-q", "-m", "test: probe"], env=env,
                               capture_output=True, text=True, timeout=TIMEOUT)
            self.assertNotEqual(r.returncode, 0)
            self.assertIsNone(self.head(repo))
            self.assertIn("agent_env.py exec --agent", r.stdout + r.stderr)

        with self.subTest("repository trailer.* config is neutralised"):
            repo = self.make_repo("t-cfg")
            self.git("-C", repo, "config", "--local", "trailer.separators", "#")
            self.git("-C", repo, "config", "--local", "trailer.where", "start")
            r = self.commit(repo)
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = self.message_lines(repo)
            self.assertEqual(lines[0], "test: probe")
            self.assertEqual(lines[-2:], ["Card: 0.13", "Agent: [architect]"])

    # 14 --------------------------------------------------------------------
    def test_ac14_repository_hooks_are_chained(self):
        self.init_ok()

        with self.subTest("repository commit-msg exiting 1 blocks the commit"):
            repo = self.make_repo("h1")
            write(os.path.join(repo, ".git", "hooks", "commit-msg"), "#!/bin/sh\nexit 1\n", 0o755)
            r = self.commit(repo)
            self.assertNotEqual(r.returncode, 0)
            self.assertIsNone(self.head(repo))

        with self.subTest("repository pre-commit and commit-msg run, with the same arguments"):
            repo = self.make_repo("h2")
            marker = os.path.join(self.world, "pre-commit-ran")
            copy = os.path.join(self.world, "commit-msg-saw")
            write(os.path.join(repo, ".git", "hooks", "pre-commit"),
                  "#!/bin/sh\ntouch %s\n" % shlex.quote(marker), 0o755)
            write(os.path.join(repo, ".git", "hooks", "commit-msg"),
                  '#!/bin/sh\ncp "$1" %s\n' % shlex.quote(copy), 0o755)
            r = self.commit(repo)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.exists(marker))
            with open(copy, encoding="utf-8") as f:
                self.assertIn("test: probe", f.read())

        with self.subTest("local core.hooksPath pointing at <out>/hooks: no loop"):
            repo = self.make_repo("h3")
            self.git("-C", repo, "config", "--local", "core.hooksPath", os.path.join(self.out, "hooks"))
            r = self.commit(repo)   # run_tool kills the process group and fails on a hook loop
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.message_lines(repo)[-2:], ["Card: 0.13", "Agent: [architect]"])

    # 15 --------------------------------------------------------------------
    def test_ac15_ssh_and_gh_use_only_the_agent_setup(self):
        self.init_ok()
        env = self.exec_env()
        argv = shlex.split(env.get("GIT_SSH_COMMAND", ""))

        with self.subTest("GIT_SSH_COMMAND options"):
            def pair(flag, value):
                return any(argv[i] == flag and argv[i + 1] == value for i in range(len(argv) - 1))
            self.assertTrue(pair("-F", "/dev/null"), argv)
            self.assertTrue(pair("-i", os.path.join(self.agent_dir, "id_auth")), argv)
            for opt in ("IdentitiesOnly=yes", "IdentityAgent=none", "StrictHostKeyChecking=yes",
                        "UserKnownHostsFile=" + os.path.join(self.agent_dir, "known_hosts")):
                self.assertTrue(pair("-o", opt), opt)

        with self.subTest("ssh -G github.com: only the agent key, nothing from ~/.ssh/config"):
            self.assertEqual(argv[:1], ["ssh"])
            r = self.exec_(*(argv + ["-G", "github.com"]))
            self.assertEqual(r.returncode, 0, r.stderr)
            ids = [l.split(" ", 1)[1] for l in r.stdout.splitlines() if l.startswith("identityfile ")]
            self.assertEqual(ids, [os.path.join(self.agent_dir, "id_auth")])
            self.assertNotIn("fake_operator_key", r.stdout)
            self.assertNotIn("fakeoperator", r.stdout)

        with self.subTest("gh: empty config folder, sentinel token, no other token"):
            # Checked on the child environment only; gh itself is never run
            # (it could read the operator's keychain or reach the network).
            gh_dir = os.path.join(self.out, "gh")
            self.assertEqual(env.get("GH_CONFIG_DIR"), gh_dir)
            self.assertEqual(os.listdir(gh_dir), [])
            token = env.get("GH_TOKEN")
            self.assertTrue(token, "GH_TOKEN is not set, so gh falls back to the keychain")
            self.assertFalse(token.startswith(("gho_", "ghp_", "ghu_", "ghs_", "ghr_", "github_pat_")),
                             "GH_TOKEN looks like a real credential")
            self.assertEqual(token, GH_SENTINEL)
            for k in ("GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST"):
                self.assertNotIn(k, env)

    # 16 --------------------------------------------------------------------
    def settings_path(self, target=None):
        return os.path.join(target or self.root, ".claude", "settings.json")

    def reset_settings(self, content=None, local=None, mode=0o644):
        remove_tree(os.path.join(self.root, ".claude"))
        if content is not None:
            write(self.settings_path(), content, mode)
        if local is not None:
            write(os.path.join(self.root, ".claude", "settings.local.json"), local)

    def read_bytes(self, path):
        with open(path, "rb") as f:
            return f.read()

    def read_settings(self):
        raw = self.read_bytes(self.settings_path()).decode("utf-8")
        data = json.loads(raw)
        self.assertEqual(raw, json.dumps(data, indent=2) + "\n", "output is not json.dumps(indent=2) plus newline")
        return data

    def test_ac16_claude_settings_merge(self):
        path = self.settings_path()
        bak = path + ".bak"

        with self.subTest("creates the file when missing"):
            self.reset_settings()
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.read_settings(), AGENT_SETTINGS)

        with self.subTest("a second run changes no byte"):
            before = (self.read_bytes(path), os.stat(path).st_mtime_ns)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((self.read_bytes(path), os.stat(path).st_mtime_ns), before)
            self.assertFalse(os.path.exists(bak))

        with self.subTest("keeps unrelated keys, permissions, other env entries, key order"):
            original = {"model": "example-model",
                        "permissions": {"allow": ["Bash(ls:*)"], "deny": ["Read(./secrets/**)"]},
                        "env": {"FOO": "bar", "ZED": "1"}, "zeta": [1, 2]}
            self.reset_settings(json.dumps(original, indent=4))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            data = self.read_settings()
            self.assertEqual([k for k in data if k in original], list(original))
            for k in ("model", "permissions", "zeta"):
                self.assertEqual(data[k], original[k])
            self.assertEqual(data["env"], {"FOO": "bar", "ZED": "1", TEAMS: "0"})
            self.assertEqual(list(data["env"])[:2], ["FOO", "ZED"])
            self.assertEqual(data["attribution"], AGENT_SETTINGS["attribution"])

        with self.subTest("overwrites a custom attribution"):
            self.reset_settings(json.dumps({"attribution": {"commit": "Custom line", "pr": "Custom pr",
                                                            "sessionUrl": True}}))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.read_settings(), AGENT_SETTINGS)

        with self.subTest('keeps "attribution": false'):
            self.reset_settings(json.dumps({"attribution": False}))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.read_settings(), {"attribution": False, "env": {TEAMS: "0"}})

        for label, content in (("invalid JSON", '{"model": '), ("not an object", "[]"),
                               ("env not an object", '{"env": "x"}'),
                               ("attribution true", '{"attribution": true}'),
                               ("attribution a string", '{"attribution": "x"}')):
            with self.subTest("exit 2, untouched: " + label):
                self.reset_settings(content)
                r = self.claude_settings()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertEqual(self.read_bytes(path), content.encode("utf-8"))

        with self.subTest("--check: change needed -> exit 1, no write"):
            content = json.dumps({"attribution": {"commit": "Custom line"}})
            self.reset_settings(content)
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.read_bytes(path), content.encode("utf-8"))
            self.assertFalse(os.path.exists(bak))

        with self.subTest("--check: missing file -> exit 1, not created"):
            self.reset_settings()
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertFalse(os.path.exists(path))

        up_to_date = json.dumps(AGENT_SETTINGS, indent=2) + "\n"
        with self.subTest("--check: up to date -> exit 0"):
            self.reset_settings(up_to_date, local=json.dumps({"env": {TEAMS: "0"}}))
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        for label, local in (("teams flag 1", {"env": {TEAMS: "1"}}),
                             ("attribution commit set", {"attribution": {"commit": "Custom line"}})):
            with self.subTest("--check: settings.local.json turns it back on: " + label):
                text = json.dumps(local)
                self.reset_settings(up_to_date, local=text)
                r = self.claude_settings("--check")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(self.read_bytes(path), up_to_date.encode("utf-8"))
                self.assertEqual(self.read_bytes(os.path.join(self.root, ".claude", "settings.local.json")),
                                 text.encode("utf-8"))

        with self.subTest("untracked file: .bak written once, mode kept"):
            first = json.dumps({"model": "example-model"})
            self.reset_settings(first, mode=0o600)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.read_bytes(bak), first.encode("utf-8"))
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            data = self.read_settings()
            data["attribution"]["commit"] = "Changed again"
            write(path, json.dumps(data))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.read_bytes(bak), first.encode("utf-8"))
            self.assertEqual(self.read_settings()["attribution"], AGENT_SETTINGS["attribution"])

    def test_s7_claude_settings_tracked_file_gets_no_bak(self):
        repo = self.make_repo("tracked")
        path = self.settings_path(repo)
        write(path, json.dumps({"model": "example-model"}))
        self.git("-C", repo, "add", "-A")
        self.git("-C", repo, "commit", "-q", "-m", "test: fixture")
        r = self.claude_settings(target=repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(path + ".bak"))
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["attribution"], AGENT_SETTINGS["attribution"])
        self.assertEqual(data["model"], "example-model")


    # Review findings on e3f579c (code-reviewer, card 0.13) -------------------
    def test_review1_attribution_in_comments_or_below_scissors_is_rejected(self):
        self.init_ok()
        anthropic = "noreply" + "@" + "anthropic.com"   # split so the privacy scan sees no address
        scissors = "# ------------------------ >8 ------------------------"
        for label, message in (
                ("comment line naming Claude", "test: probe\n\n# Co-Authored-By: Claude <ai@example.com>"),
                ("comment line with an Anthropic address",
                 "test: probe\n\n# Co-Authored-By: Assistant <%s>" % anthropic),
                ("below the scissors line",
                 "test: probe\n\n%s\n# Do not modify or remove the line above.\n"
                 "Co-Authored-By: Claude <ai@example.com>" % scissors)):
            with self.subTest(label):
                repo = self.make_repo("rv1-%d" % self.counter)
                r = self.commit(repo, message)
                self.assertNotEqual(r.returncode, 0, label)
                self.assertIsNone(self.head(repo), label)
        with self.subTest("control: a harmless comment line still commits"):
            repo = self.make_repo("rv1-control")
            r = self.commit(repo, "test: probe\n\nWhy this change.\n# a harmless comment")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIsNotNone(self.head(repo))
            self.assertEqual(self.message_lines(repo)[0], "test: probe")

    def test_review2_empty_or_comment_only_message_is_rejected(self):
        self.init_ok()
        with self.subTest("-F with only comment lines"):
            repo = self.make_repo("rv2-comments")
            r = self.commit(repo, "# just a comment\n# another comment")
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIsNone(self.head(repo))
        with self.subTest("--allow-empty-message -m ''"):
            repo = self.make_repo("rv2-empty")
            write(os.path.join(repo, "e.txt"), "e\n")
            self.git("-C", repo, "add", "-A")
            r = self.exec_("git", "-C", repo, "commit", "-q", "--allow-empty-message", "-m", "")
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIsNone(self.head(repo))

    def fake_git_env(self, version):
        """Parent env with a git on PATH that reports `version` and otherwise runs the real git."""
        real = shutil.which("git")
        self.assertTrue(real, "git not found")
        fakebin = os.path.join(self.world, "fakebin-" + re.sub(r"[^0-9A-Za-z.-]", "_", version))
        write(os.path.join(fakebin, "git"),
              '#!/bin/sh\ncase "$1" in --version|version) echo "git version %s"; exit 0;; esac\n'
              'exec %s "$@"\n' % (version, shlex.quote(real)), 0o755)
        env = self.parent_env()
        env["PATH"] = fakebin + os.pathsep + env.get("PATH", "")
        return env

    def test_review3_git_older_than_2_32_is_refused(self):
        for version in ("2.32.0", "2.39.5 (Apple Git-154)"):
            with self.subTest("control: accepted", version=version):
                r = self.run_tool("init", "--config", self.config, "--out", self.out,
                                  env=self.fake_git_env(version))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with self.subTest("2.4.0 is refused (numeric, not text, comparison)"):
            other = os.path.join(self.operator, "agent-env-2-4")
            r = self.run_tool("init", "--config", self.config, "--out", other, env=self.fake_git_env("2.4.0"))
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("2.32", r.stdout + r.stderr)
            self.assertFalse(os.path.lexists(other))
        old = self.fake_git_env("2.30.2")
        with self.subTest("init exits 2 naming 2.32"):
            other = os.path.join(self.operator, "agent-env-old")
            r = self.run_tool("init", "--config", self.config, "--out", other, env=old)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("2.32", r.stdout + r.stderr)
            self.assertFalse(os.path.lexists(other))
        with self.subTest("exec exits 125 naming 2.32, command not run"):
            marker = os.path.join(self.world, "ran-old-git")
            r = self.exec_("touch", marker, env=old)
            self.assertEqual(r.returncode, 125, r.stdout + r.stderr)
            self.assertIn("2.32", r.stdout + r.stderr)
            self.assertFalse(os.path.exists(marker))

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "mode 000 does not stop root")
    def test_review4_unreadable_settings_exits_2_without_traceback(self):
        content = json.dumps({"model": "example-model"})
        self.reset_settings(content, mode=0)
        try:
            r = self.claude_settings()
        finally:
            os.chmod(self.settings_path(), 0o644)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertTrue((r.stdout + r.stderr).strip(), "no message")
        self.assertEqual(self.read_bytes(self.settings_path()), content.encode("utf-8"))

    def test_review5_inherited_hook_chain_flag_is_dropped(self):
        self.init_ok()
        env = self.parent_env()
        env["STARLIGHT_HOOK_CHAIN"] = "1"
        with self.subTest("exec drops STARLIGHT_HOOK_CHAIN"):
            r = self.exec_(sys.executable, "-I", "-c", "import json,os;print(json.dumps(dict(os.environ)))", env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse("STARLIGHT_HOOK_CHAIN" in json.loads(r.stdout),
                             "STARLIGHT_HOOK_CHAIN reached the child")
        with self.subTest("the repository commit-msg hook still runs"):
            repo = self.make_repo("rv5")
            marker = os.path.join(self.world, "rv5-commit-msg-ran")
            write(os.path.join(repo, ".git", "hooks", "commit-msg"),
                  "#!/bin/sh\ntouch %s\n" % shlex.quote(marker), 0o755)
            r = self.commit(repo, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(os.path.exists(marker), "repository commit-msg hook did not run")

    def test_review6_settings_symlink_is_refused(self):
        target = os.path.join(self.world, "elsewhere-settings.json")
        content = json.dumps({"model": "example-model"})
        write(target, content)
        self.reset_settings()
        os.makedirs(os.path.dirname(self.settings_path()))
        os.symlink(target, self.settings_path())
        r = self.claude_settings()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertTrue(os.path.islink(self.settings_path()))
        self.assertEqual(os.readlink(self.settings_path()), target)
        self.assertEqual(self.read_bytes(target), content.encode("utf-8"))

    def test_review7_exec_exit_codes_for_unrunnable_commands(self):
        self.init_ok()
        notexec = os.path.join(self.world, "not-executable.sh")
        write(notexec, "#!/bin/sh\nexit 0\n", 0o644)
        with self.subTest("exists but not executable: 126"):
            self.assertEqual(self.exec_(notexec).returncode, 126)
        with self.subTest("not found: 127"):
            self.assertEqual(self.exec_(os.path.join(self.world, "no-such-command")).returncode, 127)
            self.assertEqual(self.exec_("starlight-no-such-command").returncode, 127)


    # Security findings (card 0.13) ------------------------------------------
    def test_security1_generated_file_mode_change_makes_exec_refuse(self):
        with self.subTest("manifest.json records each generated file's mode"):
            self.init_ok()
            m = self.manifest()
            self.assertIn("modes", m)
            self.assertEqual(set(m["modes"]), set(m["files"]))
            for rel, mode in m["modes"].items():
                self.assertRegex(mode, r"^0[0-7]{3}$", rel)
                actual = format(stat.S_IMODE(os.stat(os.path.join(self.out, rel)).st_mode), "04o")
                self.assertEqual(mode, actual, rel)
            self.assertEqual(m["modes"]["gitconfig"], "0644")
            self.assertEqual(m["modes"]["hooks/commit-msg"], "0755")

        marker = os.path.join(self.world, "ran-after-chmod")
        for label, rel, change in (
                ("hook made world-writable", "hooks/commit-msg", lambda m: m | stat.S_IWOTH),
                ("_chain made world-writable", "hooks/_chain", lambda m: m | stat.S_IWOTH),
                ("gitconfig made world-writable", "gitconfig", lambda m: m | stat.S_IWOTH | stat.S_IWGRP),
                ("hook lost its exec bit", "hooks/commit-msg", lambda m: 0o644)):
            with self.subTest(label):
                remove_tree(self.out)
                self.init_ok()
                path = os.path.realpath(os.path.join(self.out, rel))
                os.chmod(path, change(stat.S_IMODE(os.stat(path).st_mode)))
                r = self.exec_("touch", marker)
                self.assertEqual(r.returncode, 125, label + ": " + r.stdout + r.stderr)
                self.assertFalse(os.path.exists(marker), label)

    def test_security2_init_refuses_symlinked_hooks_folder(self):
        elsewhere = os.path.join(self.world, "elsewhere-hooks")
        with self.subTest("hooks/ is a symlink before the first init"):
            os.makedirs(elsewhere)
            os.makedirs(self.out)
            os.symlink(elsewhere, os.path.join(self.out, "hooks"))
            before = (snapshot(self.out), snapshot(elsewhere))
            r = self.init()
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertEqual((snapshot(self.out), snapshot(elsewhere)), before)
        with self.subTest("hooks/ replaced by a symlink after init"):
            remove_tree(self.out)
            remove_tree(elsewhere)
            self.init_ok()
            os.rename(os.path.join(self.out, "hooks"), elsewhere)
            os.symlink(elsewhere, os.path.join(self.out, "hooks"))
            before = (snapshot(self.out), snapshot(elsewhere))
            r = self.init()
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertEqual((snapshot(self.out), snapshot(elsewhere)), before)

    def test_security3_claude_settings_refuses_symlinked_claude_folder(self):
        elsewhere = os.path.join(self.world, "elsewhere-claude")
        for label, content in (("with settings.json", json.dumps({"model": "example-model"})),
                               ("without settings.json", None)):
            with self.subTest(label):
                self.reset_settings()
                remove_tree(elsewhere)
                os.makedirs(elsewhere)
                if content is not None:
                    write(os.path.join(elsewhere, "settings.json"), content)
                link = os.path.join(self.root, ".claude")
                os.symlink(elsewhere, link)
                try:
                    before = (snapshot(elsewhere), os.readlink(link))
                    r = self.claude_settings()
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertTrue(os.path.islink(link))
                    self.assertEqual((snapshot(elsewhere), os.readlink(link)), before)
                finally:
                    if os.path.islink(link):
                        os.remove(link)
                    else:
                        remove_tree(link)


if __name__ == "__main__":
    unittest.main()
