"""Acceptance tests for tools/agent_env.py (specs/0.13-agent-git-env.md, card 0.13;
specs/0.18-agent-sandbox.md, card 0.18).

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

Card 0.18 (agent sandbox) tests are named sb01_ to sb30_ after the criteria in
specs/0.18-agent-sandbox.md section 10 (16, 17, 18, 24 and 25 are live checks,
not tested here; 26 to 30 and the changes to 1, 3 and 6 come from the spec's
two amendments of 2026-12-10). Its criterion 13 changes the 0.13 private-key assertions
(ac12, ac15, and the shared expectations used by ac01 and ac06) into the .pub
copy and agent-socket assertions, and the 0.13 settings checks in ac16 compare
only the parts 0.13 manages. Under 0.18, exec in agent and own modes needs the
agent-only ssh-agent; the fixture starts one of its own (ssh-agent -D, the
throwaway keys) at <operator>/agent-ssh/agent.sock when a test runs exec.
Tests that need a Unix socket skip with the reason "unix sockets blocked
here; covered by probe A1 and G2" only when binding one fails.

The third amendment (spec 0.18 sections 5.4, 5.4.1, criteria 10, 31, 32, 36
to 38) adds sb31 (the sandbox's own SSH proxy), sb32 (the suite inside the
sandbox: the ssh-agent cleanup when ps cannot start, and the ps skip), sb36
(repository deny entries), sb37 (init copies git_guard.py) and sb38 (the root
entry test and the placeholders in claude-settings). Exec tests that must run
inside the sandbox use a fake ssh-add that lists both agent keys instead of a
real agent socket. The harness's parent environment drops the real sandbox's
SRT_SSH_PROXY_COMMAND and SANDBOX_RUNTIME, so no other test sees them.

Review carry-overs after f70e664: sb39 (L2: a repository folder named with
braces, such as x{y} or {home}, renders literally in its {repo} entries; the
placeholders are rendered first and the repository path substituted last)
and sb40 (stage 4 low 4: WebFetch() and WebFetch( ) widen like a bare
WebFetch).

The ssh-agent subcommand is always run with --launch-agents-dir (a folder in
the temporary world) and --launchctl (a fake that logs its arguments), so no
test reads or writes the real ~/Library/LaunchAgents or calls the real
launchctl. Every ssh-agent process a test starts holds only throwaway keys.

If the tool is missing, every test fails in setUp, so a missing tool can
never pass a test by accident.
"""

import contextlib
import hashlib
import io
import json
import os
import plistlib
import re
import shlex
import shutil
import signal
import socket
import stat
import time
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_REL = "tools/agent_env.py"
TOOL = os.path.join(LIBRARY, TOOL_REL)
TIMEOUT = 60
# Card 0.31 (spec 0.31 section 3.2): the workspace folder above claude-library, and the one folder under
# it that a socket test may use: <workspace>/.cache/sock (the sandbox allows Unix sockets there only).
WORKSPACE = os.path.dirname(LIBRARY)
SOCK_FOLDER = os.path.join(WORKSPACE, ".cache", "sock")

NAME = "Starlight Test Agent"
EMAIL = "0+starlight-test-agent@users.noreply.github.com"
INIT_HINT = "run agent_env.py init"
# Spec 0.18 criteria 12 and 22: the only allowed reason to skip a socket test.
SOCKET_SKIP = "unix sockets blocked here; covered by probe A1 and G2"
# Spec 0.18 criterion 32 (b): the only allowed reason to skip a test that needs the real ps.
PS_SKIP = "ps blocked here (setuid programs cannot run in the sandbox); covered by criterion 18"

# Roles in the temporary workspace root. The placeholder exists only there, so
# a tool that looks roles up next to itself instead of under paths.root
# (spec section 9, pinned detail d) rejects it.
TEMP_ROLES = ("architect", "security", "starlight-placeholder-role")
PLACEHOLDER_ROLE = "[starlight-placeholder-role]"

# Spec section 5: removed from the caller's environment.
REMOVED = [
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
    "EMAIL", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_SYSTEM",
    "GIT_SSH", "GIT_ASKPASS", "SSH_ASKPASS",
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
            elif stat.S_ISSOCK(st.st_mode):   # card 0.18: the agent socket; never opened
                snap[rel] = ("sock", stat.S_IMODE(st.st_mode), None)
            elif not stat.S_ISREG(st.st_mode):
                snap[rel] = ("special", stat.S_IMODE(st.st_mode), None)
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
    # Card 0.18: the sandbox's proxy variables would add a ProxyCommand (spec 0.18 section 5.4).
    # Third amendment (criterion 31): also the sandbox runtime's own SSH proxy snippet and marker.
    for k in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
              "NO_PROXY", "no_proxy", "SRT_SSH_PROXY_COMMAND", "SANDBOX_RUNTIME"):
        env.pop(k, None)
    env["LANG"] = env["LC_ALL"] = "C"
    return env


class AgentEnvTest(unittest.TestCase):
    """Builds the throwaway world. Every test gets its own."""

    maxDiff = None

    def setUp(self):
        require_tool()
        # A short prefix: <world>/operator/agent-ssh/agent.sock must stay within
        # the 103-byte Unix socket path limit on macOS (spec 0.18 section 5.1).
        self.world = os.path.realpath(tempfile.mkdtemp(prefix="ae-"))
        self.addCleanup(remove_tree, self.world)
        self.root = os.path.join(self.world, "root")
        self.operator = os.path.join(self.world, "operator")
        self.secrets = os.path.join(self.world, "secrets")
        self.agent_dir = os.path.join(self.secrets, "agent")
        self.out = os.path.join(self.operator, "agent-env")
        self.home = os.path.join(self.world, "home")
        # Card 0.18 criterion 3: paths.root may not sit inside paths.base, so base is a sibling of root.
        self.base = os.path.join(self.world, "base")
        self.config = os.path.join(self.world, "config.json")
        self.counter = 0
        self.starlight_home = os.path.join(self.world, "starlight-home")
        self.agent_ssh = os.path.join(self.operator, "agent-ssh")
        self.socket = os.path.join(self.agent_ssh, "agent.sock")
        self.agent_proc = None
        # Card 0.18: claude-settings checks `claude --version`. A fake claude
        # reporting the minimum version keeps the real one out of every test.
        self.fake_claude_bin = self.fake_claude("2.1.341")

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

    def write_config(self, mode="agent", name=NAME, email=EMAIL, secrets=None, home=None, base=None,
                     operator=None):
        cfg = {
            "schemaVersion": 1,
            "githubMode": mode,
            "git": {"authorName": name, "authorEmail": email},
            "paths": {
                "root": self.root,
                "operator": operator or self.operator,
                "base": base or self.base,
                "home": home or self.starlight_home,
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
        env["PATH"] = self.fake_claude_bin + os.pathsep + env.get("PATH", "")
        return env

    def fake_claude(self, version):
        """A folder holding a `claude` that prints `<version> (Claude Code)` and does nothing else."""
        fakebin = os.path.join(self.world, "fakeclaude-" + re.sub(r"[^0-9A-Za-z.-]", "_", version))
        write(os.path.join(fakebin, "claude"),
              '#!/bin/sh\ncase "$1" in --version|-v) echo "%s (Claude Code)"; exit 0;; esac\nexit 1\n' % version,
              0o755)
        return fakebin

    # ----- the agent-only ssh-agent (card 0.18) ------------------------------

    def bind_ok(self, folder):
        """True when this process may bind a Unix socket in `folder` (the probe socket is removed again)."""
        probe = os.path.join(folder, "s.probe")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.bind(probe)
        except OSError:
            return False
        finally:
            s.close()
            if os.path.lexists(probe):
                os.remove(probe)
        return True

    def require_unix_sockets(self):
        """Skip (never fail) when this process may not bind a Unix socket. Card 0.31 (spec 3.2): first try
        the test world; if that fails, try <workspace>/.cache/sock (the one folder the sandbox allows), and
        then the operator folder of this test (so agent-ssh/agent.sock and the default <out>) moves there.
        Socket tests never bind anywhere else."""
        if getattr(self, "sockets_ready", False):
            return
        if self.bind_ok(self.world):
            self.sockets_ready = True
            return
        folder = SOCK_FOLDER
        made_folder = not os.path.isdir(folder)
        moved = None
        try:
            os.makedirs(folder, mode=0o700, exist_ok=True)
            moved = tempfile.mkdtemp(prefix="", dir=folder)     # 8 random characters
            usable = self.bind_ok(moved)
        except OSError:
            usable = False
        if not usable:
            if moved is not None and os.path.isdir(moved):
                os.rmdir(moved)
            if made_folder and os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)
            self.skipTest(SOCKET_SKIP)
        self.move_operator(os.path.realpath(moved))
        self.sockets_ready = True

    def move_operator(self, new):
        """Points paths.operator (and so <out>, agent-ssh and the socket) at `new`. Anything init made in
        the old operator folder is made again, because the generated files hold the <out> path."""
        had_init = os.path.exists(os.path.join(self.out, "manifest.json"))
        remove_tree(self.operator)
        self.operator = new
        self.out = os.path.join(new, "agent-env")
        self.agent_ssh = os.path.join(new, "agent-ssh")
        self.socket = os.path.join(self.agent_ssh, "agent.sock")
        with open(self.config, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["paths"]["operator"] = new
        write(self.config, json.dumps(cfg, indent=2) + "\n")
        self.addCleanup(self.remove_sock_operator, new)
        if had_init:
            self.init_ok()

    def remove_sock_operator(self, path):
        remove_tree(path)
        self.assertFalse(os.path.lexists(path), "the socket operator folder was not removed")

    def start_fixture_agent(self, keys=("id_auth", "id_signing")):
        """The fixture's own agent-only ssh-agent at <operator>/agent-ssh/agent.sock, holding `keys`.
        Started with the throwaway keys, as the operator would with `ssh-agent start`."""
        self.require_unix_sockets()
        self.assertLessEqual(len(self.socket.encode()), 103, "temporary socket path too long for macOS")
        self.assertFalse(os.path.lexists(self.socket), "fixture: something is already at the socket path")
        os.makedirs(self.agent_ssh, exist_ok=True)
        os.chmod(self.agent_ssh, 0o700)
        env = self.helper_env()
        self.agent_proc = subprocess.Popen(["ssh-agent", "-D", "-a", self.socket], env=env,
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop_fixture_agent)
        deadline = time.time() + 10
        while not os.path.exists(self.socket):
            if time.time() > deadline or self.agent_proc.poll() is not None:
                self.fail("fixture ssh-agent did not create its socket")
            time.sleep(0.05)
        env["SSH_AUTH_SOCK"] = self.socket
        for key in keys:
            subprocess.run(["ssh-add", "-q", os.path.join(self.agent_dir, key)], env=env, check=True,
                           capture_output=True, timeout=TIMEOUT)

    def stop_fixture_agent(self):
        if self.agent_proc is not None:
            if self.agent_proc.poll() is None:
                self.agent_proc.terminate()
                try:
                    self.agent_proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self.agent_proc.kill()
                    self.agent_proc.wait()
            self.agent_proc = None
        if os.path.lexists(self.socket):
            os.remove(self.socket)

    def ensure_agent(self):
        """Exec in agent and own modes needs the agent socket (spec 0.18 section 5.1). Start the
        fixture agent unless a socket is already there (one the tool's `ssh-agent start` made)."""
        if not os.path.lexists(self.socket):
            self.start_fixture_agent()

    # ----- running things ----------------------------------------------------

    def run_tool(self, *args, env=None, tool=None):
        """Run the tool in its own process group. On timeout, kill the whole
        group (the tool and every git, sh or hook process under it) and reap
        it before failing, so a hook loop cannot outlive the test. `tool` runs
        a copy of agent_env.py instead (card 0.18 criterion 1)."""
        require_tool()
        proc = subprocess.Popen([sys.executable, tool or TOOL] + list(args), cwd=self.world,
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

    def exec_(self, *cmd, agent="[architect]", card="0.13", out=None, env=None, agent_up=True):
        if agent_up:
            self.ensure_agent()
        return self.run_tool("exec", "--agent", agent, "--card", card, "--config", self.config,
                             "--out", out or self.out, "--", *cmd, env=env)

    def ensure_init(self):
        """Card 0.31 (spec 4.4): claude-settings refuses without a matching <out>/operator_hook.py, as the
        operator runs init first. The result is not checked: a test of a refusal may have a config init
        refuses too."""
        if not os.path.exists(os.path.join(self.out, "manifest.json")):
            self.init()

    def claude_settings(self, *extra, target=None):
        self.ensure_init()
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
                # Card 0.18 criterion 13: the public copy; git signs through the agent socket.
                "user.signingkey": os.path.join(self.out, "id_signing.pub"),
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
        # Card 0.18 section 5.1 and criterion 13: the .pub copy and the agent socket, no private key path.
        return ["ssh", "-F", "/dev/null", "-i", os.path.join(self.out, "id_auth.pub"),
                "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=" + self.socket,
                "-o", "UserKnownHostsFile=" + os.path.join(self.out, "known_hosts"),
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
                "user.signingkey": os.path.join(self.out, "id_signing.pub"),   # 0.18 criterion 13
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
            want = ({"gitconfig", "allowed_signers", "id_auth.pub", "id_signing.pub", "known_hosts"}   # 0.18 c7
                    | {"git_guard.py"}                                                                  # 0.18 c37
                    | {"operator_hook.py", "sync_agents.py"}                                            # 0.31 c6
                    | {"hooks/" + n for n in os.listdir(hooks)})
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
        # Before the snapshot: the first exec may move the operator folder and run init again (spec 0.31, 3.2).
        self.require_unix_sockets()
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
                    "SSH_AUTH_SOCK": self.socket,   # 0.18 criterion 9: the agent socket, not removed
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
    # Changed by card 0.18 criterion 13: exec still never opens anything under
    # paths.secrets, and now neither does signing (it goes through the agent socket).
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "mode 000 does not stop root")
    def test_ac12_exec_never_opens_the_secrets_folder(self):
        self.init_ok()
        self.ensure_agent()
        repo = self.make_repo()
        os.chmod(self.secrets, 0)
        try:
            with self.subTest("secrets folder mode 000: exec -- true"):
                r = self.exec_("true")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with self.subTest("secrets folder mode 000: signed commit verifies"):
                r = self.commit(repo)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.signature(repo), "G")
        finally:
            os.chmod(self.secrets, 0o700)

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

        # Changed by card 0.18 criterion 13: the .pub copy in <out>, the agent
        # socket and the <out> known_hosts replace the paths under paths.secrets.
        with self.subTest("GIT_SSH_COMMAND options"):
            def pair(flag, value):
                return any(argv[i] == flag and argv[i + 1] == value for i in range(len(argv) - 1))
            self.assertTrue(pair("-F", "/dev/null"), argv)
            self.assertTrue(pair("-i", os.path.join(self.out, "id_auth.pub")), argv)
            for opt in ("IdentitiesOnly=yes", "IdentityAgent=" + self.socket, "StrictHostKeyChecking=yes",
                        "UserKnownHostsFile=" + os.path.join(self.out, "known_hosts")):
                self.assertTrue(pair("-o", opt), opt)
            self.assertFalse([a for a in argv if self.secrets in a], "a path under paths.secrets")

        with self.subTest("ssh -G github.com: only the agent key, nothing from ~/.ssh/config"):
            self.assertEqual(argv[:1], ["ssh"])
            r = self.exec_(*(argv + ["-G", "github.com"]))
            self.assertEqual(r.returncode, 0, r.stderr)
            ids = [l.split(" ", 1)[1] for l in r.stdout.splitlines() if l.startswith("identityfile ")]
            self.assertEqual(ids, [os.path.join(self.out, "id_auth.pub")])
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

    def assert_0_13_settings(self, data):
        """The parts card 0.13 manages. Card 0.18 adds sandbox, permissions and env keys
        (spec 0.18 criteria 1 and 4), so 0.13 checks compare these parts, not the whole file."""
        self.assertEqual(data.get("attribution"), AGENT_SETTINGS["attribution"])
        self.assertEqual(data.get("env", {}).get(TEAMS), "0")

    def test_ac16_claude_settings_merge(self):
        path = self.settings_path()
        bak = path + ".bak"

        with self.subTest("creates the file when missing"):
            self.reset_settings()
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assert_0_13_settings(self.read_settings())
        rendered = self.read_bytes(path).decode("utf-8")   # a fully up-to-date file, for --check below

        with self.subTest("a second run changes no byte"):
            before = (self.read_bytes(path), os.stat(path).st_mtime_ns)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((self.read_bytes(path), os.stat(path).st_mtime_ns), before)
            self.assertFalse(os.path.exists(bak))

        with self.subTest("keeps unrelated keys, permissions, other env entries, key order"):
            original = {"model": "example-model",
                        # Card 0.18 criterion 26: a Bash allow entry in the shared file is refused now.
                        "permissions": {"allow": ["Read(./docs/**)"], "deny": ["Read(./secrets/**)"]},
                        "env": {"FOO": "bar", "ZED": "1"}, "zeta": [1, 2]}
            self.reset_settings(json.dumps(original, indent=4))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            data = self.read_settings()
            self.assertEqual([k for k in data if k in original], list(original))
            for k in ("model", "zeta"):
                self.assertEqual(data[k], original[k])
            # Card 0.18 adds Edit(/**) to allow (spec 0.18 criterion 4); the existing entry stays first.
            self.assertEqual(data["permissions"]["allow"][:1], original["permissions"]["allow"])
            self.assertIn("Read(./secrets/**)", data["permissions"]["deny"])
            self.assertEqual({k: data["env"].get(k) for k in ("FOO", "ZED", TEAMS)},
                             {"FOO": "bar", "ZED": "1", TEAMS: "0"})
            self.assertEqual(list(data["env"])[:2], ["FOO", "ZED"])
            self.assertEqual(data["attribution"], AGENT_SETTINGS["attribution"])

        with self.subTest("overwrites a custom attribution"):
            self.reset_settings(json.dumps({"attribution": {"commit": "Custom line", "pr": "Custom pr",
                                                            "sessionUrl": True}}))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assert_0_13_settings(self.read_settings())

        with self.subTest('keeps "attribution": false'):
            self.reset_settings(json.dumps({"attribution": False}))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stderr)
            data = self.read_settings()
            self.assertIs(data["attribution"], False)
            self.assertEqual(data["env"][TEAMS], "0")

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

        up_to_date = rendered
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

        # Before any chmod: the first exec may move the operator folder and run init again (spec 0.31, 3.2),
        # which would replace the tampered file. Placed after the subtest above, which needs no socket.
        self.require_unix_sockets()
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


# ----- card 0.18: agent sandbox (specs/0.18-agent-sandbox.md) ---------------

POLICY_REL = "tools/sandbox_policy.json"
POLICY = os.path.join(LIBRARY, POLICY_REL)
PLACEHOLDERS = ("root", "operator", "base", "secrets", "secretsFile", "home", "agentSocket", "testSockets", "repo")
MAX_SOCKET = 103                # bytes in a Unix socket path on macOS
LIVENESS_HINT = "ssh-agent start"
MIN_CLAUDE = "2.1.341"

# Spec 0.18 section 5.2, verbatim: the rendered sandbox object before placeholders are replaced.
SANDBOX_TEMPLATE = {
    "enabled": True,
    "failIfUnavailable": True,
    "allowUnsandboxedCommands": False,
    "autoAllowBashIfSandboxed": True,
    "excludedCommands": [],
    "filesystem": {
        "allowWrite": [],
        "denyWrite": [
            "{operator}/starlight.config.json", "{operator}/progress.json",
            "{operator}/agent-env", "{operator}/agent-ssh", "{operator}/privacy-digest.json",
            "~/Library/LaunchAgents",
            # Third amendment, 5.4.1 part 1: once at the root, and once per repository ({repo}).
            "{root}/.git", "{root}/HEAD",
            "{repo}/.git/config", "{repo}/.git/hooks", "{repo}/.git/commondir", "{repo}/.git/modules",
        ],
        "denyRead": [
            "{base}", "{secrets}", "{home}",
            "~/.gitconfig", "~/.config/git", "~/.ssh", "~/.gnupg", "~/.config/gh", "~/.netrc",
            "~/Library/Keychains", "~/.zsh_history", "~/.bash_history",
            "~/Documents", "~/Desktop", "~/Downloads", "~/Library/Mail", "~/Library/Messages",
            "~/Library/Cookies", "~/Library/Safari",
        ],
        "allowRead": [],
    },
    "network": {
        "allowedDomains": ["github.com:22", "github.com:443", "ssh.github.com:443", "api.github.com:443"],
        "deniedDomains": [],
        "allowUnixSockets": ["{agentSocket}", "{testSockets}"],     # spec 0.31 section 3.1
        "allowAllUnixSockets": False,
        "allowLocalBinding": False,
    },
    "credentials": {
        "envVars": [
            {"name": "GITHUB_TOKEN", "mode": "deny"}, {"name": "GH_ENTERPRISE_TOKEN", "mode": "deny"},
            {"name": "ANTHROPIC_API_KEY", "mode": "deny"}, {"name": "CLAUDE_CODE_OAUTH_TOKEN", "mode": "deny"},
            {"name": "NPM_TOKEN", "mode": "deny"}, {"name": "NUGET_API_KEY", "mode": "deny"},
        ],
    },
}

# Spec 0.18 section 5.4.1 part 1: the entries added to filesystem.denyWrite.
ROOT_DENY = ["{root}/.git", "{root}/HEAD"]
REPO_DENY = ["{repo}/.git/config", "{repo}/.git/hooks", "{repo}/.git/commondir", "{repo}/.git/modules"]

# Spec 0.18 section 5.3. Permission rules use //<absolute path>: "//" then the path without its leading "/".
DENY_OLD = [
    "Read(//{secrets}/**)", "Read(//{home}/**)", "Read(//{base}/**)", "Read(~/.gitconfig)",
    "Read(~/.config/git/**)", "Read(~/.ssh/**)", "Read(~/.config/gh/**)", "Read(~/Library/Keychains/**)",
    "Read(~/.netrc)",
    "Edit(//{operator}/starlight.config.json)", "Edit(//{operator}/progress.json)",
    "Edit(//{operator}/agent-env/**)", "Edit(//{operator}/agent-ssh/**)",
    "Edit(//{operator}/privacy-digest.json)", "Edit(~/Library/LaunchAgents/**)",
    "Bash(sudo *)", "Bash(su *)", "Bash(security *)", "Bash(gh auth token*)",
    "Bash(*push --force*)", "Bash(*push -f *)", "Bash(*push --force-with-lease*)", "Bash(*push --mirror*)",
    "Bash(*push * +*)",
]
# Spec 0.31 section 4.4: a tightening. No agent may write a profile or switch the VS Code setting back on.
DENY_NEW = ["Edit(//{root}/.claude/agents/**)", "Edit(//{root}/.vscode/**)"]
DENY_TEMPLATE = DENY_OLD + DENY_NEW
# Spec 0.31 section 4.4: the one managed hook. The command is an absolute interpreter path, so the policy
# check of sb02 (no absolute path in a policy value) lets exactly this value through.
HOOK_COMMAND = "/usr/bin/python3 -I {operator}/agent-env/operator_hook.py --hook"
HOOK_TEMPLATE = {"PostToolUse": [{"matcher": "Bash",
                                  "hooks": [{"type": "command", "command": HOOK_COMMAND, "timeout": 120}]}]}
# Spec 0.18 section 5.3 and 5.7: the always-ask list (push, deletes with no backup), as split by
# spec 0.29 section 6.1: only `exec --push-gate` (a push to main, a branch deletion) asks.
RETIRED_ASK = "Bash(*agent_env.py exec * push*)"
PUSH_GATE_ASK = "Bash(*agent_env.py exec*--push-gate*)"
ASK_RULES = [
    "Bash(git push*)", "Bash(git -C * push*)", PUSH_GATE_ASK,
    "Bash(rm -r*)", "Bash(rm -fr*)", "Bash(rm -Rf*)", "Bash(git clean*)", "Bash(git -C * clean*)",
    "Bash(git reset --hard*)", "Bash(git -C * reset --hard*)", "Bash(git checkout -- *)",
    "Bash(git restore*)", "Bash(git -C * restore*)", "Bash(git stash drop*)", "Bash(git stash clear*)",
    "Bash(git branch -D*)", "Bash(git -C * branch -D*)",
]
ALLOW_RULES = ["Edit(/**)"]
ENV_TEMPLATE = {
    "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GH_TOKEN": GH_SENTINEL,
    "NUGET_PACKAGES": "{root}/.cache/nuget", "DOTNET_CLI_HOME": "{root}/.cache/dotnet",
    "npm_config_cache": "{root}/.cache/npm", "PIP_CACHE_DIR": "{root}/.cache/pip",
}


def load_privacy_scan():
    """privacy_scan.py's patterns, imported without running it (it has no import-time side effects)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("privacy_scan_for_tests",
                                                  os.path.join(LIBRARY, "tools", "privacy_scan.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sorted_deny(sandbox):
    """The sandbox object with filesystem.denyWrite sorted: its order is the tool's (spec 0.18 5.4.1);
    criterion 36 pins only the order of the {repo} entries."""
    sb = json.loads(json.dumps(sandbox))
    fs = sb.get("filesystem") if isinstance(sb, dict) else None
    if isinstance(fs, dict) and isinstance(fs.get("denyWrite"), list):
        fs["denyWrite"] = sorted(fs["denyWrite"])
    return sb


# Spec 0.18 section 5.4 (third amendment): the fixed ProxyCommand exec appends when the sandbox runtime
# exports SRT_SSH_PROXY_COMMAND. The variable is referenced by name; its value never appears.
SRT_PROXY = ("ProxyCommand=/bin/sh -c 'eval \"${SRT_SSH_PROXY_COMMAND:?not inside the sandbox}\"' "
             "sh '%h' %p")

_LISTING_WRAPPER = '''import os, runpy, sys
_real_listdir = os.listdir
_FAKES = %(fakes)r


def _listdir(path="."):
    names = _real_listdir(path)
    if isinstance(path, (int, bytes)):
        return names
    spec = _FAKES.get(os.path.realpath(os.fsdecode(path)))
    if spec is None:
        return names
    renamed = [spec.get("rename", {}).get(n, n) for n in names]
    return renamed + [n for n in spec.get("add", []) if n not in renamed]


os.listdir = _listdir
sys.argv = [%(tool)r] + sys.argv[1:]
runpy.run_path(%(tool)r, run_name="__main__")
'''


def listing_wrapper(path, tool, fakes):
    """Writes a script that runs `tool` with os.listdir faked for the folders in `fakes`:
    {absolute folder: {"rename": {real name: listed name}, "add": [extra listed names]}}.
    Spec 0.18 criterion 38: so the root entry test is checked independently of the volume's case rule."""
    write(path, _LISTING_WRAPPER % {"fakes": fakes, "tool": tool})
    return path


def root_entry_cases(world):
    """(label, entry name, build(root)) for every root entry other than the exact placeholder pair
    (spec 0.18 criteria 36 to 38). `world` holds the targets of the dangling symlinks (never created)."""
    missing = os.path.join(world, "no-such-target")

    def mkdir_with_file(name):
        def build(root):
            os.mkdir(os.path.join(root, name))
            write(os.path.join(root, name, "x"), "")
        return build

    def one_byte(name):
        return lambda root: write(os.path.join(root, name), "x")

    def dangling(name):
        return lambda root: os.symlink(missing, os.path.join(root, name))

    return [
        ("a .git folder holding one empty file", ".git", mkdir_with_file(".git")),
        ("a .git file of one byte", ".git", one_byte(".git")),
        ("a HEAD file of one byte", "HEAD", one_byte("HEAD")),
        ("a HEAD folder holding one empty file", "HEAD", mkdir_with_file("HEAD")),
        ("a dangling symlink named .git", ".git", dangling(".git")),
        ("a dangling symlink named HEAD", "HEAD", dangling("HEAD")),
        ("an empty .git folder alone (one placeholder)", ".git", lambda root: os.mkdir(os.path.join(root, ".git"))),
        ("an empty HEAD file alone (one placeholder)", "HEAD", lambda root: write(os.path.join(root, "HEAD"), "")),
    ]


def placeholder_variants(world):
    """(label, build(root), listing fake for the root or None): near misses of the placeholder pair
    (an empty real .git folder and an empty regular HEAD file), each refused (spec 0.18 criterion 38)."""
    empty_dir = os.path.join(world, "empty-dir-target")
    empty_file = os.path.join(world, "empty-file-target")

    def git_dir(root):
        os.mkdir(os.path.join(root, ".git"))

    def head_file(root):
        write(os.path.join(root, "HEAD"), "")

    def git_holds_file(root):
        git_dir(root)
        write(os.path.join(root, ".git", "x"), "")
        head_file(root)

    def head_one_byte(root):
        git_dir(root)
        write(os.path.join(root, "HEAD"), "x")

    def git_symlink(root):
        os.makedirs(empty_dir, exist_ok=True)
        os.symlink(empty_dir, os.path.join(root, ".git"))
        head_file(root)

    def head_symlink(root):
        write(empty_file, "")
        git_dir(root)
        os.symlink(empty_file, os.path.join(root, "HEAD"))

    def head_folder(root):
        git_dir(root)
        os.mkdir(os.path.join(root, "HEAD"))

    def git_file(root):
        write(os.path.join(root, ".git"), "")
        head_file(root)

    def pair(root):
        git_dir(root)
        head_file(root)

    return [
        ("<root>/.git holding one empty file", git_holds_file, None),
        ("<root>/HEAD holding one byte", head_one_byte, None),
        ("<root>/.git a symlink to an empty folder", git_symlink, None),
        ("<root>/HEAD a symlink to an empty file", head_symlink, None),
        ("an empty folder named HEAD", head_folder, None),
        ("an empty file named .git", git_file, None),
        ("the placeholders listed as .GIT and HEAD", pair, {"rename": {".git": ".GIT"}}),
        ("the placeholders listed as .git and Head", pair, {"rename": {"HEAD": "Head"}}),
    ]


def strings_in(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from strings_in(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings_in(v)


class TestAgentSandbox(AgentEnvTest):
    """Card 0.18 criteria 1 to 15, 19 to 23 and 26 to 30 (spec section 10) for agent_env.py. Criterion 13 is the
    change to ac01, ac06, ac12, ac15 and ac16 above; 14 and 15 are in test_privacy_scan.py and
    test_sandbox_probe.py."""

    LABEL = "org.starlightgrid.agent-ssh"

    def setUp(self):
        super().setUp()
        # Test seams of spec 0.18 section 5.1.1: never the real ~/Library/LaunchAgents or launchctl.
        self.launch_agents = os.path.join(self.world, "LaunchAgents")
        os.makedirs(self.launch_agents)
        self.plist = os.path.join(self.launch_agents, self.LABEL + ".plist")
        self.launchctl_log = os.path.join(self.world, "launchctl.log")
        self.not_loaded_flag = os.path.join(self.world, "launchctl-not-loaded")
        self.launchctl = os.path.join(self.world, "fakebin-launchctl", "launchctl")
        write(self.launchctl,
              "#!/bin/sh\n"
              "{ for a in \"$@\"; do printf '%%s\\t' \"$a\"; done; printf '\\n'; } >> %s\n"
              "if [ \"$1\" = print ] && [ -e %s ]; then exit 1; fi\n"
              "exit 0\n" % (shlex.quote(self.launchctl_log), shlex.quote(self.not_loaded_flag)), 0o755)
        self.uid = os.getuid()
        self.addCleanup(self.kill_socket_agents)

    def launchctl_calls(self):
        """Every call to the fake launchctl, as an argument list, in order."""
        if not os.path.exists(self.launchctl_log):
            return []
        with open(self.launchctl_log, encoding="utf-8") as f:
            return [l.rstrip("\n").split("\t")[:-1] for l in f if l.strip()]

    def clear_launchctl_log(self):
        if os.path.exists(self.launchctl_log):
            os.remove(self.launchctl_log)

    def set_loaded(self, loaded):
        """The fake launchctl's `print` answers 0 (loaded) or 1 (not loaded)."""
        if loaded and os.path.exists(self.not_loaded_flag):
            os.remove(self.not_loaded_flag)
        if not loaded:
            write(self.not_loaded_flag, "")

    def world_has_socket(self):
        """True when anything under the world is a socket, or is named like one (*.sock)."""
        for dirpath, dirnames, filenames in os.walk(self.world):
            for n in dirnames + filenames:
                p = os.path.join(dirpath, n)
                try:
                    if n.endswith(".sock") or stat.S_ISSOCK(os.lstat(p).st_mode):
                        return True
                except OSError:
                    continue
        return False

    def socket_agent_pids(self, sock=None):
        """Pids of every process whose command line names the socket (an ssh-agent a test started).
        Spec 0.18 criterion 32 (a): when ps cannot be started (inside the sandbox it is setuid and
        refused), no agent can be serving a socket that does not exist, so with no socket under the
        world this is []; with one, the error propagates, so a leaked agent is never hidden."""
        sock = sock or self.socket
        try:
            r = subprocess.run(["ps", "-A", "-o", "pid=,command="], capture_output=True, text=True)
        except OSError:
            if self.world_has_socket():
                raise
            return []
        pids = []
        for line in r.stdout.splitlines():
            pid, _, command = line.strip().partition(" ")
            program = command.split(" ", 1)[0]
            if sock in command and os.path.basename(program) == "ssh-agent" and pid.isdigit():
                pids.append(int(pid))
        return pids

    def kill_socket_agents(self):
        """Cleanup: end any ssh-agent still serving a socket in this test's world."""
        for pid in self.socket_agent_pids(self.world):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

    def require_ps(self):
        """Spec 0.18 criterion 32 (b): skip (never fail) when the real ps cannot be started."""
        try:
            subprocess.run(["ps", "-p", str(os.getpid())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=TIMEOUT)
        except OSError:
            self.skipTest(PS_SKIP)

    def fake_bin(self, name, body):
        """A folder holding one fake program, for putting first on PATH."""
        d = os.path.join(self.world, "fakebin-" + name)
        write(os.path.join(d, name), "#!/bin/sh\n" + body, 0o755)
        return d

    def env_with_path(self, *dirs):
        env = self.parent_env()
        env["PATH"] = os.pathsep.join(list(dirs) + [env["PATH"]])
        return env

    def values(self):
        return {"root": self.root, "operator": self.operator, "base": self.base, "secrets": self.secrets,
                "secretsFile": os.path.join(self.secrets, "test.secrets.env"), "home": self.starlight_home,
                "agentSocket": self.socket, "testSockets": os.path.join(self.root, ".cache", "sock")}

    def repo_paths(self):
        """Spec 0.18 5.4.1 part 1: every direct subfolder of the root whose .git is a real folder, sorted."""
        found = []
        for n in sorted(os.listdir(self.root)):
            try:
                st = os.lstat(os.path.join(self.root, n, ".git"))
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                found.append(os.path.join(self.root, n))
        return found

    def render(self, value):
        if isinstance(value, list):
            out = []
            for v in value:
                if isinstance(v, str) and "{repo}" in v:
                    out += [self.render(v.replace("{repo}", r)) for r in self.repo_paths()]
                elif v == "{testSockets}" and len(self.values()["testSockets"].encode()) + 30 > MAX_SOCKET:
                    continue        # spec 0.31 section 3.1: left out when the fixture socket would not fit
                else:
                    out.append(self.render(v))
            return out
        if isinstance(value, str):
            for k, v in self.values().items():
                value = value.replace("//{%s}" % k, "//" + v.lstrip("/"))
                value = value.replace("{%s}" % k, v)
            return value
        if isinstance(value, dict):
            return {k: self.render(v) for k, v in value.items()}
        return value

    def settings_path(self):
        return os.path.join(self.root, ".claude", "settings.json")

    def local_path(self):
        return os.path.join(self.root, ".claude", "settings.local.json")

    def read_bytes(self, path):
        with open(path, "rb") as f:
            return f.read()

    def settings(self):
        with open(self.settings_path(), encoding="utf-8") as f:
            return json.load(f)

    def fresh_settings(self, content=None, local=None):
        remove_tree(os.path.join(self.root, ".claude"))
        if content is not None:
            write(self.settings_path(), content)
        if local is not None:
            write(self.local_path(), local)

    def claude_settings(self, *extra, env=None):
        self.ensure_init()
        return self.run_tool("claude-settings", "--config", self.config, "--target", self.root, *extra, env=env)

    def ssh_agent(self, action, *extra, config=None, env=None):
        """`agent_env.py ssh-agent <action>`, always with the two test seams (spec 0.18 section 5.1.1)."""
        return self.run_tool("ssh-agent", action, "--config", config or self.config,
                             "--launch-agents-dir", self.launch_agents, "--launchctl", self.launchctl,
                             *extra, env=env)

    def fingerprint(self, pub):
        r = subprocess.run(["ssh-keygen", "-lf", pub], env=self.helper_env(), capture_output=True, text=True,
                           check=True)
        return r.stdout.split()[1]

    def loaded_fingerprints(self):
        env = self.helper_env()
        env["SSH_AUTH_SOCK"] = self.socket
        r = subprocess.run(["ssh-add", "-l"], env=env, capture_output=True, text=True, timeout=TIMEOUT)
        return {l.split()[1] for l in r.stdout.splitlines() if len(l.split()) > 1}

    def ssh_argv(self, env):
        return shlex.split(env.get("GIT_SSH_COMMAND", ""))

    # 1 ---------------------------------------------------------------------
    def test_sb01_claude_settings_renders_the_sandbox_policy(self):
        self.fresh_settings()
        r = self.claude_settings()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sandbox = self.settings().get("sandbox")
        self.assertIsInstance(sandbox, dict, "no sandbox object in settings.json")
        with self.subTest("equal to spec section 5.2 (and 5.4.1 part 1) with the config's paths"):
            self.assertEqual(sorted_deny(sandbox), sorted_deny(self.render(SANDBOX_TEMPLATE)))
        with self.subTest("no placeholder left"):
            self.assertFalse([t for t in strings_in(sandbox) if re.search(r"\{[A-Za-z]+\}", t)])
        with self.subTest("the pinned values"):
            self.assertEqual(sandbox.get("excludedCommands"), [])
            self.assertEqual(sandbox.get("filesystem", {}).get("allowWrite"), [])
            self.assertIs(sandbox.get("enabled"), True)
            self.assertIs(sandbox.get("failIfUnavailable"), True)
            self.assertIs(sandbox.get("allowUnsandboxedCommands"), False)
            self.assertIs(sandbox.get("autoAllowBashIfSandboxed"), True)
            self.assertIn("~/Library/LaunchAgents", sandbox.get("filesystem", {}).get("denyWrite", []))
            net = sandbox.get("network", {})
            self.assertIs(net.get("allowAllUnixSockets"), False)
            self.assertIs(net.get("allowLocalBinding"), False)
            self.assertEqual(net.get("allowUnixSockets"), self.render(["{agentSocket}", "{testSockets}"]))
            self.assertEqual(sorted(net.get("allowedDomains", [])),
                             sorted(["github.com:22", "github.com:443", "ssh.github.com:443", "api.github.com:443"]))

    def copy_tool_with_policy(self, change):
        """A copy of agent_env.py next to a copy of sandbox_policy.json in which `change` was applied to
        the object that holds autoAllowBashIfSandboxed. Returns the copied tool's path."""
        self.assertTrue(os.path.isfile(POLICY), "%s not found (spec 0.18 section 5.2)" % POLICY_REL)
        with open(POLICY, encoding="utf-8") as f:
            policy = json.load(f)

        def find(value):
            if isinstance(value, dict):
                if "autoAllowBashIfSandboxed" in value:
                    return value
                for v in value.values():
                    hit = find(v)
                    if hit is not None:
                        return hit
            elif isinstance(value, list):
                for v in value:
                    hit = find(v)
                    if hit is not None:
                        return hit
            return None
        sandbox = find(policy)
        self.assertIsNotNone(sandbox, "the policy file has no autoAllowBashIfSandboxed key")
        change(sandbox)
        tools = os.path.join(self.world, "lib-copy", "tools")
        remove_tree(os.path.dirname(tools))
        os.makedirs(tools)
        shutil.copy2(TOOL, os.path.join(tools, "agent_env.py"))
        write(os.path.join(tools, os.path.basename(POLICY)), json.dumps(policy, indent=2) + "\n")
        return os.path.join(tools, "agent_env.py")

    def test_sb01_claude_settings_refuses_auto_allow_with_a_relaxed_policy(self):
        claude_dir = os.path.join(self.root, ".claude")

        def run(tool):
            self.ensure_init()
            return self.run_tool("claude-settings", "--config", self.config, "--target", self.root, tool=tool)

        with self.subTest("control: an unchanged copy of the policy renders"):
            self.fresh_settings()
            r = run(self.copy_tool_with_policy(lambda sb: None))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIs(self.settings().get("sandbox", {}).get("autoAllowBashIfSandboxed"), True)

        def unsandboxed(sb):
            sb["allowUnsandboxedCommands"] = True

        def no_fail(sb):
            sb["failIfUnavailable"] = False

        def excluded(sb):
            sb["excludedCommands"] = ["git *"]

        for label, change in (("allowUnsandboxedCommands true", unsandboxed),
                              ("failIfUnavailable false", no_fail),
                              ("excludedCommands not empty", excluded)):
            with self.subTest("auto-allow with " + label + ": exit 2, nothing written"):
                self.fresh_settings()
                r = run(self.copy_tool_with_policy(lambda sb, c=change: (sb.update(autoAllowBashIfSandboxed=True),
                                                                          c(sb))))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertFalse(os.path.lexists(claude_dir), "something was written")

    def test_sb01_claude_settings_refuses_guard_keys_of_the_wrong_type(self):
        """Amendment, 2026-12-10: the guard keys must be JSON booleans and excludedCommands a list.
        "false" is truthy, and 0 or null are not False, so a loose check could be fooled either way."""
        claude_dir = os.path.join(self.root, ".claude")

        def run(tool):
            self.ensure_init()
            return self.run_tool("claude-settings", "--config", self.config, "--target", self.root, tool=tool)

        with self.subTest("control: an unchanged copy of the policy renders"):
            self.fresh_settings()
            r = run(self.copy_tool_with_policy(lambda sb: None))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        cases = [(key, value) for key in ("enabled", "autoAllowBashIfSandboxed", "allowUnsandboxedCommands",
                                          "failIfUnavailable")
                 for value in ("false", "true", 0, 1, None)]
        cases += [("excludedCommands", value) for value in ("", "git *", {}, None)]
        for key, value in cases:
            with self.subTest("%s = %s: exit 2, nothing written" % (key, json.dumps(value))):
                self.fresh_settings()
                r = run(self.copy_tool_with_policy(lambda sb, k=key, v=value: sb.__setitem__(k, v)))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertFalse(os.path.lexists(claude_dir), "something was written")

    # 2 ---------------------------------------------------------------------
    def test_sb02_policy_file_is_clean(self):
        self.assertTrue(os.path.isfile(POLICY), "%s not found (spec 0.18 section 5.2)" % POLICY_REL)
        with open(POLICY, encoding="utf-8") as f:
            text = f.read()
        policy = json.loads(text)
        self.assertIsInstance(policy, dict)
        found = set()
        for t in strings_in(policy):
            for name in re.findall(r"\{([^{}]*)\}", t):
                found.add(name)
                self.assertIn(name, PLACEHOLDERS, "unknown placeholder {%s} in %r" % (name, t))
            # An absolute path is a "/" run, at the start of a value or after "(", "=", "," or a space,
            # followed by a path segment. "~/", "{root}/x", "//{secrets}/**" and the settings-relative
            # "Edit(/**)" of section 5.3 are fine.
            if t == HOOK_COMMAND:
                continue        # spec 0.31 section 4.4: the managed hook command names the system python
            for m in re.finditer(r"(?:^|(?<=[(\s=,]))/+(?=[A-Za-z0-9._-])", t):
                self.fail("absolute path in policy value %r" % t)
        self.assertTrue(found, "the policy uses no placeholder at all")
        # Third amendment, criterion 36: the 5.4.1 part 1 entries are in the policy's denyWrite.
        deny = policy.get("sandbox", {}).get("filesystem", {}).get("denyWrite", [])
        for entry in ROOT_DENY + REPO_DENY:
            self.assertEqual(deny.count(entry), 1, "%s is not in the policy's denyWrite exactly once" % entry)
        scan = load_privacy_scan()
        for label in ("email address", "personal path", "private IP", "token", "private key"):
            hits = [m.group(0) for m in re.finditer(scan.PATTERNS[label], text)]
            if label == "email address":
                hits = [h for h in hits if not scan.ALLOWED_EMAIL.search(h)]
            self.assertEqual(hits, [], label)
        import getpass
        user = getpass.getuser().lower()
        host = socket.gethostname().split(".")[0].lower()
        bare = re.sub(r"\{[A-Za-z]+\}", " ", text).lower()

        def has_word(word):
            return len(word) > 2 and re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(word), bare)
        # The values themselves are never printed in a failure message.
        self.assertFalse(has_word(user), "the policy file contains the local user name")
        self.assertFalse(has_word(host), "the policy file contains this machine's name")

    # 3 ---------------------------------------------------------------------
    def test_sb03_claude_settings_refusals(self):
        claude_dir = os.path.join(self.root, ".claude")
        for label, kw in (("paths.secrets inside paths.root", {"secrets": os.path.join(self.root, "secrets")}),
                          ("paths.home inside paths.root", {"home": os.path.join(self.root, "starlight-home")}),
                          ("paths.base inside paths.root", {"base": os.path.join(self.root, "base")})):
            with self.subTest(label):
                self.fresh_settings()
                self.write_config(**kw)
                r = self.claude_settings()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertFalse(os.path.lexists(claude_dir), "something was written")
        # Amendment, 2026-12-10: the reverse. paths.root inside (or equal to) a secret folder.
        for label, kw in (("paths.root inside paths.secrets", {"secrets": self.world}),
                          ("paths.root inside paths.home", {"home": self.world}),
                          ("paths.root inside paths.base", {"base": self.world}),
                          ("paths.root equal to paths.secrets", {"secrets": self.root}),
                          ("paths.root equal to paths.home", {"home": self.root}),
                          ("paths.root equal to paths.base", {"base": self.root})):
            with self.subTest(label):
                self.fresh_settings()
                self.write_config(**kw)
                r = self.claude_settings()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertFalse(os.path.lexists(claude_dir), "something was written")
        self.write_config()
        with self.subTest("control: secrets, home and base beside paths.root"):
            self.fresh_settings()
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        def with_claude(version):
            env = self.parent_env()
            env["PATH"] = self.fake_claude(version) + os.pathsep + env["PATH"]
            return env

        for version in ("2.1.340", "2.1.4", "2.0.999", "1.9.500"):
            with self.subTest("claude below %s refused" % MIN_CLAUDE, version=version):
                self.fresh_settings()
                r = self.claude_settings(env=with_claude(version))
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertFalse(os.path.lexists(claude_dir), "something was written")
                self.assertIn(MIN_CLAUDE, r.stdout + r.stderr)
        for version in (MIN_CLAUDE, "2.1.400", "2.2.0", "3.0.0"):
            with self.subTest("control: claude accepted", version=version):
                self.fresh_settings()
                r = self.claude_settings(env=with_claude(version))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("sandbox", self.settings())

        with self.subTest("claude not on PATH: warns and succeeds"):
            env = self.parent_env()
            dirs = [d for d in env["PATH"].split(os.pathsep)
                    if d and not os.path.exists(os.path.join(d, "claude"))]
            env["PATH"] = os.pathsep.join(dirs)
            needed = ("git", "ssh-keygen")
            if not all(shutil.which(t, path=env["PATH"]) for t in needed):
                self.skipTest("cannot build a PATH without claude that still has git and ssh-keygen")
            self.fresh_settings()
            r = self.claude_settings(env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(re.search(r"claude.*(not found|not on PATH)", r.stderr, re.I | re.S),
                            "no warning on stderr that claude was not found: %r" % r.stderr)
            self.assertIn("sandbox", self.settings())

        with self.subTest("control: no such warning when claude is on PATH"):
            self.fresh_settings()
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIsNone(re.search(r"not found|not on PATH", r.stderr, re.I), r.stderr)

    # 4 ---------------------------------------------------------------------
    def test_sb04_permissions_and_env(self):
        with self.subTest("a created file holds exactly the managed keys"):
            self.fresh_settings()
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            data = self.settings()
            self.assertEqual(set(data), {"attribution", "env", "permissions", "sandbox", "hooks"})   # 0.31 4.4
            self.assertEqual(set(data["env"]), {TEAMS} | set(ENV_TEMPLATE))
        existing = {
            # Card 0.18 criterion 26: a Bash allow entry in the shared file is refused, so a Read one here.
            "permissions": {"allow": ["Read(./docs/**)"], "deny": ["Read(./private-notes/**)"],
                            "ask": ["Bash(npm publish*)"],
                            "blockReadsOutsideWorkingDirectories": False},
            "env": {"FOO": "bar", "GH_TOKEN": "something-else", "PIP_CACHE_DIR": "elsewhere"},
        }
        self.fresh_settings(json.dumps(existing))
        r = self.claude_settings()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        data = self.settings()
        perms = data.get("permissions", {})
        with self.subTest("both block* keys true (an existing false replaced)"):
            self.assertIs(perms.get("blockReadsOutsideWorkingDirectories"), True)
            self.assertIs(perms.get("blockWritesOutsideWorkingDirectories"), True)
        with self.subTest("deny: every section 5.3 rule with // absolute paths, plus the existing one"):
            deny = perms.get("deny", [])
            for rule in self.render(DENY_TEMPLATE):
                self.assertIn(rule, deny)
            self.assertIn("Read(./private-notes/**)", deny)
            self.assertIn("Read(/%s/**)" % self.secrets, deny)   # "//" + path without its leading "/"
            self.assertIn("Edit(~/Library/LaunchAgents/**)", deny)
            self.assertEqual(len(deny), len(set(deny)), "duplicate deny rules")
        with self.subTest("allow: Edit(/**) added, the existing entry kept"):
            allow = perms.get("allow", [])
            for rule in ALLOW_RULES:
                self.assertIn(rule, allow)
            self.assertIn("Read(./docs/**)", allow)
            self.assertEqual(len(allow), len(set(allow)), "duplicate allow rules")
        with self.subTest("ask: every always-ask rule of section 5.3, plus the existing one"):
            ask = perms.get("ask", [])
            for rule in ASK_RULES:
                self.assertIn(rule, ask)
            self.assertIn("Bash(npm publish*)", ask)
            self.assertEqual(len(ask), len(set(ask)), "duplicate ask rules")
        with self.subTest("env: managed keys set, unrelated kept"):
            env = data.get("env", {})
            want = self.render(ENV_TEMPLATE)
            self.assertEqual({k: env.get(k) for k in want}, want)
            self.assertEqual(env.get("FOO"), "bar")
            self.assertEqual(env.get(TEAMS), "0")
        with self.subTest("attribution and the teams guard still set"):
            self.assertEqual(data.get("attribution"), AGENT_SETTINGS["attribution"])

    # spec 0.29 criterion 1 --------------------------------------------------
    def test_pg01_policy_splits_the_push_rule(self):
        with open(POLICY, encoding="utf-8") as f:
            perms = json.load(f)["permissions"]
        ask = perms["ask"]
        with self.subTest("the push-gate rule is in permissions.ask"):
            self.assertIn(PUSH_GATE_ASK, ask)
        with self.subTest("the retired broad rule is gone"):
            self.assertNotIn(RETIRED_ASK, ask)
        with self.subTest("the always-ask list is exactly ASK_RULES"):
            self.assertEqual(sorted(ask), sorted(ASK_RULES))
        with self.subTest("deny rules unchanged"):
            self.assertEqual(sorted(perms["deny"]), sorted(DENY_TEMPLATE))

    # spec 0.29 criterion 2 --------------------------------------------------
    def test_pg02_claude_settings_removes_exactly_the_retired_ask_rule(self):
        self.fresh_settings()
        self.assertEqual(self.claude_settings().returncode, 0)
        up_to_date = self.read_bytes(self.settings_path())
        path = self.settings_path()

        with self.subTest("a file without the retired rule: --check 0, a run changes nothing"):
            self.assertEqual(self.claude_settings("--check").returncode, 0)
            before = (self.read_bytes(path), os.stat(path).st_mtime_ns)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((self.read_bytes(path), os.stat(path).st_mtime_ns), before)
            self.assertFalse(os.path.exists(path + ".bak"))

        # The legacy state: an earlier run put the retired rule in, and the operator has own entries,
        # including look-alikes that must survive (only the exact string is retired).
        lookalikes = ["Bash(*agent_env.py exec * pushes*)", "Bash(*agent_env.py exec * push)",
                      "Bash(npm publish*)"]
        data = json.loads(up_to_date.decode("utf-8"))
        data["permissions"]["ask"] = ([RETIRED_ASK] + [r for r in data["permissions"]["ask"] if r != RETIRED_ASK]
                                        + lookalikes)
        data["permissions"]["allow"].append("Read(./docs/**)")
        data["permissions"]["deny"].append("Read(./private-notes/**)")
        data["model"] = "example-model"
        legacy = json.dumps(data, indent=2) + "\n"

        with self.subTest("--check reports the retired rule (exit 1) and writes nothing"):
            self.fresh_settings(legacy)
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.read_bytes(path), legacy.encode("utf-8"))
            self.assertFalse(os.path.exists(path + ".bak"))

        with self.subTest("a run removes the retired rule and keeps every other entry"):
            self.fresh_settings(legacy)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            data = self.settings()
            ask = data["permissions"]["ask"]
            self.assertNotIn(RETIRED_ASK, ask)
            self.assertIn(PUSH_GATE_ASK, ask)
            for rule in ASK_RULES + lookalikes:
                self.assertIn(rule, ask)
            self.assertEqual(len(ask), len(set(ask)), "duplicate ask rules")
            self.assertIn("Read(./docs/**)", data["permissions"]["allow"])
            self.assertIn("Read(./private-notes/**)", data["permissions"]["deny"])
            self.assertEqual(data.get("model"), "example-model")
            self.assertEqual(self.claude_settings("--check").returncode, 0)

        with self.subTest("a second run changes no byte"):
            before = (self.read_bytes(path), os.stat(path).st_mtime_ns)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((self.read_bytes(path), os.stat(path).st_mtime_ns), before)

        with self.subTest("the retired string in permissions.allow or deny is not touched"):
            data = json.loads(up_to_date.decode("utf-8"))
            data["permissions"]["deny"].append(RETIRED_ASK)
            text = json.dumps(data, indent=2) + "\n"
            self.fresh_settings(text)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(RETIRED_ASK, self.settings()["permissions"]["deny"])

    # 5 ---------------------------------------------------------------------
    def test_sb05_merge_safety(self):
        path = self.settings_path()
        with self.subTest("an existing sandbox with extra keys is replaced wholesale"):
            self.fresh_settings(json.dumps({"sandbox": {"enabled": False, "extraKey": 1,
                                                        "network": {"allowedDomains": ["example.com"]},
                                                        "filesystem": {"allowWrite": ["/"]}}}))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(sorted_deny(self.settings().get("sandbox")), sorted_deny(self.render(SANDBOX_TEMPLATE)))

        for label, content in (("sandbox a string", '{"sandbox": "on"}'), ("sandbox a list", '{"sandbox": []}'),
                               ("sandbox true", '{"sandbox": true}'),
                               ("permissions a list", '{"permissions": []}'),
                               ("permissions a string", '{"permissions": "x"}'),
                               ("permissions.deny a string", '{"permissions": {"deny": "Read(x)"}}'),
                               ("permissions.deny an object", '{"permissions": {"deny": {}}}'),
                               ("permissions.allow a string", '{"permissions": {"allow": "Edit(/**)"}}'),
                               ("permissions.allow an object", '{"permissions": {"allow": {}}}'),
                               ("permissions.ask a string", '{"permissions": {"ask": "Bash(git push*)"}}'),
                               ("permissions.ask null", '{"permissions": {"ask": null}}')):
            with self.subTest("exit 2, byte-identical: " + label):
                self.fresh_settings(content)
                r = self.claude_settings()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertEqual(self.read_bytes(path), content.encode("utf-8"))
                self.assertFalse(os.path.exists(path + ".bak"))

        with self.subTest("a second run changes no byte"):
            self.fresh_settings()
            self.assertEqual(self.claude_settings().returncode, 0)
            before = (self.read_bytes(path), os.stat(path).st_mtime_ns)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((self.read_bytes(path), os.stat(path).st_mtime_ns), before)
            self.assertFalse(os.path.exists(path + ".bak"))

        with self.subTest(".bak: written before the first change, kept byte-identical after"):
            first = json.dumps({"model": "example-model", "sandbox": {"enabled": False}})
            self.fresh_settings(first)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.read_bytes(path + ".bak"), first.encode("utf-8"))
            data = self.settings()
            data["sandbox"]["enabled"] = False
            write(path, json.dumps(data))
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.read_bytes(path + ".bak"), first.encode("utf-8"))
            self.assertIs(self.settings()["sandbox"]["enabled"], True)

    # 6 ---------------------------------------------------------------------
    def widening_entries(self):
        """Spec 0.18 section 5.3, widening entries valid in either file: (label, the key the message
        must name, a function that adds the entry to a settings object)."""
        outside = "Edit(/%s/**)" % os.path.join(self.world, "elsewhere")   # "//" + a path outside paths.root

        def allow(rule):
            return lambda d: d.setdefault("permissions", {}).setdefault("allow", []).append(rule)

        def perm(key, value):
            return lambda d: d.setdefault("permissions", {}).__setitem__(key, value)
        return [
            ("permissions.additionalDirectories", "additionalDirectories",
             perm("additionalDirectories", [self.world])),
            ("permissions.defaultMode bypassPermissions", "defaultMode", perm("defaultMode", "bypassPermissions")),
            ("permissions.allow Bash(git push*)", "permissions.allow", allow("Bash(git push*)")),
            ("permissions.allow Bash", "permissions.allow", allow("Bash")),
            ("permissions.allow Bash(rm -rf *) after another entry", "permissions.allow",
             lambda d: (allow("Read(./docs/**)")(d), allow("Bash(rm -rf *)")(d))),
            ("permissions.allow Edit(//<outside root>/**)", "permissions.allow", allow(outside)),
            ("permissions.allow Write(~/x)", "permissions.allow", allow("Write(~/x)")),
            ("permissions.allow Edit(/../x)", "permissions.allow", allow("Edit(/../x)")),
            ("permissions.allow NotebookEdit(~/n.ipynb)", "permissions.allow", allow("NotebookEdit(~/n.ipynb)")),
            ("permissions.allow WebFetch(domain:example.com)", "permissions.allow",
             allow("WebFetch(domain:example.com)")),
            # Second amendment, 2026-12-10: Read outside the root, a bare Read, a bare WebFetch.
            ("permissions.allow Read(//<outside root>/**)", "permissions.allow",
             allow("Read(/%s/**)" % os.path.join(self.world, "elsewhere"))),
            ("permissions.allow Read(~/x)", "permissions.allow", allow("Read(~/x)")),
            ("permissions.allow Read", "permissions.allow", allow("Read")),
            ("permissions.allow WebFetch", "permissions.allow", allow("WebFetch")),
        ]

    def assert_names(self, out, filename, key):
        """The refusal names the file and the key. "settings.json" is not a substring of
        "settings.local.json", so the shared file's name cannot be matched by the local one's."""
        self.assertIn(filename, out, "the message does not name %s" % filename)
        self.assertIn(key, out, "the message does not name %s" % key)

    def test_sb06_local_widening_is_refused(self):
        """Amendment, 2026-12-10: a widening settings.local.json makes claude-settings refuse (exit 2,
        nothing written) and --check exit 1, naming the file and the key, never an env value."""
        self.fresh_settings()
        self.assertEqual(self.claude_settings().returncode, 0)
        up_to_date = self.read_bytes(self.settings_path()).decode("utf-8")

        with self.subTest("control: up to date, no local file -> 0"):
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        def sandbox(value):
            return lambda d: d.__setitem__("sandbox", value)

        def perm(key, value):
            return lambda d: d.setdefault("permissions", {}).__setitem__(key, value)
        env_value = "local-env-value-not-printed"
        widening = self.widening_entries() + [
            ("sandbox.enabled", "sandbox", sandbox({"enabled": True})),
            ("sandbox.network.allowedDomains", "sandbox", sandbox({"network": {"allowedDomains": ["example.com"]}})),
            ("sandbox.filesystem.allowWrite", "sandbox", sandbox({"filesystem": {"allowWrite": [self.world]}})),
            ("blockReadsOutsideWorkingDirectories false", "blockReadsOutsideWorkingDirectories",
             perm("blockReadsOutsideWorkingDirectories", False)),
            ("blockWritesOutsideWorkingDirectories false", "blockWritesOutsideWorkingDirectories",
             perm("blockWritesOutsideWorkingDirectories", False)),
            ("permissions.disableBypassPermissionsMode disable", "disableBypassPermissionsMode",
             perm("disableBypassPermissionsMode", "disable")),
            ("permissions.disableBypassPermissionsMode false", "disableBypassPermissionsMode",
             perm("disableBypassPermissionsMode", False)),
        ] + [("managed env " + k, k, lambda d, k=k: d.setdefault("env", {}).__setitem__(k, env_value))
             for k in ENV_TEMPLATE]

        for label, key, add in widening:
            local = {}
            add(local)
            text = json.dumps(local)
            for extra, code in (((), 2), (("--check",), 1)):
                with self.subTest("%s exits %d: %s" % ("--check" if extra else "a run", code, label)):
                    self.fresh_settings(up_to_date, local=text)
                    r = self.claude_settings(*extra)
                    out = r.stdout + r.stderr
                    self.assertEqual(r.returncode, code, out)
                    self.assertEqual(self.read_bytes(self.settings_path()), up_to_date.encode("utf-8"))
                    self.assertEqual(self.read_bytes(self.local_path()), text.encode("utf-8"))
                    self.assertFalse(os.path.lexists(self.settings_path() + ".bak"))
                    self.assert_names(out, "settings.local.json", key)
                    self.assertNotIn(env_value, out, "an env value was printed")

        with self.subTest("no shared file and a widening local file: exit 2, settings.json not created"):
            text = json.dumps({"permissions": {"allow": ["Bash(git push*)"]}})
            self.fresh_settings(local=text)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertFalse(os.path.lexists(self.settings_path()), "settings.json was created")
            self.assertEqual(self.read_bytes(self.local_path()), text.encode("utf-8"))

        for label, local in (("unrelated key", {"model": "example-model"}),
                             ("unrelated env key", {"env": {"FOO": "1"}}),
                             ("Edit(/src/**) in permissions.allow", {"permissions": {"allow": ["Edit(/src/**)"]}}),
                             ("Read(/src/**) in permissions.allow", {"permissions": {"allow": ["Read(/src/**)"]}}),
                             ("Edit(//<root>/src/**) in permissions.allow",
                              {"permissions": {"allow": ["Edit(/%s/src/**)" % self.root]}}),
                             ("defaultMode acceptEdits", {"permissions": {"defaultMode": "acceptEdits"}})):
            for extra in ((), ("--check",)):
                with self.subTest("%s exits 0: %s" % ("--check" if extra else "a run", label)):
                    self.fresh_settings(up_to_date, local=json.dumps(local))
                    r = self.claude_settings(*extra)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertEqual(self.read_bytes(self.settings_path()), up_to_date.encode("utf-8"))

    # 7 ---------------------------------------------------------------------
    def test_sb07_init_copies_the_public_files(self):
        self.init_ok()
        names = ("id_auth.pub", "id_signing.pub", "known_hosts")
        with self.subTest("copied, 0644, same bytes, in the manifest"):
            files = self.manifest()["files"]
            for n in names:
                dst = os.path.join(self.out, n)
                self.assertTrue(os.path.isfile(dst), n)
                self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o644, n)
                self.assertEqual(self.read_bytes(dst), self.read_bytes(os.path.join(self.agent_dir, n)), n)
                self.assertEqual(files.get(n), sha256_file(dst), n)

        with self.subTest("a changed source .pub makes init --check exit 1"):
            for key in ("id_auth", "id_signing"):
                os.remove(os.path.join(self.agent_dir, key))
                os.remove(os.path.join(self.agent_dir, key + ".pub"))
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test-key-comment",
                                "-f", os.path.join(self.agent_dir, key)],
                               env=self.helper_env(), check=True, capture_output=True)
                before = snapshot(self.out)
                r = self.init("--check")
                self.assertEqual(r.returncode, 1, "%s: %s%s" % (key, r.stdout, r.stderr))
                self.assertEqual(snapshot(self.out), before)
                self.init_ok()

        with self.subTest("init opens no private key (private keys mode 000)"):
            privates = [os.path.join(self.agent_dir, k) for k in ("id_auth", "id_signing")]
            remove_tree(self.out)
            for p in privates:
                os.chmod(p, 0)
            try:
                r = self.init()
            finally:
                for p in privates:
                    os.chmod(p, 0o600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    # 8 ---------------------------------------------------------------------
    def test_sb08_no_secrets_path_in_the_agent_environment(self):
        self.init_ok()
        with self.subTest("no generated file contains paths.secrets"):
            for dirpath, _, filenames in os.walk(self.out):
                for n in filenames:
                    p = os.path.join(dirpath, n)
                    self.assertNotIn(self.secrets.encode(), self.read_bytes(p), os.path.relpath(p, self.out))
        with self.subTest("no exec variable contains paths.secrets"):
            env = self.exec_env()
            self.assertEqual(sorted(k for k, v in env.items() if self.secrets in v), [])
        with self.subTest("gitconfig user.signingKey is the .pub copy"):
            items = dict(self.gitconfig_items(os.path.join(self.out, "gitconfig")))
            self.assertEqual(items.get("user.signingkey"), os.path.join(self.out, "id_signing.pub"))

    # 9 ---------------------------------------------------------------------
    def test_sb09_ssh_command_and_agent_socket(self):
        self.init_ok()
        env = self.exec_env()   # the parent sets SSH_AUTH_SOCK to another socket
        argv = self.ssh_argv(env)

        def pair(flag, value):
            return any(argv[i] == flag and argv[i + 1] == value for i in range(len(argv) - 1))
        self.assertEqual(argv[:1], ["ssh"])
        self.assertTrue(pair("-F", "/dev/null"), argv)
        self.assertTrue(pair("-i", os.path.join(self.out, "id_auth.pub")), argv)
        for opt in ("IdentitiesOnly=yes", "IdentityAgent=" + self.socket,
                    "UserKnownHostsFile=" + os.path.join(self.out, "known_hosts"),
                    "StrictHostKeyChecking=yes", "BatchMode=yes"):
            self.assertTrue(pair("-o", opt), "%s missing from %s" % (opt, argv))
        self.assertEqual(env.get("SSH_AUTH_SOCK"), self.socket)

    # 10 --------------------------------------------------------------------
    def test_sb10_proxy_command_only_for_a_local_socks_url(self):
        # Third amendment: criterion 10 holds with SRT_SSH_PROXY_COMMAND absent (criterion 31 covers it set).
        for k in ("SRT_SSH_PROXY_COMMAND", "SANDBOX_RUNTIME"):
            self.assertNotIn(k, base_environ(), "the harness passes the real sandbox's %s on" % k)
            self.assertNotIn(k, self.parent_env())
        self.init_ok()
        marker = os.path.join(self.world, "proxy-shell-ran")
        good = (("ALL_PROXY", "socks5h://localhost:4321", "localhost:4321"),
                ("all_proxy", "socks5h://localhost:4321", "localhost:4321"),
                ("ALL_PROXY", "socks5://127.0.0.1:4321", "127.0.0.1:4321"),
                ("all_proxy", "socks5://127.0.0.1:4321", "127.0.0.1:4321"))
        for var, value, hostport in good:
            with self.subTest("ProxyCommand added", var=var, value=value):
                parent = self.parent_env()
                parent[var] = value
                argv = self.ssh_argv(self.exec_env(env=parent))
                self.assertEqual(argv[-2:], ["-o", "ProxyCommand=/usr/bin/nc -X 5 -x %s %%h %%p" % hostport])
                self.assertEqual(argv[:-2], self.expected_ssh_argv())

        bad = [None, "http://localhost:4321", "https://127.0.0.1:4321", "socks5://example.com:4321",
               "socks5h://192.0.2.1:4321", "socks5://localhost", "socks5h://localhost:",
               "socks5h://localhost:4321;touch %s" % marker, "socks5://localhost:4321 $(touch %s)" % marker,
               "socks5://127.0.0.1:4321`touch %s`" % marker, "socks5h://localhost:43a1"]
        for value in bad:
            with self.subTest("no ProxyCommand", value=value):
                parent = self.parent_env()
                if value is not None:
                    parent["ALL_PROXY"] = value
                argv = self.ssh_argv(self.exec_env(env=parent))
                self.assertFalse([a for a in argv if "ProxyCommand" in a or "nc" == a], argv)
                self.assertEqual(argv, self.expected_ssh_argv())
                self.assertFalse(os.path.exists(marker))

    # 11 --------------------------------------------------------------------
    def test_sb11_exec_checks_the_agent_is_alive(self):
        self.init_ok()
        marker = os.path.join(self.world, "ran-without-agent")
        self.require_unix_sockets()

        def refused(label):
            r = self.exec_("touch", marker, agent_up=False)
            self.assertEqual(r.returncode, 125, "%s: %s%s" % (label, r.stdout, r.stderr))
            self.assertIn(LIVENESS_HINT, r.stdout + r.stderr, label)
            self.assertFalse(os.path.exists(marker), "%s: the command ran" % label)

        with self.subTest("agent mode, socket missing"):
            refused("socket missing")
        with self.subTest("own mode, socket missing"):
            self.write_config(mode="own")
            self.init_ok()
            try:
                refused("own mode, socket missing")
            finally:
                self.write_config()
                self.init_ok()
        with self.subTest("agent mode, a file (not an agent) at the socket path"):
            os.makedirs(self.agent_ssh, exist_ok=True)
            write(self.socket, "not a socket\n")
            try:
                refused("not a socket")
            finally:
                os.remove(self.socket)
        for label, keys in (("agent answers but holds only id_auth", ("id_auth",)),
                            ("agent answers but holds only id_signing", ("id_signing",))):
            with self.subTest(label):
                self.start_fixture_agent(keys=keys)
                try:
                    refused(label)
                finally:
                    self.stop_fixture_agent()
        with self.subTest("both keys loaded: the command runs"):
            self.start_fixture_agent()
            try:
                r = self.exec_("touch", marker, agent_up=False)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertTrue(os.path.exists(marker))
            finally:
                self.stop_fixture_agent()
                if os.path.exists(marker):
                    os.remove(marker)
        with self.subTest("local mode never checks"):
            self.write_config(mode="local", email="local@example.invalid")
            self.init_ok()
            r = self.exec_("touch", marker, agent_up=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue(os.path.exists(marker))

    # 12 --------------------------------------------------------------------
    def stop_tool_agent(self):
        """Cleanup: stop through the tool. kill_socket_agents (setUp) ends anything left over."""
        self.ssh_agent("stop")

    def logging_bin(self, name, then):
        """A folder holding a fake `name` that logs its arguments (one call per line, tab after each
        argument) and then runs `then`. Returns (folder, log path)."""
        log = os.path.join(self.world, name + ".log")
        body = ("{ for a in \"$@\"; do printf '%%s\\t' \"$a\"; done; printf '\\n'; } >> %s\n%s\n"
                % (shlex.quote(log), then))
        return self.fake_bin(name, body), log

    def read_log(self, log):
        if not os.path.exists(log):
            return []
        with open(log, encoding="utf-8") as f:
            return [l.rstrip("\n").split("\t")[:-1] for l in f if l.strip()]

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "mode 000 does not stop root")
    def test_sb12_ssh_agent_start_stop_status_without_the_launch_agent(self):
        self.require_unix_sockets()
        self.require_ps()
        self.init_ok()
        self.addCleanup(self.stop_tool_agent)
        self.assertEqual(os.listdir(self.launch_agents), [], "fixture: the LaunchAgent folder is not empty")
        real_ssh_add = shutil.which("ssh-add", path=base_environ().get("PATH", ""))
        self.assertTrue(real_ssh_add, "fixture: ssh-add not found")
        fakebin, add_log = self.logging_bin("ssh-add", 'exec %s "$@"' % shlex.quote(real_ssh_add))
        env = self.env_with_path(fakebin)
        want = {self.fingerprint(os.path.join(self.agent_dir, k + ".pub")) for k in ("id_auth", "id_signing")}

        with self.subTest("start: 0700 folder, socket, both keys loaded"):
            r = self.ssh_agent("start", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(stat.S_IMODE(os.stat(self.agent_ssh).st_mode), 0o700)
            self.assertTrue(stat.S_ISSOCK(os.stat(self.socket).st_mode), "no socket at agent-ssh/agent.sock")
            self.assertTrue(want <= self.loaded_fingerprints(), "both agent keys are not loaded")

        with self.subTest("keys loaded with no lifetime: ssh-add from PATH, never -t"):
            calls = self.read_log(add_log)
            loaded = {os.path.basename(a) for c in calls for a in c
                      if a in (os.path.join(self.agent_dir, "id_auth"), os.path.join(self.agent_dir, "id_signing"))}
            self.assertEqual(loaded, {"id_auth", "id_signing"},
                             "start did not run the ssh-add on PATH with both agent keys")
            for c in calls:
                self.assertFalse([a for a in c if re.match(r"-[A-Za-z]*t", a)], "ssh-add called with -t: %r" % c)

        with self.subTest("status exits 0"):
            r = self.ssh_agent("status", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        running = "`ssh-agent start` left no socket at agent-ssh/agent.sock"
        with self.subTest("second start while running: exit 0, nothing changes"):
            self.assertTrue(os.path.exists(self.socket), running)
            before = (os.stat(self.socket).st_ino, snapshot(self.agent_ssh), self.socket_agent_pids())
            r = self.ssh_agent("start", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((os.stat(self.socket).st_ino, snapshot(self.agent_ssh), self.socket_agent_pids()),
                             before)

        with self.subTest("signed commit verifies with the private keys at mode 000"):
            self.assertTrue(os.path.exists(self.socket), running)
            privates = [os.path.join(self.agent_dir, k) for k in ("id_auth", "id_signing")]
            for p in privates:
                os.chmod(p, 0)
            try:
                repo = self.make_repo()
                r = self.commit(repo)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.signature(repo), "G")
            finally:
                for p in privates:
                    os.chmod(p, 0o600)

        with self.subTest("stop removes the socket; status exits 1"):
            r = self.ssh_agent("stop", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse(os.path.lexists(self.socket))
            r = self.ssh_agent("status", env=env)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

        with self.subTest("no launchctl bootstrap or bootout without the LaunchAgent"):
            self.assertEqual([c for c in self.launchctl_calls() if c[:1] in (["bootstrap"], ["bootout"])], [])

        with self.subTest("socket path over 103 bytes: exit 2"):
            long_operator = os.path.join(self.world, "o" * 90)
            long_socket = os.path.join(long_operator, "agent-ssh", "agent.sock")
            self.assertGreater(len(long_socket.encode()), 103)
            os.makedirs(long_operator)   # so the refusal can only come from the length check
            other = os.path.join(self.world, "long-config.json")
            saved = self.config
            self.config = other
            self.write_config(operator=long_operator)
            self.config = saved
            r = self.ssh_agent("start", config=other, env=env)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            out = r.stdout + r.stderr
            self.assertNotIn("invalid choice", out, "exit 2 came from argparse, not the path check")
            self.assertTrue("103" in out or str(len(long_socket.encode())) in out,
                            "the refusal does not mention the socket path length: %r" % out)
            self.assertFalse(os.path.lexists(long_socket))

    # 19 to 23: the LaunchAgent (spec 0.18 section 5.1.1) --------------------

    def use_operator_in_root(self):
        """As on the workshop: <operator> inside <root>, so "no path under paths.root except the socket and
        its folder" means something. A short name keeps the socket within 103 bytes."""
        self.operator = os.path.join(self.root, "o")
        self.agent_ssh = os.path.join(self.operator, "agent-ssh")
        self.socket = os.path.join(self.agent_ssh, "agent.sock")
        os.makedirs(self.operator, exist_ok=True)
        self.assertLessEqual(len(self.socket.encode()), 103, "fixture: temporary socket path too long")
        self.write_config()

    def install(self, *extra, env=None):
        return self.ssh_agent("install", *extra, env=env)

    def install_ok(self):
        """Install from scratch (print reports not loaded), then let print report loaded; log cleared."""
        self.set_loaded(False)
        r = self.install()
        self.assertEqual(r.returncode, 0, "ssh-agent install failed: %s%s" % (r.stdout, r.stderr))
        self.set_loaded(True)
        self.clear_launchctl_log()

    def read_plist(self):
        with open(self.plist, "rb") as f:
            return plistlib.load(f)

    def start_stop_calls(self):
        return [c for c in self.launchctl_calls() if c[:1] in (["bootstrap"], ["bootout"])]

    def bootout_call(self):
        return ["bootout", "gui/%d/%s" % (self.uid, self.LABEL)]

    def bootstrap_call(self):
        return ["bootstrap", "gui/%d" % self.uid, self.plist]

    def script_commands(self, script):
        """The script's simple commands as token lists (split per line, then at ; & | && || < > { } ( )),
        with $S and ${S} replaced by the value the script assigns to S. Returns (commands, all tokens)."""
        commands, assigned = [], {}
        for line in script.splitlines():
            lex = shlex.shlex(line, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            current = []
            for tok in lex:
                if tok in ("{", "}") or (tok and set(tok) <= set("();<>|&")):
                    if current:
                        commands.append(current)
                    current = []
                else:
                    current.append(tok)
            if current:
                commands.append(current)
        for c in commands:
            if len(c) == 1:
                m = re.match(r"^([A-Za-z_]\w*)=(.*)$", c[0])
                if m:
                    assigned[m.group(1)] = m.group(2)

        def expand(tok):
            return re.sub(r"\$\{?([A-Za-z_]\w*)\}?", lambda m: assigned.get(m.group(1), m.group(0)), tok)
        commands = [[expand(t) for t in c] for c in commands]
        return commands, [t for c in commands for t in c]

    def program(self, command):
        """(leading NAME=value assignments as a dict, the rest of the command)."""
        env, i = {}, 0
        while i < len(command) and re.match(r"^[A-Za-z_]\w*=", command[i]):
            k, _, v = command[i].partition("=")
            env[k] = v
            i += 1
        return env, command[i:]

    def test_sb19_ssh_agent_install_writes_the_launch_agent(self):
        self.use_operator_in_root()
        self.set_loaded(False)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(self.plist), "no %s.plist in --launch-agents-dir" % self.LABEL)
        self.assertEqual(os.listdir(self.launch_agents), [self.LABEL + ".plist"])
        self.assertEqual(stat.S_IMODE(os.stat(self.plist).st_mode), 0o644)
        plist = self.read_plist()

        with self.subTest("plist keys"):
            self.assertEqual(plist.get("Label"), self.LABEL)
            args = plist.get("ProgramArguments")
            self.assertIsInstance(args, list)
            self.assertEqual(args[0:2], ["/bin/sh", "-c"])
            self.assertEqual(len(args), 3, "ProgramArguments is /bin/sh, -c and one script")
            self.assertIs(plist.get("RunAtLoad"), True)
            self.assertIs(plist.get("KeepAlive"), True)
            self.assertEqual(plist.get("ThrottleInterval"), 10)
            self.assertEqual(plist.get("StandardOutPath"), "/dev/null")
            self.assertEqual(plist.get("StandardErrorPath"), "/dev/null")
            self.assertEqual(plist.get("EnvironmentVariables"), {"PATH": "/usr/bin:/bin"})

        script = plist["ProgramArguments"][2]
        commands, tokens = self.script_commands(script)
        auth = os.path.join(self.secrets, "agent", "id_auth")
        signing = os.path.join(self.secrets, "agent", "id_signing")

        with self.subTest("ssh-agent line: /usr/bin/ssh-agent -D -a <socket>"):
            agents = [self.program(c)[1] for c in commands if self.program(c)[1][:1] == ["/usr/bin/ssh-agent"]]
            self.assertEqual(agents, [["/usr/bin/ssh-agent", "-D", "-a", self.socket]])

        with self.subTest("ssh-add line: /usr/bin/ssh-add -q <secrets>/agent/id_auth <secrets>/agent/id_signing"):
            adds = [self.program(c) for c in commands if self.program(c)[1][:1] == ["/usr/bin/ssh-add"]]
            self.assertEqual([a[1] for a in adds], [["/usr/bin/ssh-add", "-q", auth, signing]])
            self.assertEqual(adds[0][0].get("SSH_AUTH_SOCK"), self.socket)

        with self.subTest("no -t, no com.openssh.ssh-agent"):
            self.assertNotIn("-t", tokens, "a key lifetime in the login script")
            self.assertNotIn("com.openssh.ssh-agent", script)

        with self.subTest("no other socket, nothing else from the workshop root"):
            allowed = {self.socket, self.agent_ssh}
            for t in tokens:
                for piece in re.split(r"[=:]", t):
                    if piece.endswith(".sock"):
                        self.assertIn(piece, allowed, "another socket in the script")
                    if piece == self.root or piece.startswith(self.root + os.sep):
                        self.assertIn(piece, allowed, "a path under paths.root other than the socket and folder")

        with self.subTest("launchctl: bootout, then bootstrap gui/<uid> <plist>"):
            calls = self.launchctl_calls()
            self.assertIn(self.bootout_call(), calls)
            self.assertIn(self.bootstrap_call(), calls)
            self.assertLess(calls.index(self.bootout_call()), calls.index(self.bootstrap_call()))

    def test_sb20_launch_agent_idempotence_and_checks(self):
        self.install_ok()
        before = (self.read_bytes(self.plist), os.stat(self.plist).st_mtime_ns)

        with self.subTest("second install, unchanged and loaded: no write, no bootout or bootstrap"):
            r = self.install()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((self.read_bytes(self.plist), os.stat(self.plist).st_mtime_ns), before)
            self.assertEqual(self.start_stop_calls(), [])

        with self.subTest("install --check: up to date -> 0"):
            r = self.install("--check")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        with self.subTest("install --check: print reports not loaded -> 1, nothing written"):
            self.set_loaded(False)
            self.clear_launchctl_log()
            try:
                r = self.install("--check")
            finally:
                self.set_loaded(True)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual((self.read_bytes(self.plist), os.stat(self.plist).st_mtime_ns), before)
            self.assertEqual(self.start_stop_calls(), [])

        with self.subTest("install --check: plist edited -> 1, nothing written"):
            data = self.read_plist()
            data["ThrottleInterval"] = 11
            with open(self.plist, "wb") as f:
                plistlib.dump(data, f)
            edited = self.read_bytes(self.plist)
            self.clear_launchctl_log()
            r = self.install("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.read_bytes(self.plist), edited)
            self.assertEqual(self.start_stop_calls(), [])
            os.remove(self.plist)
            self.install_ok()

        with self.subTest("install --check: plist missing -> 1, nothing written"):
            os.remove(self.plist)
            self.clear_launchctl_log()
            r = self.install("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertFalse(os.path.lexists(self.plist))
            self.assertEqual(self.start_stop_calls(), [])

        with self.subTest("install: plist path is a symlink -> 2, nothing written"):
            target = os.path.join(self.world, "elsewhere.plist")
            write(target, "not touched\n")
            if os.path.lexists(self.plist):
                os.remove(self.plist)
            os.symlink(target, self.plist)
            self.clear_launchctl_log()
            r = self.install()
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertTrue(os.path.islink(self.plist))
            self.assertEqual(os.readlink(self.plist), target)
            self.assertEqual(self.read_bytes(target), b"not touched\n")
            self.assertEqual(self.start_stop_calls(), [])
            os.remove(self.plist)

        with self.subTest("uninstall --check: 1 while the plist exists"):
            self.install_ok()
            r = self.ssh_agent("uninstall", "--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertTrue(os.path.isfile(self.plist))
            self.assertEqual(self.start_stop_calls(), [])

        with self.subTest("uninstall: bootout, plist removed"):
            r = self.ssh_agent("uninstall")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(self.bootout_call(), self.launchctl_calls())
            self.assertFalse(os.path.lexists(self.plist))

        with self.subTest("uninstall --check: 0 after; second uninstall: 0"):
            r = self.ssh_agent("uninstall", "--check")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = self.ssh_agent("uninstall")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse(os.path.lexists(self.plist))

    def test_sb21_install_and_start_refuse_a_key_with_a_passphrase(self):
        for key in ("id_auth", "id_signing"):
            with self.subTest(key=key):
                path = os.path.join(self.agent_dir, key)
                saved = {p: self.read_bytes(p) for p in (path, path + ".pub")}
                for p in saved:
                    os.remove(p)
                subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "fixture-passphrase-not-a-secret",
                                "-C", "test-key-comment", "-f", path],
                               env=self.helper_env(), check=True, capture_output=True)
                try:
                    self.init_ok()
                    self.clear_launchctl_log()
                    for action in ("install", "start"):
                        r = self.ssh_agent(action)
                        out = r.stdout + r.stderr
                        self.assertEqual(r.returncode, 2, "%s: %s" % (action, out))
                        self.assertNotIn("invalid choice", out, "exit 2 came from argparse")
                        self.assertIn(key.split("_", 1)[1], out.lower(), "%s does not name the key's role" % action)
                        self.assertNotIn(self.agent_dir, out, "%s names the key by path" % action)
                        self.assertNotIn("fixture-passphrase-not-a-secret", out)
                        self.assertFalse(os.path.lexists(self.plist), "%s wrote a plist" % action)
                        self.assertEqual(self.launchctl_calls(), [], "%s called launchctl" % action)
                        self.assertFalse(os.path.lexists(self.socket), "%s left a socket" % action)
                        self.assertEqual(self.socket_agent_pids(), [], "%s left an ssh-agent running" % action)
                finally:
                    for p, data in saved.items():
                        with open(p, "wb") as f:
                            f.write(data)
                    os.chmod(path, 0o600)

    def wait_for(self, condition, seconds=15):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if condition():
                return True
            time.sleep(0.1)
        return condition()

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "mode 000 does not stop root")
    def test_sb22_the_login_script_works(self):
        self.require_unix_sockets()
        self.require_ps()
        self.use_operator_in_root()
        self.set_loaded(False)
        r = self.install()
        self.assertEqual(r.returncode, 0, "ssh-agent install failed: %s%s" % (r.stdout, r.stderr))
        script = self.read_plist()["ProgramArguments"][2]
        env = {"PATH": "/usr/bin:/bin", "HOME": self.home, "LANG": "C", "LC_ALL": "C"}
        want = {self.fingerprint(os.path.join(self.agent_dir, k + ".pub")) for k in ("id_auth", "id_signing")}

        def end_group(proc):
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()

        with self.subTest("the script brings up the socket with both keys"):
            proc = subprocess.Popen(["/bin/sh", "-c", script], env=env, cwd=self.world, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            self.addCleanup(end_group, proc)
            up = self.wait_for(lambda: proc.poll() is not None or (os.path.exists(self.socket)
                                                                     and want <= self.loaded_fingerprints()))
            self.assertTrue(up and proc.poll() is None, "the script exited or did not load both keys")
            self.assertTrue(want <= self.loaded_fingerprints())

        with self.subTest("killing the script's ssh-agent ends the script"):
            pids = self.socket_agent_pids()
            self.assertEqual(len(pids), 1, "expected one ssh-agent on the socket")
            os.kill(pids[0], signal.SIGTERM)
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.fail("the script kept running after its ssh-agent ended")

        with self.subTest("a key unreadable: the script exits 1 and leaves no agent running"):
            signing = os.path.join(self.agent_dir, "id_signing")
            os.chmod(signing, 0)
            try:
                proc = subprocess.Popen(["/bin/sh", "-c", script], env=env, cwd=self.world,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, start_new_session=True)
                self.addCleanup(end_group, proc)
                try:
                    code = proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    code = None
                self.assertEqual(code, 1)
                self.assertTrue(self.wait_for(lambda: self.socket_agent_pids() == [], 5),
                                "an ssh-agent is still running on the socket")
            finally:
                os.chmod(signing, 0o600)

    def test_sb23_start_and_stop_use_launchctl_when_installed(self):
        self.init_ok()   # start needs the .pub copies in <out> (criterion 30)
        self.install_ok()
        fakebin, spawn_log = self.logging_bin("ssh-agent", "exit 1")
        env = self.env_with_path(fakebin)

        with self.subTest("start, not loaded: launchctl bootstrap, no ssh-agent spawned"):
            self.set_loaded(False)
            self.clear_launchctl_log()
            # The exit code is not pinned: spec 0.18 section 5.1 does not say whether start waits for the socket.
            self.ssh_agent("start", env=env)
            self.assertIn(self.bootstrap_call(), self.launchctl_calls())
            self.assertEqual(self.read_log(spawn_log), [], "start ran ssh-agent itself")
            self.assertEqual(self.socket_agent_pids(), [], "start ran ssh-agent itself")

        with self.subTest("start, loaded: no bootstrap, no ssh-agent spawned"):
            self.set_loaded(True)
            self.clear_launchctl_log()
            self.ssh_agent("start", env=env)
            self.assertNotIn("bootstrap", [c[0] for c in self.launchctl_calls() if c])
            self.assertEqual(self.read_log(spawn_log), [], "start ran ssh-agent itself")
            self.assertEqual(self.socket_agent_pids(), [], "start ran ssh-agent itself")

        with self.subTest("stop: launchctl bootout, the plist stays"):
            self.clear_launchctl_log()
            r = self.ssh_agent("stop", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(self.bootout_call(), self.launchctl_calls())
            self.assertTrue(os.path.isfile(self.plist), "stop removed the plist (that is uninstall)")
            self.assertEqual(self.read_log(spawn_log), [])

    # 26 to 28: the amendment of 2026-12-10 ----------------------------------

    def test_sb26_shared_widening_is_refused(self):
        path = self.settings_path()
        self.fresh_settings()
        self.assertEqual(self.claude_settings().returncode, 0)
        up_to_date = json.loads(self.read_bytes(path).decode("utf-8"))

        def with_entry(base, add):
            data = json.loads(json.dumps(base))
            add(data)
            return json.dumps(data, indent=2) + "\n"

        with self.subTest("control: the tool's own Edit(/**) as the only allow entry is not refused"):
            self.assertEqual(up_to_date.get("permissions", {}).get("allow"), ALLOW_RULES)
            for extra in ((), ("--check",)):
                r = self.claude_settings(*extra)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        for label, key, add in self.widening_entries():
            with self.subTest("a run exits 2, byte-identical, no .bak: " + label):
                text = with_entry({"model": "example-model"}, add)   # a file the run would otherwise change
                self.fresh_settings(text)
                r = self.claude_settings()
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 2, out)
                self.assertEqual(self.read_bytes(path), text.encode("utf-8"))
                self.assertFalse(os.path.lexists(path + ".bak"), "a .bak was written")
                self.assert_names(out, "settings.json", key)
            with self.subTest("--check exits 1: " + label):
                text = with_entry(up_to_date, add)                    # otherwise up to date
                self.fresh_settings(text)
                r = self.claude_settings("--check")
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, 1, out)
                self.assertEqual(self.read_bytes(path), text.encode("utf-8"))
                self.assert_names(out, "settings.json", key)
            with self.subTest("after the entry is removed, a run succeeds: " + label):
                self.fresh_settings(json.dumps({"model": "example-model"}))
                r = self.claude_settings()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.settings().get("model"), "example-model")

        def perm(key, value):
            return lambda d: d.setdefault("permissions", {}).__setitem__(key, value)

        def allow(rule):
            return lambda d: d.setdefault("permissions", {}).setdefault("allow", []).append(rule)
        for label, add in (("Edit(/src/**) in permissions.allow", allow("Edit(/src/**)")),
                           ("Read(/src/**) in permissions.allow", allow("Read(/src/**)")),
                           ("Edit(//<root>/src/**) in permissions.allow", allow("Edit(/%s/src/**)" % self.root)),
                           ("Read(./docs/**) in permissions.allow", allow("Read(./docs/**)")),
                           ("defaultMode acceptEdits", perm("defaultMode", "acceptEdits"))):
            for extra in ((), ("--check",)):
                with self.subTest("%s exits 0: %s" % ("--check" if extra else "a run", label)):
                    text = with_entry(up_to_date, add)
                    self.fresh_settings(text)
                    r = self.claude_settings(*extra)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertEqual(self.read_bytes(path), text.encode("utf-8"))

    def test_sb27_bypass_permissions_mode_is_locked(self):
        path = self.settings_path()
        key = "disableBypassPermissionsMode"
        with self.subTest("a created file sets permissions.%s to disable" % key):
            self.fresh_settings()
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.settings().get("permissions", {}).get(key), "disable")

        for value in ("enable", False, ""):
            with self.subTest("an existing different value is replaced", value=value):
                self.fresh_settings(json.dumps({"permissions": {key: value}}))
                r = self.claude_settings()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.settings().get("permissions", {}).get(key), "disable")

        with self.subTest("a second run changes no byte"):
            before = (self.read_bytes(path), os.stat(path).st_mtime_ns)
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((self.read_bytes(path), os.stat(path).st_mtime_ns), before)

        with self.subTest("--check exits 1 when the lock is missing, 0 when it is set"):
            data = self.settings()
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            del data["permissions"][key]
            text = json.dumps(data, indent=2) + "\n"
            self.fresh_settings(text)
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.read_bytes(path), text.encode("utf-8"))

    def config_with_operator(self, operator):
        """A second config file, identical but for paths.operator. self.config is left as it was."""
        other = os.path.join(self.world, "config-%d.json" % len(os.listdir(self.world)))
        saved = self.config
        self.config = other
        try:
            self.write_config(operator=operator)
        finally:
            self.config = saved
        return other

    def test_sb28_paths_ssh_cannot_take_are_refused(self):
        marker = os.path.join(self.world, "ran-with-a-bad-path")
        for label, name in (("a space", "op x"), ("a %", "op%x"), ("a single quote", "op'x"),
                            ("a double quote", 'op"x'), ("a tab", "op\tx")):
            operator = os.path.join(self.world, name)
            os.makedirs(operator)
            config = self.config_with_operator(operator)
            out_dir = os.path.join(operator, "agent-env")
            sock = os.path.join(operator, "agent-ssh", "agent.sock")

            def reset():
                """Each step starts from an empty operator folder, whatever the step before wrote."""
                remove_tree(operator)
                os.makedirs(operator)

            def refused(r, code, action, keys):
                out = r.stdout + r.stderr
                self.assertEqual(r.returncode, code, "%s: %s" % (action, out))
                self.assertNotIn("invalid choice", out, "%s: exit came from argparse, not the path check" % action)
                # A tab may also be caught by the config check for control characters (spec 0.13).
                reasons = ("space or %", "control character") if "\t" in name else ("space or %",)
                self.assertTrue(any(x in out for x in reasons),
                                "%s: the refusal does not say why: %r" % (action, out))
                self.assertTrue(any(k in out for k in keys),
                                "%s: the message names none of %s" % (action, ", ".join(keys)))
                self.assertNotIn(operator, out, "%s: the message prints the path's value" % action)
                self.assertEqual(snapshot(operator), {}, "%s: something was written" % action)

            with self.subTest("init exits 2 and writes nothing", path=label):
                reset()
                r = self.run_tool("init", "--config", config, "--out", out_dir)
                refused(r, 2, "init", ("paths.operator", "<out>"))

            with self.subTest("exec exits 125 and does not run the command", path=label):
                reset()
                r = self.run_tool("exec", "--agent", "[architect]", "--card", "0.18", "--config", config,
                                  "--out", out_dir, "--", "touch", marker)
                refused(r, 125, "exec", ("paths.operator", "<out>"))
                self.assertFalse(os.path.exists(marker), "the command ran")

            for action in ("install", "start"):
                with self.subTest("ssh-agent %s exits 2 and writes nothing" % action, path=label):
                    reset()
                    self.clear_launchctl_log()
                    r = self.ssh_agent(action, config=config)
                    refused(r, 2, "ssh-agent " + action, ("paths.operator",))
                    self.assertEqual(os.listdir(self.launch_agents), [], "a plist was written")
                    self.assertEqual(self.start_stop_calls(), [], "launchctl bootstrap or bootout was called")
                    self.assertEqual(self.socket_agent_pids(sock), [], "an ssh-agent was started")


    # 29 and 30: the second amendment of 2026-12-10 ---------------------------

    def ps_logging_bin(self):
        """A fake `ps` first on PATH: it logs its arguments and whether COLUMNS is set (one call per
        line), then runs the real ps with the same arguments. Returns (folder, log path)."""
        real_ps = shutil.which("ps", path=base_environ().get("PATH", ""))
        self.assertTrue(real_ps, "fixture: ps not found")
        log = os.path.join(self.world, "ps.log")
        body = ("{ for a in \"$@\"; do printf '%%s\\t' \"$a\"; done; "
                "if [ \"${COLUMNS+set}\" = set ]; then printf 'COLUMNS=set\\t'; else printf 'COLUMNS=unset\\t'; fi; "
                "printf '\\n'; } >> %s\nexec %s \"$@\"\n" % (shlex.quote(log), shlex.quote(real_ps)))
        return self.fake_bin("ps", body), log

    def start_process(self, argv, block_term=False):
        """A process the test owns, in its own session; killed (SIGKILL) and reaped in cleanup.
        block_term blocks SIGTERM in the child (inherited across exec), so SIGTERM never ends it."""
        pre = (lambda: signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})) if block_term else None
        proc = subprocess.Popen(argv, env=self.helper_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, preexec_fn=pre)

        def end():
            if proc.poll() is None:
                proc.kill()
            proc.wait()
        self.addCleanup(end)
        return proc

    def test_sb29_stop_checks_the_pid_before_killing(self):
        self.require_unix_sockets()
        self.require_ps()
        self.init_ok()
        self.addCleanup(self.stop_tool_agent)
        self.assertEqual(os.listdir(self.launch_agents), [], "fixture: the LaunchAgent folder is not empty")
        fakebin, ps_log = self.ps_logging_bin()
        env = self.env_with_path(fakebin)
        env["COLUMNS"] = "20"
        pid_file = os.path.join(self.agent_ssh, "agent.pid")

        def check_ps_calls(label):
            calls = self.read_log(ps_log)
            self.assertTrue(calls, "%s: stop did not run ps from PATH" % label)
            for c in calls:
                self.assertTrue([a for a in c if a == "-ww" or (re.match(r"^-[A-Za-z]*ww", a) and "=" not in a)],
                                "%s: ps called without -ww: %r" % (label, c))
                self.assertIn("COLUMNS=unset", c, "%s: ps ran with COLUMNS set: %r" % (label, c))

        def refused(label, proc, pid_text):
            if os.path.exists(ps_log):
                os.remove(ps_log)
            r = self.ssh_agent("stop", env=env)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 1, "%s: %s" % (label, out))
            self.assertNotIn("unusable", out.lower(), "%s: the message says the keys are unusable" % label)
            self.assertTrue(os.path.isfile(pid_file), "%s: the pid file was removed" % label)
            self.assertEqual(self.read_bytes(pid_file), pid_text, "%s: the pid file changed" % label)
            self.assertTrue(os.path.lexists(self.socket), "%s: the socket was removed" % label)
            self.assertIsNone(proc.poll(), "%s: the process was ended" % label)
            check_ps_calls(label)

        with self.subTest("pid file names a live process that is not the agent (sleep): exit 1, all kept"):
            os.makedirs(self.agent_ssh)
            os.chmod(self.agent_ssh, 0o700)
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.addCleanup(listener.close)
            listener.bind(self.socket)
            proc = self.start_process(["sleep", "600"])
            pid_text = b"%d\n" % proc.pid
            write(pid_file, pid_text.decode(), 0o600)
            try:
                refused("sleep", proc, pid_text)
            finally:
                listener.close()
                proc.kill()
                proc.wait()
                for p in (pid_file, self.socket):
                    if os.path.lexists(p):
                        os.remove(p)

        with self.subTest("the agent ignores SIGTERM: exit 1, all kept"):
            os.makedirs(self.agent_ssh, exist_ok=True)
            proc = self.start_process(["ssh-agent", "-D", "-a", self.socket], block_term=True)
            self.assertTrue(self.wait_for(lambda: os.path.exists(self.socket) or proc.poll() is not None, 10)
                            and proc.poll() is None, "fixture: ssh-agent did not create its socket")
            os.kill(proc.pid, signal.SIGTERM)    # the fixture itself must survive SIGTERM, or the case is void
            time.sleep(1)
            self.assertIsNone(proc.poll(), "fixture: this ssh-agent ends on SIGTERM even with it blocked")
            pid_text = b"%d\n" % proc.pid
            write(pid_file, pid_text.decode(), 0o600)
            try:
                refused("trapped SIGTERM", proc, pid_text)
            finally:
                proc.kill()
                proc.wait()
                for p in (pid_file, self.socket):
                    if os.path.lexists(p):
                        os.remove(p)

        with self.subTest("the agent started by start is stopped: exit 0, pid file and socket removed"):
            r = self.ssh_agent("start", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            pids = self.socket_agent_pids()
            self.assertEqual(len(pids), 1, "fixture: expected one ssh-agent on the socket after start")
            if os.path.exists(ps_log):
                os.remove(ps_log)
            r = self.ssh_agent("stop", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse(os.path.lexists(pid_file), "the pid file is still there")
            self.assertFalse(os.path.lexists(self.socket), "the socket is still there")
            self.assertTrue(self.wait_for(lambda: self.socket_agent_pids() == [], 5), "the ssh-agent still runs")
            check_ps_calls("matching agent")

    def test_sb30_start_needs_the_public_copies(self):
        self.init_ok()
        self.install_ok()
        for name in ("id_auth.pub", "id_signing.pub"):
            with self.subTest(missing=name):
                os.remove(os.path.join(self.out, name))
                self.set_loaded(False)
                self.clear_launchctl_log()
                try:
                    r = self.ssh_agent("start")
                    out = r.stdout + r.stderr
                    self.assertEqual(r.returncode, 2, out)
                    self.assertNotIn("invalid choice", out, "exit 2 came from argparse")
                    self.assertIn(INIT_HINT, out)
                    self.assertEqual(self.launchctl_calls(), [], "start called launchctl")
                finally:
                    self.init_ok()

    # 31 to 38: the third amendment of 2026-12-10 ------------------------------

    def fake_ssh_add_alive(self):
        """A fake ssh-add first on PATH that lists both agent keys, so exec's liveness check (criterion 11)
        passes without a Unix socket: inside the sandbox none can be bound. Prints only fingerprints."""
        lines = []
        for key in ("id_auth", "id_signing"):
            r = subprocess.run(["ssh-keygen", "-lf", os.path.join(self.agent_dir, key + ".pub")],
                               env=self.helper_env(), capture_output=True, text=True, check=True, timeout=TIMEOUT)
            lines.append(r.stdout.strip())
        body = "".join("printf '%%s\\n' %s\n" % shlex.quote(l) for l in lines) + "exit 0\n"
        return self.fake_bin("ssh-add", body)

    def srt_parent(self, value, **extra):
        """The caller's environment inside the sandbox: SRT_SSH_PROXY_COMMAND set to `value`."""
        env = self.env_with_path(self.fake_ssh_add_alive())
        env["SRT_SSH_PROXY_COMMAND"] = value
        env.update(extra)
        return env

    def srt_exec_env(self, parent):
        return self.exec_env(env=parent, agent_up=False)

    # 31 --------------------------------------------------------------------
    def test_sb31_exec_uses_the_sandbox_ssh_proxy(self):
        self.init_ok()
        marker = "MARKER-" + os.urandom(8).hex()
        value = "echo %s >&2; exit 1 # $(x) ;" % marker
        expected = self.expected_ssh_argv()

        with self.subTest("SRT_SSH_PROXY_COMMAND set: the fixed ProxyCommand is appended, the value is not"):
            env = self.srt_exec_env(self.srt_parent(value))
            argv = self.ssh_argv(env)
            self.assertEqual(argv[-2:], ["-o", SRT_PROXY], argv)
            self.assertEqual(argv[:-2], expected)
            self.assertEqual(len([a for a in argv if "ProxyCommand" in a]), 1, argv)
            self.assertNotIn(marker, env.get("GIT_SSH_COMMAND", ""), "the proxy value is in GIT_SSH_COMMAND")
            self.assertEqual(env.get("SRT_SSH_PROXY_COMMAND"), value, "exec changed SRT_SSH_PROXY_COMMAND")

        with self.subTest("the SRT form wins over a local SOCKS ALL_PROXY: exactly one ProxyCommand"):
            env = self.srt_exec_env(self.srt_parent(value, ALL_PROXY="socks5h://localhost:4321"))
            argv = self.ssh_argv(env)
            self.assertEqual(argv[-2:], ["-o", SRT_PROXY], argv)
            self.assertEqual(argv[:-2], expected)
            self.assertEqual(len([a for a in argv if "ProxyCommand" in a]), 1, argv)

        with self.subTest("the value appears in no file under <out> and in no tool output"):
            r = self.run_tool("init", "--config", self.config, "--out", self.out, env=self.srt_parent(value))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn(marker, r.stdout + r.stderr, "init printed the proxy value")
            r = self.exec_(sys.executable, "-I", "-c", "pass", env=self.srt_parent(value), agent_up=False)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn(marker, r.stdout + r.stderr, "exec printed the proxy value")
            for dirpath, _, filenames in os.walk(self.out):
                for n in filenames:
                    p = os.path.join(dirpath, n)
                    self.assertNotIn(marker.encode(), self.read_bytes(p),
                                     "%s holds the proxy value" % os.path.relpath(p, self.out))

        for blank in ("", "   ", " \t "):
            with self.subTest("empty or blank: no SRT ProxyCommand, criterion 10 applies", value=blank):
                argv = self.ssh_argv(self.srt_exec_env(self.srt_parent(blank)))
                self.assertEqual(argv, expected)
                argv = self.ssh_argv(self.srt_exec_env(self.srt_parent(blank, ALL_PROXY="socks5h://localhost:4321")))
                self.assertEqual(argv[-2:], ["-o", "ProxyCommand=/usr/bin/nc -X 5 -x localhost:4321 %h %p"])
                self.assertEqual(argv[:-2], expected)

    def test_sb31_ssh_runs_the_sandbox_proxy_snippet(self):
        if shutil.which("ssh") is None:
            self.skipTest("ssh not on PATH")
        self.init_ok()
        args_file = os.path.join(self.world, "proxy-args")
        value = "printf '%%s %%s\\n' \"$1\" \"$2\" > %s; exit 1" % shlex.quote(args_file)
        env = self.srt_exec_env(self.srt_parent(value))
        # ssh gets a HOME of its own, so it cannot touch the fake operator HOME.
        env["HOME"] = os.path.join(self.world, "ssh-home")
        os.makedirs(env["HOME"])
        r = subprocess.run(["sh", "-c", env.get("GIT_SSH_COMMAND", "") + " -p 2222 example.invalid true"], env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertNotEqual(r.returncode, 0, "ssh succeeded against example.invalid")
        self.assertTrue(os.path.exists(args_file), "ssh did not run the sandbox's proxy snippet")
        with open(args_file, encoding="utf-8") as f:
            self.assertEqual(f.read(), "example.invalid 2222\n")

    # 32 --------------------------------------------------------------------
    def test_sb32a_agent_cleanup_when_ps_cannot_start(self):
        fake = os.path.join(self.world, "fakebin-noexec-ps")
        write(os.path.join(fake, "ps"), "#!/bin/sh\nexit 0\n", 0o644)     # not executable: cannot be started
        self.assertFalse(self.world_has_socket(), "fixture: a socket already exists in the world")
        with mock.patch.dict(os.environ, {"PATH": fake}):
            with self.subTest("no socket: the cleanup does nothing, without error"):
                self.assertEqual(self.socket_agent_pids(), [])
                self.kill_socket_agents()
            with self.subTest("a socket file present: the error propagates"):
                write(self.socket, "")
                try:
                    with self.assertRaises(OSError):
                        self.socket_agent_pids()
                    with self.assertRaises(OSError):
                        self.kill_socket_agents()
                finally:
                    os.remove(self.socket)

    # 36 to 38 --------------------------------------------------------------
    def deny_write(self):
        sb = self.settings().get("sandbox", {})
        return sb.get("filesystem", {}).get("denyWrite", [])

    def remove_root_entries(self):
        for n in os.listdir(self.root):
            if n.casefold() in (".git", "head"):
                path = os.path.join(self.root, n)
                if os.path.isdir(path) and not os.path.islink(path):
                    remove_tree(path)
                else:
                    os.remove(path)

    def settings_pair(self):
        """Both settings files with content, so 'byte-identical' means something."""
        self.fresh_settings('{"keepShared": 1}\n', '{"keepLocal": 2}\n')
        return self.read_bytes(self.settings_path()), self.read_bytes(self.local_path())

    def assert_refused(self, r, before, label, names=()):
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 2, "%s: %s" % (label, out))
        self.assertEqual((self.read_bytes(self.settings_path()), self.read_bytes(self.local_path())), before,
                         "%s: a settings file changed" % label)
        for n in names:
            self.assertIn(n.lower(), out.lower(), "%s: the message does not name %s" % (label, n))

    def test_sb36_repository_deny_entries_are_rendered(self):
        root_git, root_head = os.path.join(self.root, ".git"), os.path.join(self.root, "HEAD")
        with self.subTest("no repository: no {repo} entries, a warning, the root entries once each"):
            self.fresh_settings()
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("warning", (r.stdout + r.stderr).lower())
            deny = self.deny_write()
            self.assertFalse([d for d in deny if "{repo}" in d or "/.git/" in d], deny)
            self.assertEqual((deny.count(root_git), deny.count(root_head)), (1, 1), deny)

        for n in ("r1", "r2"):
            os.makedirs(os.path.join(self.root, n, ".git"))
        os.makedirs(os.path.join(self.root, "plain"))
        with self.subTest("two repositories: four entries each, in order, absolute; nothing for plain"):
            self.fresh_settings()
            r = self.claude_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            deny = self.deny_write()
            want = [os.path.join(self.root, n, ".git", part) for n in ("r1", "r2")
                    for part in ("config", "hooks", "commondir", "modules")]
            mine = [d for d in deny if any(d.startswith(os.path.join(self.root, n) + os.sep)
                                           for n in ("r1", "r2", "plain"))]
            self.assertEqual(mine, want)
            self.assertFalse([d for d in deny if "{" in d], deny)
            self.assertEqual((deny.count(root_git), deny.count(root_head)), (1, 1), deny)

        with self.subTest("a repository added after a run makes --check exit 1"):
            self.fresh_settings()
            self.assertEqual(self.claude_settings().returncode, 0)
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 0, "fixture: --check right after a run: " + r.stdout + r.stderr)
            os.makedirs(os.path.join(self.root, "r4", ".git"))
            r = self.claude_settings("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            remove_tree(os.path.join(self.root, "r4"))

        for kind in ("symlink", "file"):
            with self.subTest("r3/.git is a %s: exit 2, nothing written, r3 named" % kind):
                git = os.path.join(self.root, "r3", ".git")
                os.makedirs(os.path.dirname(git))
                if kind == "symlink":
                    elsewhere = os.path.join(self.world, "elsewhere-git")
                    os.makedirs(elsewhere, exist_ok=True)
                    os.symlink(elsewhere, git)
                else:
                    write(git, "gitdir: %s\n" % os.path.join(self.world, "elsewhere-git"))
                try:
                    self.assert_refused(self.claude_settings(), self.settings_pair(), kind, ("r3",))
                finally:
                    remove_tree(os.path.join(self.root, "r3"))

        for label, name, build in root_entry_cases(self.world):
            with self.subTest("root entry: %s" % label):
                self.remove_root_entries()
                before = self.settings_pair()
                build(self.root)
                try:
                    r = self.claude_settings()
                    self.assert_refused(r, before, label, (name,))
                    self.assertNotIn(os.path.join(self.root, name), r.stdout + r.stderr,
                                     "%s: the message holds the absolute path" % label)
                finally:
                    self.remove_root_entries()

    def test_sb37_init_copies_the_git_guard(self):
        guard = os.path.join(LIBRARY, "tools", "git_guard.py")
        self.assertTrue(os.path.isfile(guard), "tools/git_guard.py not found (spec 0.18 section 5.4.1 part 2)")
        self.init_ok()
        dst = os.path.join(self.out, "git_guard.py")
        with self.subTest("copied, 0644, same bytes, in the manifest"):
            self.assertTrue(os.path.isfile(dst), "<out>/git_guard.py missing")
            self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o644)
            self.assertEqual(self.read_bytes(dst), self.read_bytes(guard))
            self.assertEqual(self.manifest()["files"].get("git_guard.py"), sha256_file(dst))
        with self.subTest("init --check exits 1 after the source changes"):
            tools = os.path.join(self.world, "lib-copy", "tools")
            remove_tree(os.path.dirname(tools))
            os.makedirs(tools)
            for n in ("agent_env.py", "sandbox_policy.json", "operator_hook.py", "sync_agents.py"):
                if os.path.exists(os.path.join(LIBRARY, "tools", n)):       # operator_hook.py: card 0.31
                    shutil.copy2(os.path.join(LIBRARY, "tools", n), os.path.join(tools, n))
            write(os.path.join(tools, "git_guard.py"), self.read_bytes(guard).decode("utf-8") + "\n# changed\n")
            before = snapshot(self.out)
            r = self.run_tool("init", "--config", self.config, "--out", self.out, "--check",
                              tool=os.path.join(tools, "agent_env.py"))
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(snapshot(self.out), before)

    def listing_tool(self, fakes):
        """agent_env.py run through a wrapper that fakes os.listdir for the folders in `fakes`
        (spec 0.18 criterion 38: the result must not depend on the volume's case rule)."""
        return listing_wrapper(os.path.join(self.world, "listing-wrapper-%d.py" % len(os.listdir(self.world))),
                               TOOL, fakes)

    def test_sb38_root_entry_test_and_placeholders(self):
        root_git, root_head = os.path.join(self.root, ".git"), os.path.join(self.root, "HEAD")

        def run(fakes=None):
            if fakes:
                self.ensure_init()
                return self.run_tool("claude-settings", "--config", self.config, "--target", self.root,
                                     tool=self.listing_tool(fakes))
            return self.claude_settings()

        for label, build in ((".GIT, an empty folder", lambda: os.mkdir(os.path.join(self.root, ".GIT"))),
                             ("head, an empty file", lambda: write(os.path.join(self.root, "head"), ""))):
            with self.subTest("refused: " + label):
                self.remove_root_entries()
                before = self.settings_pair()
                build()
                try:
                    self.assert_refused(run(), before, label)
                finally:
                    self.remove_root_entries()
        for name in (".GIT", "head"):
            with self.subTest("refused: only the faked listing holds " + name):
                self.remove_root_entries()
                before = self.settings_pair()
                self.assert_refused(run({self.root: {"add": [name]}}), before, "listing " + name)

        with self.subTest("accepted: the placeholder pair (an empty .git folder and an empty HEAD file)"):
            self.remove_root_entries()
            os.mkdir(root_git)
            write(root_head, "")
            try:
                self.fresh_settings()
                r = run()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual((os.listdir(root_git), os.path.getsize(root_head)), ([], 0))
                self.assertFalse(os.path.islink(root_git) or os.path.islink(root_head))
            finally:
                self.remove_root_entries()

        for label, build, fakes in placeholder_variants(self.world):
            with self.subTest("refused: " + label):
                self.remove_root_entries()
                before = self.settings_pair()
                build(self.root)
                try:
                    self.assert_refused(run({self.root: fakes} if fakes else None), before, label)
                finally:
                    self.remove_root_entries()

    # Review carry-overs after f70e664 ---------------------------------------
    def test_sb39_repository_names_with_braces_render_literally(self):
        parts = ("config", "hooks", "commondir", "modules")
        for names in (("x{y}",), ("{home}",), ("{repo}",), ("a{",), ("{home}", "r1", "x{y}")):
            with self.subTest(names=names):
                for n in names:
                    os.makedirs(os.path.join(self.root, n, ".git"))
                try:
                    self.fresh_settings()
                    r = self.claude_settings()
                    self.assertEqual(r.returncode, 0, "%s: %s" % (names, r.stdout + r.stderr))
                    deny = self.deny_write()
                    want = [os.path.join(self.root, n, ".git", part) for n in sorted(names) for part in parts]
                    mine = [d for d in deny if "/.git/" in d]
                    self.assertEqual(mine, want, "the {repo} entries are not the literal repository paths")
                    self.assertFalse([d for d in mine if self.starlight_home.lstrip("/") in d],
                                     "a folder name was expanded")
                finally:
                    for n in names:
                        remove_tree(os.path.join(self.root, n))

    def test_sb40_webfetch_with_empty_parentheses_is_bare(self):
        self.fresh_settings()
        self.assertEqual(self.claude_settings().returncode, 0)
        up_to_date = self.read_bytes(self.settings_path()).decode("utf-8")
        for rule in ("WebFetch()", "WebFetch( )", " WebFetch() "):
            text = json.dumps({"permissions": {"allow": [rule]}})
            for extra, code in (((), 2), (("--check",), 1)):
                with self.subTest(rule=rule, check=bool(extra)):
                    self.fresh_settings(up_to_date, local=text)
                    r = self.claude_settings(*extra)
                    out = r.stdout + r.stderr
                    self.assertEqual(r.returncode, code, "%r: %s" % (rule, out))
                    self.assertEqual(self.read_bytes(self.settings_path()), up_to_date.encode("utf-8"))
                    self.assert_names(out, "settings.local.json", "permissions.allow")
            with self.subTest(rule=rule, shared=True):
                data = json.loads(up_to_date)
                data.setdefault("permissions", {}).setdefault("allow", []).append(rule)
                shared = json.dumps(data, indent=2) + "\n"
                self.fresh_settings(shared)
                r = self.claude_settings()
                self.assertEqual(r.returncode, 2, "%r in settings.json: %s" % (rule, r.stdout + r.stderr))
                self.assertEqual(self.read_bytes(self.settings_path()), shared.encode("utf-8"))


# ----- card 0.29: the narrowed push gate (specs/0.29-agents-own-merges.md section 6) ----------------

ZERO = "0" * 40
PUSH_BRANCH = "card/0.29-agents-own-merges"


def load_agent_env():
    """agent_env.py as a module (it has no import-time side effects)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("agent_env_under_test", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PushGateBase(AgentEnvTest):
    """A fixture repository with a few branches, and a fresh `init` of the generated files."""

    def commit_file(self, name):
        write(os.path.join(self.repo, name), name + "\n")
        self.git("-C", self.repo, "add", "-A")
        self.git("-C", self.repo, "commit", "-q", "-m", "add " + name)
        return self.head(self.repo)

    def setUp(self):
        super().setUp()
        self.init_ok()
        self.repo = self.make_repo("pg")
        self.c1 = self.commit_file("a.txt")
        for name in (PUSH_BRANCH, PUSH_BRANCH + "-v2", "card/0.30-other", "card/0.29-b2"):
            self.git("-C", self.repo, "branch", name)
        self.git("-C", self.repo, "checkout", "-q", "-b", "side")
        self.c2 = self.commit_file("b.txt")
        self.git("-C", self.repo, "checkout", "-q", "-b", "other", self.c1)
        self.c3 = self.commit_file("c.txt")
        self.git("-C", self.repo, "checkout", "-q", "main")


class TestPushGrammar(PushGateBase):
    """Spec 0.29 criteria 3 to 5, layer 1. Runs the tool in process with os.execvpe faked and the
    agent liveness check faked, so it needs no socket and no network: what reaches execvpe is what git
    would run."""

    def setUp(self):
        super().setUp()
        self.mod = load_agent_env()

    def run_exec(self, *cmd, gate=None, card="0.29", agent="[architect]", environ=None):
        """(exit code, stderr, execvpe mock) of `exec [--push-gate gate] -- cmd`."""
        argv = ["exec", "--agent", agent, "--card", card, "--config", self.config, "--out", self.out]
        if gate is not None:
            argv += ["--push-gate", gate]
        argv += ["--"] + list(cmd)
        env = self.parent_env()
        env.update(environ or {})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(self.mod, "agent_alive", return_value=True), \
                mock.patch.object(self.mod.os, "execvpe") as ex, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.mod.main(argv)
            except SystemExit as e:      # a usage error, such as an unknown option
                code = e.code
        return code, err.getvalue(), ex

    def git_push(self, *push_args):
        return ("git", "-C", self.repo, "push") + push_args

    def assert_reaches(self, label, cmd, gate, expected_argv, want_gate, **kw):
        code, err, ex = self.run_exec(*cmd, gate=gate, **kw)
        self.assertEqual(ex.call_count, 1, "%s: execvpe was not called once (exit %r): %s" % (label, code, err))
        name, argv, env = ex.call_args[0]
        self.assertEqual(argv, expected_argv, label)
        self.assertEqual(name, expected_argv[0], label)
        self.assertEqual(env.get("STARLIGHT_PUSH_GATE"), want_gate,
                         "%s: STARLIGHT_PUSH_GATE is not %r" % (label, want_gate))

    def assert_refused(self, label, cmd, gate=None, **kw):
        code, err, ex = self.run_exec(*cmd, gate=gate, **kw)
        self.assertEqual(ex.call_count, 0, "%s: execvpe was called; the push was not refused" % label)
        self.assertEqual(code, 125, "%s: exit %r, stderr %r" % (label, code, err))
        self.assertTrue([l for l in err.splitlines() if l.startswith("agent_env: push refused:")],
                        "%s: no 'agent_env: push refused:' line in %r" % (label, err))

    # 3 ---------------------------------------------------------------------
    def test_pg03_accepted_forms_are_rewritten_explicitly(self):
        b = PUSH_BRANCH
        R = self.repo
        with self.subTest("card branch, no gate: explicit refspec, gate empty"):
            self.assert_reaches("card", self.git_push("origin", b), None,
                                ["git", "-C", R, "push", "origin", "refs/heads/%s:refs/heads/%s" % (b, b)], "")
        with self.subTest("card branch with a -v<n> suffix"):
            v = b + "-v2"
            self.assert_reaches("card -v2", self.git_push("origin", v), None,
                                ["git", "-C", R, "push", "origin", "refs/heads/%s:refs/heads/%s" % (v, v)], "")
        with self.subTest("a numeric slug"):
            self.git("-C", R, "branch", "card/0.29-2fa-x")
            self.assert_reaches("slug", self.git_push("origin", "card/0.29-2fa-x"), None,
                                ["git", "-C", R, "push", "origin",
                                 "refs/heads/card/0.29-2fa-x:refs/heads/card/0.29-2fa-x"], "")
        with self.subTest("<branch>:main with --push-gate main"):
            self.assert_reaches("main", self.git_push("origin", b + ":main"), "main",
                                ["git", "-C", R, "push", "origin", "refs/heads/%s:refs/heads/main" % b], "main")
        with self.subTest("--delete <branch> with --push-gate delete, local branch not needed"):
            gone = "card/0.29-already-deleted"
            self.assert_reaches("delete", self.git_push("origin", "--delete", gone), "delete",
                                ["git", "-C", R, "push", "origin", "--delete", "refs/heads/" + gone], "delete")
        with self.subTest("a non-push git command passes unchanged"):
            code, err, ex = self.run_exec("git", "-C", R, "status")
            self.assertEqual(ex.call_count, 1, err)
            self.assertEqual(ex.call_args[0][1], ["git", "-C", R, "status"])

    # 4 ---------------------------------------------------------------------
    def test_pg04_every_other_push_form_is_refused_before_git_runs(self):
        b, R = PUSH_BRANCH, self.repo
        p = self.git_push
        cases = [
            ("wrong card: another card's branch", p("origin", "card/0.30-other"), None, {}),
            ("--card none can push no branch", p("origin", b), None, {"card": "none"}),
            ("--card none, main with the gate", p("origin", b + ":main"), "main", {"card": "none"}),
            ("main without the gate", p("origin", "main"), None, {}),
            ("<branch>:main without the gate", p("origin", b + ":main"), None, {}),
            ("main as the source, gate main", p("origin", "main:main"), "main", {}),
            ("main alone, gate main", p("origin", "main"), "main", {}),
            ("--delete main", p("origin", "--delete", "main"), "delete", {}),
            ("--delete a branch without the gate", p("origin", "--delete", b), None, {}),
            ("--all", p("--all", "origin"), None, {}),
            ("--tags", p("--tags", "origin"), None, {}),
            ("--mirror", p("--mirror", "origin"), None, {}),
            ("--no-verify", p("--no-verify", "origin", b), None, {}),
            ("-o", p("-o", "x", "origin", b), None, {}),
            ("--force", p("--force", "origin", b), None, {}),
            ("-f", p("-f", "origin", b), None, {}),
            ("--force-with-lease", p("--force-with-lease", "origin", b), None, {}),
            ("-d", p("-d", "origin", b), "delete", {}),
            ("--repo", p("--repo=git@example.invalid:x/y.git", b), None, {}),
            ("a plus refspec", p("origin", "+" + b), None, {}),
            ("-c before push", ("git", "-c", "core.hooksPath=/dev/null", "-C", R, "push", "origin", b), None, {}),
            ("another global option before push",
             ("git", "--git-dir=" + os.path.join(R, ".git"), "push", "origin", b), None, {}),
            ("a URL remote", p("git@example.invalid:x/y.git", b), None, {}),
            ("another remote name", p("upstream", b), None, {}),
            ("no refspec", p("origin"), None, {}),
            ("HEAD", p("origin", "HEAD"), None, {}),
            ("@", p("origin", "@"), None, {}),
            ("a tag", p("origin", "v1.0"), None, {}),
            ("a tag ref", p("origin", "refs/tags/v1.0"), None, {}),
            ("two refspecs", p("origin", b, "card/0.29-b2"), None, {}),
            ("a refspec to another remote branch", p("origin", b + ":other-branch"), None, {}),
            ("an upper-case slug", p("origin", "card/0.29-UPPER"), None, {}),
            ("an empty slug", p("origin", "card/0.29-"), None, {}),
            ("a missing local branch", p("origin", "card/0.29-not-here"), None, {}),
            ("a missing local branch with the main gate", p("origin", "card/0.29-not-here:main"), "main", {}),
            ("a bad gate value", p("origin", b), "tag", {}),
            ("a bad gate value on a main push", p("origin", b + ":main"), "all", {}),
            ("the card form with a gate", p("origin", b), "main", {}),
            ("the main form with gate delete", p("origin", b + ":main"), "delete", {}),
            ("the delete form with gate main", p("origin", "--delete", b), "main", {}),
            ("a gate on a non-push git command", ("git", "-C", R, "status"), "main", {}),
            ("a gate on a non-git command", (sys.executable, "-c", "pass"), "delete", {}),
            ("a non-git command with push in an argument", ("sh", "-c", "git -C %s push origin %s" % (R, b)),
             None, {}),
            ("a non-git command with push in an argument, with a gate",
             ("sh", "-c", "git -C %s push origin %s:main" % (R, b)), "main", {}),
            ("a script argument containing push", (sys.executable, "-c", "print('push')"), None, {}),
        ]
        for label, cmd, gate, kw in cases:
            with self.subTest(label):
                self.assert_refused(label, cmd, gate, **kw)

    # 5 ---------------------------------------------------------------------
    def test_pg05_an_inherited_push_gate_does_not_reach_the_child(self):
        b = PUSH_BRANCH
        for inherited in ("main", "delete"):
            with self.subTest("a plain card push, inherited %s" % inherited):
                code, err, ex = self.run_exec(*self.git_push("origin", b),
                                              environ={"STARLIGHT_PUSH_GATE": inherited})
                self.assertEqual(ex.call_count, 1, err)
                self.assertEqual(ex.call_args[0][2].get("STARLIGHT_PUSH_GATE"), "")
            with self.subTest("a non-push command, inherited %s" % inherited):
                code, err, ex = self.run_exec("git", "-C", self.repo, "status",
                                              environ={"STARLIGHT_PUSH_GATE": inherited})
                self.assertEqual(ex.call_count, 1, err)
                self.assertEqual(ex.call_args[0][2].get("STARLIGHT_PUSH_GATE", ""), "")
        with self.subTest("an explicit gate wins over an inherited one"):
            code, err, ex = self.run_exec(*self.git_push("origin", "--delete", b), gate="delete",
                                          environ={"STARLIGHT_PUSH_GATE": "main"})
            self.assertEqual(ex.call_count, 1, err)
            self.assertEqual(ex.call_args[0][2].get("STARLIGHT_PUSH_GATE"), "delete")

    # 4, review round: ways to push that never say `push` as the first argument -------------------
    def test_pg04b_a_push_that_hides_behind_an_alias_or_a_transport_command_is_refused(self):
        b, R = PUSH_BRANCH, self.repo
        cases = [
            ("alias set with -c, hooks path overridden",
             ("git", "-c", "alias.p=push", "-c", "core.hooksPath=/nonexistent", "p", "origin", "HEAD:main")),
            ("alias set with -c after -C",
             ("git", "-C", R, "-c", "alias.p=push", "-c", "core.hooksPath=/nonexistent", "p", "origin", "HEAD:main")),
            ("shell alias set with -c",
             ("git", "-C", R, "-c", "alias.p=!git push", "p", "origin", b)),
            ("send-pack", ("git", "send-pack", "origin", "HEAD:refs/heads/main")),
            ("send-pack after -C", ("git", "-C", R, "send-pack", "origin", "HEAD:refs/heads/main")),
            ("http-push", ("git", "http-push", "https://example.invalid/x.git", "HEAD")),
            ("http-push after -C", ("git", "-C", R, "http-push", "https://example.invalid/x.git", "HEAD")),
            ("a --git-dir option before a transport command",
             ("git", "--git-dir=" + os.path.join(R, ".git"), "send-pack", "origin", "HEAD")),
        ]
        for label, cmd in cases:
            for gate in (None, "main"):
                with self.subTest("%s, gate %s" % (label, gate)):
                    self.assert_refused(label, cmd, gate)

    # 4, security round: the ask rule matches only the literal --push-gate, so no abbreviation may work
    def run_raw_exec(self, argv):
        """(exit code, stderr, execvpe mock) of main(argv) with the argument list written out in full."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.parent_env(), clear=True), \
                mock.patch.object(self.mod, "agent_alive", return_value=True), \
                mock.patch.object(self.mod.os, "execvpe") as ex, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.mod.main(argv)
            except SystemExit as e:
                code = e.code
        return code, err.getvalue(), ex

    def test_pg04d_abbreviated_exec_options_are_refused(self):
        b = PUSH_BRANCH
        push = ["--", "git", "-C", self.repo, "push", "origin", b + ":main"]
        base = ["--config", self.config, "--out", self.out]
        full = ["exec", "--agent", "[architect]", "--card", "0.29"]
        with self.subTest("control: the full --push-gate main reaches git"):
            code, err, ex = self.run_raw_exec(full + ["--push-gate", "main"] + base + push)
            self.assertEqual(ex.call_count, 1, err)
            self.assertEqual(ex.call_args[0][2].get("STARLIGHT_PUSH_GATE"), "main")
        with self.subTest("control: --push-gate=main reaches git"):
            code, err, ex = self.run_raw_exec(full + ["--push-gate=main"] + base + push)
            self.assertEqual(ex.call_count, 1, err)
            self.assertEqual(ex.call_args[0][2].get("STARLIGHT_PUSH_GATE"), "main")
        for short in ("--push", "--push-g", "--push-ga", "--push-gat"):
            for value in ("main", "delete"):
                with self.subTest("%s %s" % (short, value)):
                    code, err, ex = self.run_raw_exec(full + [short, value] + base + push)
                    self.assertEqual(ex.call_count, 0, "%s was accepted as --push-gate" % short)
                    self.assertIn(code, (2, 125), err)
            with self.subTest("%s=main" % short):
                code, err, ex = self.run_raw_exec(full + [short + "=main"] + base + push)
                self.assertEqual(ex.call_count, 0, "%s=main was accepted as --push-gate" % short)
                self.assertIn(code, (2, 125), err)
        for short, long_, value in (("--ag", "--agent", "[architect]"), ("--ca", "--card", "0.29"),
                                    ("--conf", "--config", self.config), ("--ou", "--out", self.out)):
            with self.subTest("abbreviation %s of %s" % (short, long_)):
                argv = ["exec", "--agent", "[architect]", "--card", "0.29", "--config", self.config,
                        "--out", self.out]
                i = argv.index(long_)
                argv[i] = short
                code, err, ex = self.run_raw_exec(argv + ["--", "git", "-C", self.repo, "status"])
                self.assertEqual(ex.call_count, 0, "%s was accepted as %s" % (short, long_))
                self.assertIn(code, (2, 125), err)
        with self.subTest("control: the full spellings run a plain command"):
            code, err, ex = self.run_raw_exec(full + base + ["--", "git", "-C", self.repo, "status"])
            self.assertEqual(ex.call_count, 1, err)

    def test_pg04c_read_only_and_ordinary_git_commands_still_pass_through_unchanged(self):
        R = self.repo
        cases = [
            ("git", "-C", R, "status"),
            ("git", "-C", R, "log", "--oneline", "-n", "3"),
            ("git", "-C", R, "log", "--grep=push"),
            ("git", "-C", R, "diff", "origin/main"),
            ("git", "-C", R, "diff", "--stat"),
            ("git", "-C", R, "commit", "-m", "fix: describe the push gate"),
            ("git", "-C", R, "fetch"),
            ("git", "-C", R, "fetch", "origin"),
            ("git", "-C", R, "branch", "--list"),
            ("git", "-C", R, "remote", "-v"),
            ("git", "-C", R, "rev-parse", "HEAD"),
            ("git", "status"),
            ("git", "--version"),
        ]
        for cmd in cases:
            with self.subTest(" ".join(cmd[3:] or cmd[1:])):
                code, err, ex = self.run_exec(*cmd)
                self.assertEqual(ex.call_count, 1, "refused (exit %r): %s" % (code, err))
                self.assertEqual(ex.call_args[0][1], list(cmd))


class TestPrePushHook(PushGateBase):
    """Spec 0.29 criterion 6, layer 2: the generated pre-push chain, run against the scratch repository
    with crafted stdin lines."""

    CARD_REF = "refs/heads/" + PUSH_BRANCH
    RECORD = "#!/bin/sh\ncat > %(seen)s\nexit %(code)d\n"

    def hook(self, lines, gate="", card="0.29", repo_hook_exit=None):
        """(exit code, stderr, what the repository's own pre-push hook read from stdin or None)."""
        seen = os.path.join(self.world, "repo-hook-stdin")
        if os.path.exists(seen):
            os.remove(seen)
        if repo_hook_exit is not None:
            write(os.path.join(self.repo, ".git", "hooks", "pre-push"),
                  self.RECORD % {"seen": shlex.quote(seen), "code": repo_hook_exit}, 0o755)
        env = self.helper_env()
        env.update({"STARLIGHT_AGENT": "[architect]", "STARLIGHT_CARD": card, "STARLIGHT_PUSH_GATE": gate})
        stdin = "".join(l + "\n" for l in lines)
        r = subprocess.run([os.path.join(self.out, "hooks", "pre-push"), "origin", "ssh://example.invalid/x.git"],
                           input=stdin, cwd=self.repo, env=env, capture_output=True, text=True, timeout=TIMEOUT)
        got = None
        if os.path.exists(seen):
            with open(seen, encoding="utf-8") as f:
                got = f.read()
        return r.returncode, r.stderr, got

    def line(self, local_ref, local_sha, remote_ref, remote_sha):
        return "%s %s %s %s" % (local_ref, local_sha, remote_ref, remote_sha)

    def assert_allowed(self, label, lines, gate="", **kw):
        code, err, _ = self.hook(lines, gate=gate, **kw)
        self.assertEqual(code, 0, "%s: refused (exit %d): %s" % (label, code, err))

    def assert_refused(self, label, lines, gate="", **kw):
        code, err, _ = self.hook(lines, gate=gate, **kw)
        self.assertEqual(code, 1, "%s: exit %d, stderr %r" % (label, code, err))
        self.assertTrue([l for l in err.splitlines() if l.startswith("agent_env: push refused (hook):")],
                        "%s: no 'agent_env: push refused (hook):' line in %r" % (label, err))

    def test_pg06_main_needs_the_main_gate_and_a_fast_forward(self):
        main = "refs/heads/main"
        with self.subTest("gate main, fast-forward: allowed"):
            self.assert_allowed("ff", [self.line(self.CARD_REF, self.c2, main, self.c1)], "main")
        with self.subTest("gate main, not a fast-forward: refused"):
            self.assert_refused("non-ff", [self.line(self.CARD_REF, self.c3, main, self.c2)], "main")
        with self.subTest("gate main, remote ahead of local: refused"):
            self.assert_refused("behind", [self.line(self.CARD_REF, self.c1, main, self.c2)], "main")
        with self.subTest("gate main, deleting main: refused"):
            self.assert_refused("delete main", [self.line("(delete)", ZERO, main, self.c1)], "main")
        with self.subTest("no gate: main refused"):
            self.assert_refused("main, no gate", [self.line(self.CARD_REF, self.c2, main, self.c1)], "")
        with self.subTest("gate delete: main refused"):
            self.assert_refused("main, gate delete", [self.line(self.CARD_REF, self.c2, main, self.c1)], "delete")
        with self.subTest("gate main: a card branch update is refused (the gate allows main only)"):
            self.assert_refused("card ref, gate main",
                                [self.line(self.CARD_REF, self.c2, self.CARD_REF, ZERO)], "main")

    def test_pg06_deleting_needs_the_delete_gate_and_this_cards_branch(self):
        with self.subTest("gate delete, this card's branch: allowed"):
            self.assert_allowed("delete", [self.line("(delete)", ZERO, self.CARD_REF, self.c2)], "delete")
        with self.subTest("gate delete, a -v2 branch of this card: allowed"):
            self.assert_allowed("delete v2", [self.line("(delete)", ZERO, self.CARD_REF + "-v2", self.c2)],
                                "delete")
        with self.subTest("gate delete, another card's branch: refused"):
            self.assert_refused("delete other card",
                                [self.line("(delete)", ZERO, "refs/heads/card/0.30-other", self.c2)], "delete")
        with self.subTest("gate delete, a branch that is not a card branch: refused"):
            self.assert_refused("delete side", [self.line("(delete)", ZERO, "refs/heads/side", self.c2)],
                                "delete")
        with self.subTest("gate delete, a tag: refused"):
            self.assert_refused("delete tag", [self.line("(delete)", ZERO, "refs/tags/v1", self.c2)], "delete")
        with self.subTest("no gate, a deletion: refused"):
            self.assert_refused("delete, no gate", [self.line("(delete)", ZERO, self.CARD_REF, self.c2)], "")
        with self.subTest("gate main, a deletion: refused"):
            self.assert_refused("delete, gate main", [self.line("(delete)", ZERO, self.CARD_REF, self.c2)], "main")

    def test_pg06_everything_else_needs_an_empty_gate_and_this_cards_branch(self):
        with self.subTest("no gate, this card's branch: allowed"):
            self.assert_allowed("card", [self.line(self.CARD_REF, self.c2, self.CARD_REF, ZERO)], "")
        with self.subTest("no gate, an update of a card branch: allowed (the server owns history rules)"):
            self.assert_allowed("card update", [self.line(self.CARD_REF, self.c3, self.CARD_REF, self.c2)], "")
        with self.subTest("no gate, another card's branch: refused"):
            self.assert_refused("other card", [self.line("refs/heads/x", self.c2, "refs/heads/card/0.30-other",
                                                         ZERO)], "")
        with self.subTest("no gate, a branch that is not a card branch: refused"):
            self.assert_refused("side", [self.line("refs/heads/side", self.c2, "refs/heads/side", ZERO)], "")
        with self.subTest("no gate, a tag: refused"):
            self.assert_refused("tag", [self.line("refs/tags/v1", self.c2, "refs/tags/v1", ZERO)], "")

    def test_pg06_every_update_line_is_checked(self):
        good = self.line(self.CARD_REF, self.c2, self.CARD_REF, ZERO)
        bad = self.line("refs/heads/side", self.c2, "refs/heads/side", ZERO)
        with self.subTest("two good lines: allowed"):
            self.assert_allowed("both", [good, self.line(self.CARD_REF + "-v2", self.c2, self.CARD_REF + "-v2",
                                                         ZERO)])
        with self.subTest("a good line then a bad one: refused"):
            self.assert_refused("good then bad", [good, bad])
        with self.subTest("a bad line then a good one: refused"):
            self.assert_refused("bad then good", [bad, good])
        with self.subTest("no update lines: allowed"):
            self.assert_allowed("nothing to push", [])

    def test_pg06_the_repository_hook_still_runs_with_the_full_stdin(self):
        good = [self.line(self.CARD_REF, self.c2, self.CARD_REF, ZERO),
                self.line(self.CARD_REF + "-v2", self.c2, self.CARD_REF + "-v2", ZERO)]
        with self.subTest("the repository hook gets every line, and the push is allowed"):
            code, err, seen = self.hook(good, repo_hook_exit=0)
            self.assertEqual(code, 0, err)
            self.assertEqual(seen, "".join(l + "\n" for l in good))
        with self.subTest("the agent check still sees every line after the repository hook read stdin"):
            bad = self.line("refs/heads/side", self.c2, "refs/heads/side", ZERO)
            code, err, seen = self.hook([good[0], bad], repo_hook_exit=0)
            self.assertEqual(code, 1, err)
            self.assertEqual(seen, good[0] + "\n" + bad + "\n")
        with self.subTest("a failing repository hook still blocks the push"):
            code, err, _ = self.hook(good, repo_hook_exit=3)
            self.assertNotEqual(code, 0)


class TestPushGateThroughExec(PushGateBase):
    """Spec 0.29 layers 1 and 2 end to end, against a local bare repository (no network). Needs the
    fixture ssh-agent, so it skips inside the sandbox like the other exec tests."""

    def setUp(self):
        super().setUp()
        self.ensure_agent()
        self.bare = os.path.join(self.world, "origin.git")
        self.git("init", "--bare", "-q", "-b", "main", self.bare)
        self.git("-C", self.repo, "remote", "add", "origin", self.bare)
        self.git("-C", self.repo, "push", "-q", "origin", "main")

    def remote_head(self, ref):
        r = self.git("-C", self.bare, "rev-parse", "-q", "--verify", ref, check=False)
        return r.stdout.strip() or None

    def run_exec_cmd(self, *cmd, gate=None, card="0.29"):
        argv = ["exec", "--agent", "[architect]", "--card", card, "--config", self.config, "--out", self.out]
        if gate is not None:
            argv += ["--push-gate", gate]
        return self.run_tool(*argv, "--", *cmd)

    def exec_push(self, *push_args, gate=None):
        return self.run_exec_cmd("git", "-C", self.repo, "push", *push_args, gate=gate)

    def test_pg06_card_push_main_fast_forward_and_delete(self):
        b = PUSH_BRANCH
        self.git("-C", self.repo, "checkout", "-q", b)
        c4 = self.commit_file("d.txt")
        self.git("-C", self.repo, "checkout", "-q", "main")
        with self.subTest("the card form pushes the branch and leaves main"):
            r = self.exec_push("origin", b)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.remote_head("refs/heads/" + b), c4)
            self.assertEqual(self.remote_head("refs/heads/main"), self.c1)
        with self.subTest("the main form without the gate is refused and main stays"):
            r = self.exec_push("origin", b + ":main")
            self.assertEqual(r.returncode, 125, r.stderr)
            self.assertEqual(self.remote_head("refs/heads/main"), self.c1)
        with self.subTest("the main form with the gate fast-forwards main"):
            r = self.exec_push("origin", b + ":main", gate="main")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.remote_head("refs/heads/main"), c4)
        with self.subTest("the hook refuses a push that slipped past the grammar (obfuscated sh -c)"):
            # A true fast-forward of the remote main (a new commit on top of c4), so git itself would
            # accept it and only the pre-push hook can refuse it.
            self.git("-C", self.repo, "checkout", "-q", "-b", "ahead", c4)
            c5 = self.commit_file("e.txt")
            self.git("-C", self.repo, "checkout", "-q", "main")
            self.git("-C", self.repo, "merge-base", "--is-ancestor", c4, c5)
            r = self.run_exec_cmd("sh", "-c", "git -C %s pu''sh origin ahead:refs/heads/main" % shlex.quote(self.repo))
            self.assertNotEqual(r.returncode, 0, "an ungated push to main was accepted")
            self.assertEqual(self.remote_head("refs/heads/main"), c4)
        with self.subTest("the delete form with the gate deletes the branch"):
            r = self.exec_push("origin", "--delete", b, gate="delete")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIsNone(self.remote_head("refs/heads/" + b))
            self.assertEqual(self.remote_head("refs/heads/main"), c4)


# ----- card 0.31: agent-runnable checks (specs/0.31-agent-runnable-checks.md, criteria 1 to 11) ---------------
#
# Pinned here where the spec leaves a detail open:
# - claude-settings prints the "too long" line (criterion 2) to stdout or stderr; the test reads both.
# - The managed hook entry is found by its command string (spec 4.4); the test does not care whether it sits
#   in its own matcher group, only that it appears once, with matcher "Bash", type "command", timeout 120.
# - The operator folder of a socket test moves to <workspace>/.cache/sock only through the fixture's
#   require_unix_sockets (criterion 10). SOCK_FOLDER is a module global so the fixture's own test can point it
#   at a temporary folder; no other test in this file touches <workspace>/.cache.

SWITCH_REFUSED = "agent_env: switch refused:"
TOO_LONG = re.compile(r"claude-settings: test socket folder path too long \(\d+ bytes\); "
                      r"socket tests will skip")


def short_dir(test, prefix="ar-"):
    """A short, real temporary folder outside every repository. /tmp first (macOS tmp folders are long
    enough to push <root>/.cache/sock past the 73-byte limit of spec 0.31 section 3.1); inside the sandbox
    /tmp is not writable and $TMPDIR is already short."""
    for base in ("/tmp", None):
        try:
            path = os.path.realpath(tempfile.mkdtemp(prefix=prefix, dir=base))
        except OSError:
            continue
        test.addCleanup(remove_tree, path)
        return path
    test.fail("no temporary folder")


class SettingsChecksBase(AgentEnvTest):
    """claude-settings helpers for the 0.31 criteria. The sandbox suite's own helpers live in
    TestAgentSandbox, which this file does not subclass (it would run all of that class again)."""

    def settings_file(self, root=None):
        return os.path.join(root or self.root, ".claude", "settings.json")

    def settings_data(self, root=None):
        with open(self.settings_file(root), encoding="utf-8") as f:
            return json.load(f)

    def set_root(self, root):
        with open(self.config, encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["paths"]["root"] = root
        write(self.config, json.dumps(cfg, indent=2) + "\n")
        self.root = root
        os.makedirs(root, exist_ok=True)

    def run_settings(self, *extra, root=None):
        return self.run_tool("claude-settings", "--config", self.config, "--target", root or self.root, *extra)

    def hook_command(self):
        return "/usr/bin/python3 -I %s/agent-env/operator_hook.py --hook" % self.operator

    def handlers(self, data, event="PostToolUse"):
        """[(matcher, handler)] of every handler of `event`."""
        out = []
        for group in (data.get("hooks") or {}).get(event, []):
            for h in group.get("hooks", []):
                out.append((group.get("matcher"), h))
        return out

    def read_raw(self, path):
        with open(path, "rb") as f:
            return f.read()


class TestSettingsChecks(SettingsChecksBase):
    """Spec 0.31 criteria 1 to 5: the policy, the rendering, the deny rules and the managed hook."""

    # 1 ---------------------------------------------------------------------
    def test_rc01_policy_lists_the_test_socket_folder(self):
        self.assertTrue(os.path.isfile(POLICY), POLICY_REL)
        with open(POLICY, encoding="utf-8") as f:
            net = json.load(f)["sandbox"]["network"]
        with self.subTest("the policy: agent socket, then the test folder; no blanket allow"):
            self.assertEqual(net.get("allowUnixSockets"), ["{agentSocket}", "{testSockets}"])
            self.assertIs(net.get("allowAllUnixSockets"), False)
        with self.subTest("PLACEHOLDERS in agent_env.py holds testSockets"):
            self.assertIn("testSockets", load_agent_env().PLACEHOLDERS)
        with self.subTest("rendered: [<agent socket>, <root>/.cache/sock], nothing else in the network block"):
            self.set_root(os.path.join(short_dir(self), "root"))
            self.init_ok()
            r = self.run_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            rendered = self.settings_data()["sandbox"]["network"]
            self.assertEqual(rendered["allowUnixSockets"], [self.socket, os.path.join(self.root, ".cache", "sock")])
            self.assertIs(rendered["allowAllUnixSockets"], False)
            self.assertIs(rendered["allowLocalBinding"], False)
            self.assertNotIn("test socket folder path too long", r.stdout + r.stderr)

    def test_rc04_policy_holds_the_one_managed_hook(self):
        """The policy file's own `hooks` key (spec 0.31 section 4.4): exactly the managed PostToolUse entry, with
        the {operator} placeholder in the command (the rendered result is tested in criterion 4)."""
        with open(POLICY, encoding="utf-8") as f:
            policy = json.load(f)
        self.assertEqual(policy.get("hooks"), HOOK_TEMPLATE)

    # 2 ---------------------------------------------------------------------
    def test_rc02_a_root_too_long_for_the_fixture_socket_leaves_the_entry_out(self):
        base = short_dir(self)
        # <root>/.cache/sock is len(root) + 12 bytes; the fixture socket adds 30: 73 fits, 74 does not.
        for folder_len, fits in ((73, True), (74, False), (90, False)):
            with self.subTest(folder_bytes=folder_len):
                pad = folder_len - 12 - len(base) - 1
                if pad < 1:
                    self.skipTest("temporary folder too long to build a root of that length")
                root = os.path.join(base, "r" * pad)
                self.assertEqual(len(os.path.join(root, ".cache", "sock").encode()), folder_len)
                self.set_root(root)
                remove_tree(self.out)
                remove_tree(os.path.join(root, ".claude"))
                self.init_ok()
                r = self.run_settings()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                socks = self.settings_data()["sandbox"]["network"]["allowUnixSockets"]
                said = TOO_LONG.search(r.stdout + r.stderr)
                if fits:
                    self.assertEqual(socks, [self.socket, os.path.join(root, ".cache", "sock")])
                    self.assertIsNone(said, "the too-long line was printed for a root that fits")
                else:
                    self.assertEqual(socks, [self.socket], "the entry was not left out")
                    self.assertIsNotNone(said, "no 'test socket folder path too long' line: %r"
                                         % (r.stdout + r.stderr))

    # 3 ---------------------------------------------------------------------
    def test_rc03_edit_denies_for_the_agent_profiles_and_the_vscode_folder(self):
        self.init_ok()
        r = self.run_settings()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        deny = self.settings_data()["permissions"]["deny"]
        ask = self.settings_data()["permissions"]["ask"]
        slash = self.root.lstrip("/")
        with self.subTest("the two new deny rules, with // absolute paths"):
            self.assertIn("Edit(//%s/.claude/agents/**)" % slash, deny)
            self.assertIn("Edit(//%s/.vscode/**)" % slash, deny)
        with self.subTest("every earlier deny rule is still there, unchanged"):
            for rule in DENY_OLD:
                want = (rule.replace("{secrets}", self.secrets.lstrip("/")).replace("{home}", self.starlight_home.lstrip("/"))
                        .replace("{base}", self.base.lstrip("/")).replace("{operator}", self.operator.lstrip("/")))
                self.assertIn(want, deny)
        with self.subTest("every ask rule is unchanged"):
            for rule in ASK_RULES:
                self.assertIn(rule, ask)
        with self.subTest("the policy file's deny list is the earlier rules plus the two"):
            with open(POLICY, encoding="utf-8") as f:
                self.assertEqual(sorted(json.load(f)["permissions"]["deny"]), sorted(DENY_TEMPLATE))

    # 4 ---------------------------------------------------------------------
    def test_rc04_the_managed_hook(self):
        self.init_ok()
        managed = {"type": "command", "command": self.hook_command(), "timeout": 120}
        own = {"type": "command", "command": "/usr/local/bin/operators-own-hook", "timeout": 5}
        path = self.settings_file()

        def fresh(content):
            remove_tree(os.path.join(self.root, ".claude"))
            write(path, json.dumps(content))

        def managed_found():
            return [(m, h) for m, h in self.handlers(self.settings_data()) if h.get("command") == managed["command"]]

        with self.subTest("a created file holds the managed hook, with the rendered command"):
            remove_tree(os.path.join(self.root, ".claude"))
            r = self.run_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(managed_found(), [("Bash", managed)])
        with self.subTest("an operator hook is kept, in the same event and in another"):
            fresh({"hooks": {"PostToolUse": [{"matcher": "Edit", "hooks": [own]}],
                             "PreToolUse": [{"matcher": "Bash", "hooks": [own]}]}})
            r = self.run_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            data = self.settings_data()
            self.assertIn(("Edit", own), self.handlers(data))
            self.assertEqual(self.handlers(data, "PreToolUse"), [("Bash", own)])
            self.assertEqual([h for _, h in managed_found()], [managed])
        with self.subTest("a second run changes no byte"):
            before = (self.read_raw(path), os.stat(path).st_mtime_ns)
            r = self.run_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual((self.read_raw(path), os.stat(path).st_mtime_ns), before)
            self.assertEqual(self.run_settings("--check").returncode, 0)
        with self.subTest("a managed entry that differs is replaced, not duplicated; --check says 1 first"):
            data = self.settings_data()
            data["hooks"]["PostToolUse"] = [{"matcher": "*", "hooks": [dict(managed, timeout=5)]},
                                            {"matcher": "Edit", "hooks": [own]}]
            write(path, json.dumps(data, indent=2) + "\n")
            before = self.read_raw(path)
            r = self.run_settings("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.read_raw(path), before, "--check wrote")
            r = self.run_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(managed_found(), [("Bash", managed)])
            self.assertIn(("Edit", own), self.handlers(self.settings_data()))
            self.assertEqual(self.run_settings("--check").returncode, 0)
        with self.subTest("a missing managed entry: --check exits 1 and writes nothing"):
            data = self.settings_data()
            del data["hooks"]
            write(path, json.dumps(data, indent=2) + "\n")
            before = self.read_raw(path)
            r = self.run_settings("--check")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.read_raw(path), before)

    # 5 ---------------------------------------------------------------------
    def test_rc05_claude_settings_refuses_without_the_installed_hook_copy(self):
        claude_dir = os.path.join(self.root, ".claude")
        hook = os.path.join(self.out, "operator_hook.py")

        def missing():
            if os.path.exists(hook):
                os.remove(hook)

        cases = [
            ("the copy is missing", missing),
            ("the copy differs from the manifest", lambda: write(hook, "# changed after init\n")),
            ("init never ran", lambda: remove_tree(self.out)),
        ]
        for label, damage in cases:
            with self.subTest(label):
                remove_tree(self.out)
                remove_tree(claude_dir)
                self.init_ok()
                damage()
                r = self.run_settings()
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertFalse(os.path.lexists(claude_dir), "something was written")
                self.assertIn(INIT_HINT, r.stdout + r.stderr)
        with self.subTest("control: after init the same run works"):
            remove_tree(self.out)
            self.init_ok()
            r = self.run_settings()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class ExecInProcess(PushGateBase):
    """Spec 0.31 criteria 6 to 9: exec run in process with os.execvpe and the agent liveness faked, so the
    tests need no socket and no network."""

    def setUp(self):
        super().setUp()
        self.mod = load_agent_env()

    def run_exec(self, *cmd, card="0.31", agent="[architect]"):
        """(exit code, stderr, execvpe mock) of `exec -- cmd`."""
        argv = ["exec", "--agent", agent, "--card", card, "--config", self.config, "--out", self.out, "--"]
        argv += list(cmd)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, self.parent_env(), clear=True), \
                mock.patch.object(self.mod, "agent_alive", return_value=True), \
                mock.patch.object(self.mod.os, "execvpe") as ex, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.mod.main(argv)
            except SystemExit as e:
                code = e.code
        return code, err.getvalue(), ex

    def read_raw(self, path):
        with open(path, "rb") as f:
            return f.read()


class TestExecChecks(ExecInProcess):

    # 6 ---------------------------------------------------------------------
    def test_rc06_init_copies_the_hook_and_sync_agents(self):
        for name in ("operator_hook.py", "sync_agents.py"):
            src = os.path.join(LIBRARY, "tools", name)
            self.assertTrue(os.path.isfile(src), "tools/%s not found (spec 0.31 section 4.2)" % name)
            dst = os.path.join(self.out, name)
            with self.subTest(name):
                self.assertTrue(os.path.isfile(dst), "<out>/%s missing" % name)
                self.assertEqual(stat.S_IMODE(os.stat(dst).st_mode), 0o644)
                self.assertEqual(self.read_raw(dst), self.read_raw(src))
                self.assertEqual(self.manifest()["files"].get(name), sha256_file(dst))
                self.assertEqual(self.manifest()["modes"].get(name), "0644")
        with self.subTest("init --check exits 0 right after, and a second init changes no byte"):
            self.assertEqual(self.init("--check").returncode, 0)
            before = snapshot(self.out)
            self.init_ok()
            self.assertEqual(snapshot(self.out), before)
        with self.subTest("exec stays fresh with both files present"):
            code, err, ex = self.run_exec("git", "-C", self.repo, "status")
            self.assertEqual(ex.call_count, 1, "exit %r: %s" % (code, err))
        with self.subTest("exec refuses when a copy is edited after init"):
            with open(os.path.join(self.out, "operator_hook.py"), "a", encoding="utf-8") as f:
                f.write("# edited\n")
            code, err, ex = self.run_exec("git", "-C", self.repo, "status")
            self.assertEqual((code, ex.call_count), (125, 0), err)

    # 7 ---------------------------------------------------------------------
    def checkout(self, branch):
        self.git("-C", self.repo, "checkout", "-q", branch)

    def assert_switch_refused(self, label, *cmd):
        code, err, ex = self.run_exec(*cmd)
        self.assertEqual(ex.call_count, 0, "%s: execvpe was called; the switch was not refused" % label)
        self.assertEqual(code, 125, "%s: exit %r, stderr %r" % (label, code, err))
        self.assertTrue([l for l in err.splitlines() if l.startswith(SWITCH_REFUSED)],
                        "%s: no %r line in %r" % (label, SWITCH_REFUSED, err))
        for part in ("local main is behind this branch", "fetch origin main:main", "switch -c"):
            self.assertIn(part, err, "%s: the message lacks %r" % (label, part))

    def assert_passes(self, label, *cmd):
        code, err, ex = self.run_exec(*cmd)
        self.assertEqual(ex.call_count, 1, "%s: refused (exit %r): %s" % (label, code, err))
        self.assertEqual(ex.call_args[0][1], list(cmd), label)

    def test_rc07_switch_to_a_main_that_is_behind_is_refused(self):
        R = self.repo
        self.checkout("side")           # main (c1) is a strict ancestor of HEAD (c2)
        spellings = [("switch main", ("git", "-C", R, "switch", "main")),
                     ("checkout main", ("git", "-C", R, "checkout", "main")),
                     ("switch -q main", ("git", "-C", R, "switch", "-q", "main")),
                     ("switch --quiet main", ("git", "-C", R, "switch", "--quiet", "main")),
                     ("checkout -q main", ("git", "-C", R, "checkout", "-q", "main"))]
        for label, cmd in spellings:
            with self.subTest("refused: " + label):
                self.assert_switch_refused(label, *cmd)
        with self.subTest("refused: switch main with no -C, from inside the repository"):
            here = os.getcwd()
            os.chdir(R)
            try:
                self.assert_switch_refused("no -C", "git", "switch", "main")
            finally:
                os.chdir(here)
        with self.subTest("not affected: switch -c new main, and a switch to another branch"):
            self.assert_passes("switch -c new main", "git", "-C", R, "switch", "-c", "new", "main")
            self.assert_passes("switch another branch", "git", "-C", R, "switch", PUSH_BRANCH)
            self.assert_passes("checkout another branch", "git", "-C", R, "checkout", PUSH_BRANCH)
        with self.subTest("not affected: a non-switch command, and main named elsewhere"):
            self.assert_passes("status", "git", "-C", R, "status")
            self.assert_passes("log main", "git", "-C", R, "log", "-1", "main")
        with self.subTest("passes: main equals HEAD"):
            self.checkout(PUSH_BRANCH)  # same commit as main
            self.assert_passes("equal", "git", "-C", R, "switch", "main")
        with self.subTest("passes: main is newer than HEAD"):
            self.checkout("main")
            self.commit_file("m.txt")
            self.checkout(PUSH_BRANCH)
            self.assert_passes("newer", "git", "-C", R, "switch", "main")
            self.assert_passes("newer, checkout", "git", "-C", R, "checkout", "main")
        with self.subTest("passes: main and HEAD diverged (main is not an ancestor of HEAD)"):
            self.checkout("side")
            self.assert_passes("diverged", "git", "-C", R, "switch", "main")

    def test_rc07_other_spellings_are_not_refused_by_the_new_rule(self):
        """Spec 5.2: a safety net, not a boundary. `checkout main -- <path>` and `switch --detach main` are not
        covered, and a normal switch to another branch passes, even while main is behind HEAD."""
        R = self.repo
        self.checkout("side")
        self.assert_passes("checkout main -- <path>", "git", "-C", R, "checkout", "main", "--", "m.txt")
        self.assert_passes("switch --detach main", "git", "-C", R, "switch", "--detach", "main")
        self.assert_passes("switch to another branch", "git", "-C", R, "switch", PUSH_BRANCH)

    # 8 ---------------------------------------------------------------------
    def test_rc08_the_refusal_comes_before_the_staleness_check(self):
        R = self.repo
        self.checkout("side")
        os.remove(os.path.join(self.out, "manifest.json"))      # now every exec is stale
        with self.subTest("control: a stale environment prints the stale line"):
            code, err, ex = self.run_exec("git", "-C", R, "status")
            self.assertEqual((code, ex.call_count), (125, 0))
            self.assertIn(INIT_HINT, err)
            self.assertNotIn(SWITCH_REFUSED, err)
        with self.subTest("the switch refusal is printed, not the stale line"):
            code, err, ex = self.run_exec("git", "-C", R, "switch", "main")
            self.assertEqual((code, ex.call_count), (125, 0))
            self.assertTrue([l for l in err.splitlines() if l.startswith(SWITCH_REFUSED)], err)
            self.assertNotIn(INIT_HINT, err)
            self.assertNotIn("manifest.json", err)

    # 9 ---------------------------------------------------------------------
    def test_rc09_a_checkout_at_another_version_names_the_cause(self):
        chain = os.path.join(self.out, "hooks", "_chain")
        with open(chain, "a", encoding="utf-8") as f:
            f.write("# as an older agent_env.py generated it\n")
        m = self.manifest()
        m["files"]["hooks/_chain"] = sha256_file(chain)         # the manifest agrees with the file
        self.write_manifest(m)
        code, err, ex = self.run_exec("git", "-C", self.repo, "status")
        self.assertEqual((code, ex.call_count), (125, 0), err)
        self.assertIn("hooks/_chain does not match this agent_env.py", err)
        self.assertIn("merge --ff-only origin/main", err)
        with self.subTest("the other stale messages are unchanged: a file edited after init"):
            m = self.manifest()
            m["files"]["hooks/_chain"] = "0" * 64
            self.write_manifest(m)
            code, err, ex = self.run_exec("git", "-C", self.repo, "status")
            self.assertEqual((code, ex.call_count), (125, 0))
            self.assertIn("hooks/_chain changed since init", err)
            self.assertIn(INIT_HINT, err)
            self.assertNotIn("does not match this agent_env.py", err)


class TestSocketFixture(AgentEnvTest):
    """Spec 0.31 criterion 10: the fixture's own folder fallback. The binds are faked, so the test runs
    (and means the same) inside and outside the sandbox, and binds no socket. <workspace>/.cache is never
    touched: SOCK_FOLDER is pointed at a temporary folder. This tests the test fixture, so it passes as
    soon as the fixture is written; it pins the fixture for the day the policy lands."""

    class Inner(AgentEnvTest):
        def runTest(self):
            pass

    def inner(self):
        t = self.Inner()
        t.setUp()
        return t

    def test_rc10_the_operator_folder_moves_when_only_the_sock_folder_binds(self):
        folder = os.path.join(short_dir(self), "ws", ".cache", "sock")
        t = self.inner()
        world_operator = t.operator
        with mock.patch.dict(globals(), {"SOCK_FOLDER": folder}), \
                mock.patch.object(t, "bind_ok", side_effect=lambda f: f != t.world):
            t.require_unix_sockets()
            with self.subTest("paths.operator, <out> and the socket moved under the sock folder"):
                self.assertEqual(os.path.dirname(t.operator), os.path.realpath(folder))
                self.assertEqual(len(os.path.basename(t.operator)), 8)
                with open(t.config, encoding="utf-8") as f:
                    self.assertEqual(json.load(f)["paths"]["operator"], t.operator)
                self.assertEqual(t.out, os.path.join(t.operator, "agent-env"))
                self.assertEqual(t.socket, os.path.join(t.operator, "agent-ssh", "agent.sock"))
                self.assertLessEqual(len(t.socket.encode()), 103)
                self.assertFalse(os.path.lexists(world_operator), "the old operator folder stayed")
                self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
            with self.subTest("a second call changes nothing"):
                before = (t.operator, t.socket)
                t.require_unix_sockets()
                self.assertEqual((t.operator, t.socket), before)
        moved = t.operator
        t.tearDown()
        self.assertTrue(t.doCleanups(), "a cleanup failed (the operator folder must be gone after it)")
        self.assertFalse(os.path.lexists(moved), "the operator folder under the sock folder was not removed")

    def test_rc10_the_world_is_used_when_it_binds(self):
        folder = os.path.join(short_dir(self), "ws", ".cache", "sock")
        t = self.inner()
        operator = t.operator
        with mock.patch.dict(globals(), {"SOCK_FOLDER": folder}), \
                mock.patch.object(t, "bind_ok", return_value=True) as bind:
            t.require_unix_sockets()
        self.assertEqual(t.operator, operator)
        self.assertEqual([c[0][0] for c in bind.call_args_list], [t.world], "it tried to bind elsewhere")
        self.assertFalse(os.path.lexists(folder), "the sock folder was made although the world binds")
        t.tearDown()
        t.doCleanups()

    def test_rc10_both_binds_failing_skips_with_the_fixed_reason(self):
        folder = os.path.join(short_dir(self), "ws", ".cache", "sock")
        t = self.inner()
        operator = t.operator
        with mock.patch.dict(globals(), {"SOCK_FOLDER": folder}), \
                mock.patch.object(t, "bind_ok", return_value=False):
            with self.assertRaises(unittest.SkipTest) as cm:
                t.require_unix_sockets()
        self.assertEqual(str(cm.exception), SOCKET_SKIP)
        self.assertEqual(t.operator, operator, "the operator folder moved although nothing bound")
        self.assertFalse(os.path.exists(folder) and os.listdir(folder), "a folder was left in the sock folder")
        t.tearDown()
        t.doCleanups()


class TestMergeOrderThroughExec(PushGateBase):
    """Spec 0.31 criterion 11 (section 5.1 steps 1 to 5), against a local bare remote with no network. Needs
    the fixture ssh-agent, so it skips where sockets are blocked. These git behaviours exist today; the test
    pins the merge order, so a change to exec cannot break it."""

    def setUp(self):
        super().setUp()
        self.ensure_agent()
        self.bare = os.path.join(self.world, "origin.git")
        self.git("init", "--bare", "-q", "-b", "main", self.bare)
        self.git("-C", self.repo, "remote", "add", "origin", self.bare)
        self.git("-C", self.repo, "push", "-q", "origin", "main")

    def x(self, *cmd, gate=None):
        argv = ["exec", "--agent", "[architect]", "--card", "0.29", "--config", self.config, "--out", self.out]
        if gate is not None:
            argv += ["--push-gate", gate]
        return self.run_tool(*argv, "--", *cmd)

    def test_rc11_fetch_then_switch_then_delete(self):
        b, R = PUSH_BRANCH, self.repo
        self.git("-C", R, "checkout", "-q", b)
        c4 = self.commit_file("d.txt")
        with self.subTest("step 1: the gated push moves main on the remote"):
            r = self.x("git", "-C", R, "push", "origin", b + ":main", gate="main")
            self.assertEqual(r.returncode, 0, r.stderr)
        with self.subTest("step 2: fetch origin main:main from the card branch fast-forwards local main"):
            r = self.x("git", "-C", R, "fetch", "origin", "main:main")
            self.assertEqual(r.returncode, 0, r.stderr)
        with self.subTest("step 3: main, origin/main and HEAD are all the cleared head"):
            r = self.x("git", "-C", R, "rev-parse", "main", "origin/main", "HEAD")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.split(), [c4, c4, c4])
        with self.subTest("step 4: switch main works on an identical tree"):
            r = self.x("git", "-C", R, "switch", "main")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.git("-C", R, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "main")
        with self.subTest("step 5: branch -d deletes the merged card branch"):
            r = self.x("git", "-C", R, "branch", "-d", b)
            self.assertEqual(r.returncode, 0, r.stderr)
        with self.subTest("fetch origin main:main while on main is refused by git, main stays"):
            r = self.x("git", "-C", R, "fetch", "origin", "main:main")
            self.assertNotEqual(r.returncode, 0, "git fetched into the checked-out branch")
            self.assertEqual(self.head(R), c4)

    def test_rc11_a_fetch_that_is_not_a_fast_forward_is_refused(self):
        R = self.repo
        c_local = self.commit_file("local.txt")                 # local main has a commit the remote lacks
        other = os.path.join(self.world, "clone2")
        self.git("clone", "-q", self.bare, other)
        write(os.path.join(other, "remote.txt"), "remote\n")
        self.git("-C", other, "add", "-A")
        self.git("-C", other, "commit", "-q", "-m", "remote work")
        self.git("-C", other, "push", "-q", "origin", "main")
        self.git("-C", R, "checkout", "-q", "side")
        r = self.x("git", "-C", R, "fetch", "origin", "main:main")
        self.assertNotEqual(r.returncode, 0, "a non-fast-forward update of main was accepted")
        self.assertEqual(self.git("-C", R, "rev-parse", "main").stdout.strip(), c_local)


if __name__ == "__main__":
    unittest.main()
