"""Acceptance tests for tools/operator_hook.py (specs/0.31-agent-runnable-checks.md sections 4 and 6.3,
criteria 12 to 16; card 0.31).

Run from the workspace root:

    python3 -m unittest discover -s claude-library/tests

Standard library only. Every test builds a throwaway workshop in a new temporary folder outside every
repository: <world>/root (the workshop root, with repositories made by hand: a .git folder with config, HEAD,
hooks and refs, no git program is ever run), <world>/operator/starlight.config.json, and
<world>/operator/agent-env/ holding copies of operator_hook.py, git_guard.py and sync_agents.py, as
`agent_env.py init` would put them. No test reads the real operator/ folder, the real repositories, HOME or
.claude/agents, and none touches the network: the HTTP layer is replaced by a fake that records every request
and refuses any host but the two the spec names.

The interface these tests pin (the spec leaves it open; the GREEN stage builds it, and `[architect]` is told
in the RED handoff):

- The hook tool is a module with `main(argv=None) -> int`. `main(["--hook"])` is the Claude Code hook: it reads
  the hook JSON from sys.stdin (read through sys.stdin.read() or sys.stdin.buffer) and prints the result as
  JSON on sys.stdout: {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "<lines>"}}.
  Each line of additionalContext starts `operator_hook: <action>: `. It returns 0 whatever happens. A command
  that is not one of the two trigger patterns, a tool that is not Bash, or JSON that cannot be read prints
  nothing at all and returns 0.
- `main(["request", "sync-agents"])` and `main(["request", "prune-branch-sections", "<repo>"])` are the dry runs:
  they change nothing, print what the hook would do on stdout, return 0, or 1 when the dry run is already a
  refusal.
- The network is one module-level function, `operator_hook.urlopen(request_or_url, timeout=...)`, which the
  tests replace. It must return a context manager with read(n) (read(n) returns at most n bytes). The tool
  calls it with a urllib.request.Request or a URL string, anonymously: no Authorization or Cookie header.
- The tool finds everything from its own file: the config at <its folder>/../starlight.config.json, the guard
  record at <its folder>/git-guard.json, the guard copy at <its folder>/git_guard.py and the sync copy at
  <its folder>/sync_agents.py. Under `python3 -I` it must load those two copies by path.
- Spec 6.3 is followed as written: the second rule of step 4 (an operator `record` was made over the noise)
  rewrites that repository's `config` digest in the record (decision D7, subject to [security]).
- Pinned wordings where the spec leaves a detail open: a dry run or hook that finds nothing to prune says
  "nothing to prune"; the masked report line holds `[branch "<card branch>"]` and the number removed; the guard
  verdict after a write holds "passed" (the guard's own `git_guard: check passed`).

Amendment 1 (spec 0.31 section 14, in particular 14.3 to 14.5 and criteria 27 to 31) pins the rest: no bytecode
is ever written (`sys.dont_write_bytecode` is set before a copy is loaded), the work-tree layout of request
mode, a network failure in request mode, the SHA and profile-text rules, the `.claude` folder rules, and the
request exit codes (0, 1, 2). Those tests are named rc27 to rc31.

Tests named rc12 to rc16 follow the acceptance criteria of spec 0.31 section 8. If the tool is missing, every
test fails in setUp, so a missing tool can never pass a test by accident.
"""

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
import urllib.error
from unittest import mock

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_REL = "tools/operator_hook.py"
TOOL = os.path.join(LIBRARY, TOOL_REL)
TIMEOUT = 60

OWNER = "example-owner"
SHA = "0123456789abcdef0123456789abcdef01234567"
API_URL = "https://api.github.com/repos/%s/claude-library/commits/main" % OWNER
TAR_URL = "https://codeload.github.com/%s/claude-library/tar.gz/%s" % (OWNER, SHA)
HOSTS = ("api.github.com", "codeload.github.com")

SYNC = "python3 claude-library/tools/operator_hook.py request sync-agents"
PRUNE = "python3 claude-library/tools/operator_hook.py request prune-branch-sections %s"
MAX_PROFILE = 256 * 1024
MAX_API = 1024 * 1024
MAX_TAR = 20 * 1024 * 1024

# Spec 6.3, live examples (section 2.4): the shapes the real repositories have.
CORE = "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n"
CL_BASE = (CORE +
           '[remote "origin"]\n\turl = git@github.com:example-owner/claude-library.git\n'
           '\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
           '[branch "main"]\n\tremote = origin\n\tmerge = refs/heads/main\n\tvscode-merge-base = origin/main\n')
KB_BASE = (CORE +
           '[remote "origin"]\n\turl = git@github.com:example-owner/kanban-board.git\n'
           '\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
           '[branch "main"]\n\tremote = origin\n\tmerge = refs/heads/main\n')
KB_UNMERGED = ('[branch "card/0.4-board-schema"]\n\tremote = origin\n\tmerge = refs/heads/card/0.4-board-schema\n'
               '\tvscode-merge-base = origin/main\n')


def noise(branch):
    """A tolerated section, byte for byte (spec 6.2)."""
    return '[branch "%s"]\n\tvscode-merge-base = origin/main\n' % branch


B18, B28, B29, B31 = ("card/0.18-agent-sandbox", "card/0.28-agent-shell-reporting-rules",
                      "card/0.29-agents-own-merges", "card/0.31-agent-runnable-checks")
B4, B30 = "card/0.4-board-schema", "card/0.30-kanban-mvp"


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    with open(path, "wb") as f:
        f.write(data)
    if mode is not None:
        os.chmod(path, mode)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def sha256_text(text):
    return hashlib.sha256(text if isinstance(text, bytes) else text.encode("utf-8")).hexdigest()


def tree(top):
    """Relative path -> (kind, content or link text, mode) by lstat; the whole tree, symlinks not followed."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames[:] = [d for d in dirnames if d != "__pycache__"]       # bytecode is not a write of the tool
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            st = os.lstat(p)
            rel = os.path.relpath(p, top)
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("link", os.readlink(p), None)
            elif stat.S_ISDIR(st.st_mode):
                out[rel] = ("dir", None, stat.S_IMODE(st.st_mode))
            else:
                out[rel] = ("file", read(p), stat.S_IMODE(st.st_mode))
    return out


def clean_environ():
    drop = ("GIT_", "GH_", "GITHUB_", "SSH_", "CLAUDE", "STARLIGHT_", "XDG_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    env["LANG"] = env["LC_ALL"] = "C"
    return env


def profile(name, tier="Fast", body="Body.\n"):
    return ("---\nname: %s\ndescription: \"A fixture profile.\"\ntier: %s\ntools: Read, Bash\nstatus: approved\n"
            "---\n\n# Fixture (`[%s]`)\n\n%s" % (name, tier, name, body))


PROFILES = {"alpha.md": profile("alpha", "Fast"), "beta.md": profile("beta", "Reasoning", "More.\n"),
            "gamma.md": profile("gamma", "Balanced")}      # gamma is switched off in the config


# ----- the fake network -----------------------------------------------------------------------------

class Response:
    def __init__(self, body):
        self.body = body
        self.pos = 0
        self.status = 200
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        if n is None or n < 0:
            n = len(self.body) - self.pos
        chunk = self.body[self.pos:self.pos + n]
        self.pos += len(chunk)
        return chunk

    def getcode(self):
        return 200


class FakeNet:
    """Stands in for urlopen. Serves `api` for the commits URL and `tar` for the codeload URL (bytes, or an
    exception to raise), records every call, and fails the test on any other host."""

    def __init__(self, api=None, tar=None, sha=SHA):
        self.calls = []
        self.api = json.dumps({"sha": sha, "commit": {"message": "x"}}).encode() if api is None else api
        self.tar = tar

    def __call__(self, request, timeout=None, **kw):
        url = getattr(request, "full_url", request)
        headers = {k.lower(): v for k, v in getattr(request, "headers", {}).items()}
        self.calls.append((url, timeout, headers))
        host = url.split("/")[2] if "://" in url else ""
        if url.split("://")[0] != "https" or host not in HOSTS:
            raise AssertionError("the tool contacted %r; only %s over https are allowed" % (url, HOSTS))
        body = self.api if host == HOSTS[0] else self.tar
        if isinstance(body, BaseException):
            raise body
        if body is None:
            raise AssertionError("no fake reply for %s" % url)
        return Response(body)

    @property
    def urls(self):
        return [c[0] for c in self.calls]


def make_tar(members, top="claude-library-" + SHA):
    """A .tar.gz as codeload makes it. `members` is {relative path under top: bytes}; a name starting with
    "!" is taken as given (no top folder prefix), a value ("symlink", target) or ("hardlink", target) makes
    a link."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for rel, data in members.items():
            name = rel[1:] if rel.startswith("!") else top + "/" + rel
            info = tarfile.TarInfo(name)
            if isinstance(data, tuple):
                info.type = tarfile.SYMTYPE if data[0] == "symlink" else tarfile.LNKTYPE
                info.linkname = data[1]
                tf.addfile(info)
            else:
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def good_members(extra=None):
    members = {"agents/" + n: t.encode() for n, t in PROFILES.items()}
    members["README.md"] = b"readme\n"
    members["tools/other.py"] = b"print(1)\n"
    members.update(extra or {})
    return members


class Std:
    """A text stream with a .buffer, so the tool may read or write either way."""

    def __init__(self, data=b""):
        self.buffer = io.BytesIO(data)
        self.text = io.TextIOWrapper(self.buffer, encoding="utf-8", newline="")

    def __getattr__(self, name):
        return getattr(self.text, name)

    def value(self):
        self.text.flush()
        return self.buffer.getvalue().decode("utf-8")


# ----- the world --------------------------------------------------------------------------------------

class HookTest(unittest.TestCase):

    maxDiff = None

    def setUp(self):
        if not os.path.isfile(TOOL):
            raise AssertionError("operator_hook.py not found at %s (spec 0.31 section 4.2)" % TOOL_REL)
        self.world = os.path.realpath(tempfile.mkdtemp(prefix="oh-"))
        self.addCleanup(self.cleanup)
        self.root = os.path.join(self.world, "root")
        self.operator = os.path.join(self.world, "operator")
        self.out = os.path.join(self.operator, "agent-env")
        self.agents = os.path.join(self.root, ".claude", "agents")
        self.hook_file = os.path.join(self.out, "operator_hook.py")
        self.record_file = os.path.join(self.out, "git-guard.json")
        os.makedirs(self.agents)
        os.makedirs(self.out)
        for name in ("operator_hook.py", "git_guard.py", "sync_agents.py"):
            shutil.copy2(os.path.join(LIBRARY, "tools", name), os.path.join(self.out, name))
            os.chmod(os.path.join(self.out, name), 0o644)
        self.write_config()
        self.net = FakeNet()
        self.mod = self.load()

    def cleanup(self):
        for dirpath, dirnames, filenames in os.walk(self.world):
            for d in dirnames:
                p = os.path.join(dirpath, d)
                if not os.path.islink(p):
                    os.chmod(p, 0o700)
        shutil.rmtree(self.world, ignore_errors=True)

    def write_config(self, mode="agent", owner=OWNER, switched_off=("gamma",), drop_owner=False):
        cfg = {"schemaVersion": 1, "githubMode": mode,
               "git": {"authorName": "Starlight Test Agent",
                       "authorEmail": "0+starlight-test-agent@users.noreply.github.com"},
               "agents": {n: {"enabled": False} for n in switched_off},
               "paths": {"root": self.root, "operator": self.operator, "base": os.path.join(self.world, "base"),
                         "home": os.path.join(self.world, "starlight-home"),
                         "secrets": os.path.join(self.world, "secrets"),
                         "secretsFile": os.path.join(self.world, "secrets", "test.secrets.env")}}
        if not drop_owner:
            cfg["owner"] = {"slug": owner}
        write(os.path.join(self.operator, "starlight.config.json"), json.dumps(cfg, indent=2) + "\n")

    def load(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("operator_hook_under_test", self.hook_file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if not hasattr(mod, "urlopen"):
            raise AssertionError("operator_hook.py has no module-level urlopen (the network seam, see the "
                                 "docstring of this test file)")
        return mod

    # ----- running the tool in process -----------------------------------------------------------------

    def run_main(self, argv, stdin=b"", net=None):
        """(exit code, stdout, stderr) of mod.main(argv), with the network faked (default self.net)."""
        out, err = Std(), Std()
        with mock.patch.dict(os.environ, clean_environ(), clear=True), \
                mock.patch.object(self.mod, "urlopen", net or self.net), \
                mock.patch.object(sys, "stdin", Std(stdin)), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            try:
                code = self.mod.main(argv)
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else (0 if e.code is None else 2)
        return code, out.value(), err.value()

    def hook(self, command, tool="Bash", net=None, raw=None):
        """(exit code, stdout, context lines) of `--hook` for one tool call."""
        payload = raw if raw is not None else json.dumps(
            {"hook_event_name": "PostToolUse", "tool_name": tool, "tool_input": {"command": command},
             "tool_response": {}}).encode()
        code, out, err = self.run_main(["--hook"], payload, net)
        lines = []
        if out.strip():
            data = json.loads(out)
            special = data["hookSpecificOutput"]
            self.assertEqual(special.get("hookEventName"), "PostToolUse")
            lines = special["additionalContext"].splitlines()
        self.assertNotIn(self.world, out + err, "the tool printed an absolute path")
        return code, out, lines

    def assert_silent(self, label, command=None, **kw):
        before = tree(self.world)
        net = FakeNet()
        code, out, _ = self.hook(command, net=net, **kw)
        self.assertEqual((code, out.strip()), (0, ""), "%s: exit %r, printed %r" % (label, code, out))
        self.assertEqual(net.calls, [], "%s: the network was called" % label)
        self.assertEqual(tree(self.world), before, "%s: something was written" % label)

    def lines_with(self, lines, action):
        mine = [l for l in lines if l.startswith("operator_hook: %s: " % action)]
        self.assertEqual(mine, lines, "every context line starts `operator_hook: %s: `: %r" % (action, lines))
        return lines


# ----- 12: the exact match is the security check ------------------------------------------------------

class TestTriggerMatch(HookTest):

    def test_rc12_other_tools_and_other_commands_do_nothing(self):
        cases = [("another tool, the trigger text", SYNC, "Edit"), ("another tool, Write", SYNC, "Write"),
                 ("tool name in lower case", SYNC, "bash"),
                 ("a plain command", "ls -la", "Bash"), ("an empty command", "", "Bash"),
                 ("the tool without its action", "python3 claude-library/tools/operator_hook.py", "Bash"),
                 ("request alone", "python3 claude-library/tools/operator_hook.py request", "Bash"),
                 ("another action", "python3 claude-library/tools/operator_hook.py request sync-agent", "Bash"),
                 ("a mistyped action", "python3 claude-library/tools/operator_hook.py request sync-agents2", "Bash"),
                 ("another interpreter", SYNC.replace("python3", "python"), "Bash"),
                 ("another folder", SYNC.replace("claude-library/tools", "claude-library/tests"), "Bash"),
                 ("a path before the tool", SYNC.replace("python3 claude-library", "python3 ./claude-library"), "Bash")]
        for label, command, tool in cases:
            with self.subTest(label):
                self.assert_silent(label, command, tool=tool)

    def test_rc12_a_prefix_or_a_suffix_does_nothing(self):
        prune = PRUNE % "claude-library"
        for base_label, base in (("sync-agents", SYNC), ("prune-branch-sections", prune)):
            for label, command in (
                    ("; true", base + "; true"), ("&& x", base + " && x"), ("|| x", base + " || x"),
                    ("a trailing argument", base + " extra"), ("a pipe", base + " | cat"),
                    ("a redirect", base + " > x"), ("a background job", base + " &"),
                    ("a command substitution", base + "$(touch x)"), ("a backtick", base + "`touch x`"),
                    ("a newline then a command", base + "\ntouch x"),
                    ("a prefix with ;", "echo hi; " + base), ("a prefix with &&", "true && " + base),
                    ("an echo of the command", "echo " + base), ("a variable first", "X=1 " + base),
                    ("a leading cd", "cd /tmp; " + base), ("a quote", base + "'")):
                with self.subTest("%s: %s" % (base_label, label)):
                    self.assert_silent(label, command)

    def test_rc12_a_bad_repository_name_does_nothing(self):
        for name in ("../x", "..", ".", "Claude-Library", "-x", "--help", "a b", "a;b", "x/y", "claude-library/",
                     "/claude-library", "A", "a_b", 'a"b', "a$b", "a*", "a\tb", "ü", "x" * 0, "~", "$HOME"):
            with self.subTest(name=name):
                self.assert_silent("repo %r" % name, PRUNE % name if name else PRUNE.replace(" %s", ""))

    def test_rc12_unreadable_input_does_nothing(self):
        for label, raw in (("empty stdin", b""), ("not JSON", b"{not json"), ("a JSON list", b"[1, 2]"),
                           ("no tool_input", json.dumps({"tool_name": "Bash"}).encode()),
                           ("tool_input a string", json.dumps({"tool_name": "Bash", "tool_input": SYNC}).encode()),
                           ("command a number", json.dumps({"tool_name": "Bash", "tool_input": {"command": 7}}).encode()),
                           ("command a list", json.dumps({"tool_name": "Bash", "tool_input": {"command": [SYNC]}}).encode()),
                           ("no tool_name", json.dumps({"tool_input": {"command": SYNC}}).encode())):
            with self.subTest(label):
                self.assert_silent(label, raw=raw)

    def test_rc12_surrounding_whitespace_is_removed_before_the_match(self):
        self.write_config(mode="local")             # the trigger runs, and says so, with no network
        for label, command in (("a trailing newline", SYNC + "\n"), ("leading spaces", "  " + SYNC),
                               ("both", "\t" + SYNC + "  \n")):
            with self.subTest(label):
                code, out, lines = self.hook(command)
                self.assertEqual(code, 0)
                self.assertTrue(lines, "the trigger did nothing: %r" % out)

    def test_rc12_a_real_process_under_dash_i_does_nothing_for_a_non_trigger(self):
        before = tree(self.world)
        for command, tool in (("ls", "Bash"), (SYNC + "; true", "Bash"), (SYNC, "Edit")):
            payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": tool,
                                  "tool_input": {"command": command}}).encode()
            r = subprocess.run([sys.executable, "-I", self.hook_file, "--hook"], input=payload, cwd=self.world,
                               env=clean_environ(), capture_output=True, timeout=TIMEOUT)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b""), command)
        self.assertEqual(tree(self.world), before)


# ----- 13 and 14: sync-agents -------------------------------------------------------------------------

class SyncBase(HookTest):

    def expected_agents(self):
        """What today's sync_agents.py writes for PROFILES: {file name: text}, from a copy of it in a scratch
        claude-library inside the world (its operator config is the one the hook reads)."""
        lib = os.path.join(self.world, "claude-library")
        write(os.path.join(lib, "tools", "sync_agents.py"), read(os.path.join(LIBRARY, "tools", "sync_agents.py")))
        for n, t in PROFILES.items():
            write(os.path.join(lib, "agents", n), t)
        target = os.path.join(self.world, "expected")
        r = subprocess.run([sys.executable, "-I", os.path.join(lib, "tools", "sync_agents.py"), "--target", target],
                           capture_output=True, text=True, env=clean_environ(), timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        folder = os.path.join(target, ".claude", "agents")
        return {n: read(os.path.join(folder, n)).decode() for n in sorted(os.listdir(folder))}

    def sync_check(self):
        """`sync_agents.py --check` on the real tool's code against <root>, as [release-operations] runs it."""
        lib = os.path.join(self.world, "claude-library")
        r = subprocess.run([sys.executable, "-I", os.path.join(lib, "tools", "sync_agents.py"), "--check",
                            "--target", self.root], capture_output=True, text=True, env=clean_environ(),
                           timeout=TIMEOUT)
        return r

    def context(self, net, command=SYNC):
        code, out, lines = self.hook(command, net=net)
        self.assertEqual(code, 0)
        return self.lines_with(lines, "sync-agents")

    def good_net(self, members=None):
        return FakeNet(tar=make_tar(members or good_members()))

    def generated(self, name):
        return ("---\nname: %s\n---\n<!-- Generated from claude-library/agents/%s by tools/sync_agents.py. Do not "
                "edit: change the source and sync again. -->\nold\n" % (name[:-3], name))

    def assert_refused(self, label, net, command=SYNC, writes=False):
        """The action reported a refusal and wrote nothing anywhere in the world."""
        write(os.path.join(self.agents, "old-generated.md"), self.generated("old-generated.md"))
        write(os.path.join(self.agents, "alpha.md"), "an earlier alpha\n")
        before = tree(self.world)
        lines = self.context(net, command)
        self.assertTrue(lines, "%s: nothing was reported" % label)
        self.assertFalse([l for l in lines if " synced " in l], "%s: reported a sync: %r" % (label, lines))
        self.assertEqual(tree(self.world), before, "%s: something was written" % label)
        return lines


class TestSyncAgents(SyncBase):

    def test_rc13_writes_what_sync_agents_writes_and_removes_only_stale_generated_files(self):
        expected = self.expected_agents()
        self.assertEqual(sorted(expected), ["alpha.md", "beta.md"], "fixture: gamma is switched off")
        write(os.path.join(self.agents, "old-generated.md"), self.generated("old-generated.md"))
        write(os.path.join(self.agents, "gamma.md"), self.generated("gamma.md"))       # switched off: stale
        write(os.path.join(self.agents, "custom.md"), "# my own agent, not generated\n")
        write(os.path.join(self.agents, "notes.txt"), "keep\n")
        write(os.path.join(self.agents, "alpha.md"), "stale content of a profile\n")
        net = self.good_net()
        lines = self.context(net)
        with self.subTest("the files are byte-identical to sync_agents.py's"):
            for name, text in expected.items():
                self.assertEqual(read(os.path.join(self.agents, name)).decode(), text, name)
        with self.subTest("only stale generated files are removed"):
            self.assertEqual(sorted(os.listdir(self.agents)), ["alpha.md", "beta.md", "custom.md", "notes.txt"])
            self.assertEqual(read(os.path.join(self.agents, "custom.md")), b"# my own agent, not generated\n")
            self.assertEqual(read(os.path.join(self.agents, "notes.txt")), b"keep\n")
        with self.subTest("the report line"):
            self.assertEqual(lines, ["operator_hook: sync-agents: synced 2 profiles from main %s: 2 written, "
                                     "2 removed; check: 0 to write" % SHA[:12]])
        with self.subTest("sync_agents.py --check on the same profiles agrees: 0 to write, 0 to remove"):
            r = self.sync_check()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("0 to write, 0 to remove", r.stdout)
        with self.subTest("only the two fixed hosts, over https, anonymous, with a timeout"):
            self.assertEqual(net.urls, [API_URL, TAR_URL])
            for url, timeout, headers in net.calls:
                self.assertIsNotNone(timeout, "no timeout for %s" % url)
                self.assertLessEqual(timeout, 30)
                self.assertFalse({"authorization", "cookie", "proxy-authorization"} & set(headers), headers)
        with self.subTest("no temporary file is left in the folder"):
            self.assertEqual([n for n in os.listdir(self.agents) if n.startswith(".") or n.endswith(".tmp")], [])

    def test_rc13_a_second_run_writes_nothing(self):
        self.expected_agents()
        self.context(self.good_net())
        before = tree(self.root)
        lines = self.context(self.good_net())
        self.assertEqual(lines, ["operator_hook: sync-agents: synced 2 profiles from main %s: 0 written, "
                                 "0 removed; check: 0 to write" % SHA[:12]])
        self.assertEqual(tree(self.root), before)

    def test_rc13_the_tar_is_never_extracted_and_other_members_are_ignored(self):
        """Spec 14 is silent on members other than the kept `<top>/agents/<name>.md` ones (4.3 step 4 says only
        those are kept), so this pins the existing, plain reading: other files, bad names and nested paths are
        ignored, never extracted and never a refusal. A different ruling in a later amendment changes this test."""
        self.expected_agents()
        net = self.good_net(good_members({"docs/guide.md": b"x", "agents/README.txt": b"x",
                                          "agents/Bad Name.md": b"x", "agents/sub/deep.md": b"x"}))
        self.context(net)
        self.assertEqual(sorted(os.listdir(self.agents)), ["alpha.md", "beta.md"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, ".claude"))), ["agents"])
        self.assertEqual(sorted(os.listdir(self.root)), [".claude"])

    def test_rc14_a_bad_archive_refuses_and_writes_nothing(self):
        big = b"x" * (MAX_PROFILE + 1)
        cases = [
            ("a symlink member in agents/", good_members({"agents/evil.md": ("symlink", "/etc/hosts")})),
            ("a symlink member elsewhere", good_members({"docs/link": ("symlink", "../agents")})),
            ("a hard link member", good_members({"agents/hard.md": ("hardlink", "agents/alpha.md")})),
            ("a member with ../ in its path", good_members({"!claude-library-%s/agents/../../evil.md" % SHA: b"x"})),
            ("a member that climbs out of the top folder", good_members({"!../evil.md": b"x"})),
            ("an absolute member", good_members({"!/agents/evil.md": b"x"})),
            ("an absolute member under /etc", good_members({"!/etc/evil": b"x"})),
            ("two top folders", good_members({"!other-top/agents/zeta.md": profile("zeta").encode()})),
            ("a profile over 256 KiB", good_members({"agents/huge.md": big})),
        ]
        for label, members in cases:
            with self.subTest(label):
                self.assert_refused(label, FakeNet(tar=make_tar(members)))
        with self.subTest("a profile of exactly 256 KiB is accepted"):
            text = profile("exact")
            exact = profile("exact", body="Body.\n" + "x" * (MAX_PROFILE - len(text))).encode()
            self.assertEqual(len(exact), MAX_PROFILE)
            net = FakeNet(tar=make_tar(good_members({"agents/exact.md": exact})))
            lines = self.context(net)
            self.assertTrue(os.path.exists(os.path.join(self.agents, "exact.md")), lines)

    def test_rc14_a_bad_reply_refuses_and_writes_nothing(self):
        good_tar = make_tar(good_members())
        pad = "x" * (MAX_API + 10)
        cases = [
            ("a reply over the 1 MiB limit (the commit)",
             FakeNet(api=json.dumps({"sha": SHA, "pad": pad}).encode(), tar=good_tar)),
            ("an archive over the 20 MiB limit", FakeNet(tar=make_tar(good_members({"blob.bin": os.urandom(MAX_TAR + 4096)})))),
            ("not a tar", FakeNet(tar=b"this is not an archive")),
            ("a truncated archive", FakeNet(tar=good_tar[:len(good_tar) // 2])),
            ("the commit reply is not JSON", FakeNet(api=b"<html>", tar=good_tar)),
            ("the commit reply has no sha", FakeNet(api=b'{"commit": {}}', tar=good_tar)),
        ]
        for bad in ("zz" * 20, SHA[:39], SHA + "0", "", "../" + SHA[3:], SHA[:-1] + "g"):
            cases.append(("a bad sha %r" % bad[:12], FakeNet(api=json.dumps({"sha": bad}).encode(), tar=good_tar)))
        cases.append(("the sha is not a string", FakeNet(api=json.dumps({"sha": 12345}).encode(), tar=good_tar)))
        for label, net in cases:
            with self.subTest(label):
                self.assert_refused(label, net)

    def test_rc14_a_network_error_refuses_and_writes_nothing(self):
        good_tar = make_tar(good_members())
        errors = [("the commit lookup fails", FakeNet(api=urllib.error.URLError("no route"), tar=good_tar)),
                  ("the commit lookup is a 404", FakeNet(api=urllib.error.HTTPError(API_URL, 404, "Not Found", {}, None),
                                                         tar=good_tar)),
                  ("the commit lookup is rate limited", FakeNet(api=urllib.error.HTTPError(API_URL, 403, "rate", {}, None),
                                                                tar=good_tar)),
                  ("the download fails", FakeNet(tar=urllib.error.URLError("reset"))),
                  ("a timeout", FakeNet(api=TimeoutError("timed out"), tar=good_tar)),
                  ("an OS error", FakeNet(tar=OSError("connection refused")))]
        for label, net in errors:
            with self.subTest(label):
                self.assert_refused(label, net)

    def test_rc14_a_symlinked_or_odd_agents_folder_refuses(self):
        elsewhere = os.path.join(self.world, "elsewhere")
        write(os.path.join(elsewhere, "keep.md"), "keep\n")
        for label, build in (
                ("agents is a symlink", lambda: (shutil.rmtree(self.agents), os.symlink(elsewhere, self.agents))),
                ("agents is a regular file", lambda: (shutil.rmtree(self.agents), write(self.agents, "x"))),
                ("agents is a symlink to a file", lambda: (shutil.rmtree(self.agents),
                                                           write(os.path.join(self.world, "f"), "x"),
                                                           os.symlink(os.path.join(self.world, "f"), self.agents))),
                ("the .claude folder is a symlink", lambda: (shutil.rmtree(os.path.join(self.root, ".claude")),
                                                             os.symlink(elsewhere, os.path.join(self.root, ".claude")))),
                ("the .claude folder is a regular file", lambda: (shutil.rmtree(os.path.join(self.root, ".claude")),
                                                                  write(os.path.join(self.root, ".claude"), "x")))):
            with self.subTest(label):
                shutil.rmtree(self.root)
                os.makedirs(self.agents)
                build()
                before = tree(self.world)
                net = self.good_net()
                lines = self.context(net)
                self.assertTrue(lines)
                self.assertFalse([l for l in lines if " synced " in l], lines)
                self.assertEqual(tree(self.world), before, "something was written")
                self.assertEqual(read(os.path.join(elsewhere, "keep.md")), b"keep\n")

    def test_rc14_local_mode_runs_nothing(self):
        self.write_config(mode="local")
        net = self.good_net()
        before = tree(self.world)
        lines = self.context(net)
        self.assertEqual(lines, ["operator_hook: sync-agents: local mode: run sync_agents.py yourself"])
        self.assertEqual(net.calls, [], "the network was called in local mode")
        self.assertEqual(tree(self.world), before)

    def test_rc14_a_bad_owner_refuses_before_any_network_call(self):
        for label, kw in (("owner with a slash", {"owner": "a/b"}), ("owner with a space", {"owner": "a b"}),
                          ("owner with dots", {"owner": "../x"}), ("an empty owner", {"owner": ""}),
                          ("owner with a query", {"owner": "a?b=c"}), ("no owner", {"drop_owner": True})):
            with self.subTest(label):
                self.write_config(**kw)
                net = self.good_net()
                lines = self.assert_refused(label, net)
                self.assertEqual(net.calls, [], "the network was called with a bad owner")


# ----- 15: prune-branch-sections ----------------------------------------------------------------------

class PruneBase(HookTest):

    def load_guard(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("guard_for_test", os.path.join(self.out, "git_guard.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def make_repo(self, name, config, loose=(), packed=(), mode=0o644):
        git = os.path.join(self.root, name, ".git")
        write(os.path.join(git, "config"), config, mode)
        write(os.path.join(git, "HEAD"), "ref: refs/heads/main\n")
        write(os.path.join(git, "hooks", "pre-commit.sample"), "#!/bin/sh\nexit 0\n", 0o755)
        write(os.path.join(git, "refs", "heads", "main"), SHA + "\n")
        for b in loose:
            write(os.path.join(git, "refs", "heads", *b.split("/")), SHA + "\n")
        if packed:
            write(os.path.join(git, "packed-refs"), "# pack-refs with: peeled fully-peeled sorted \n" +
                  "".join("%s refs/heads/%s\n" % (SHA, b) for b in packed))
        return git

    def config_path(self, name):
        return os.path.join(self.root, name, ".git", "config")

    def set_config(self, name, text):
        write(self.config_path(name), text)

    def guard(self, *args):
        r = subprocess.run([sys.executable, "-I", os.path.join(self.out, "git_guard.py")] + list(args),
                           cwd=self.world, env=clean_environ(), capture_output=True, text=True, timeout=TIMEOUT)
        return r

    def record(self, *names):
        r = self.guard("record", *names)
        self.assertEqual(r.returncode, 0, "record failed: " + r.stdout + r.stderr)

    def check_ok(self, *names):
        r = self.guard("check", *names)
        self.assertEqual(r.returncode, 0, "the guard check fails after the hook: " + r.stdout + r.stderr)

    def record_data(self):
        return json.loads(read(self.record_file).decode())

    def prune(self, name):
        code, out, lines = self.hook(PRUNE % name)
        self.assertEqual(code, 0)
        return self.lines_with(lines, "prune-branch-sections")

    def sections(self, name):
        return re.findall(r"^\[(.+)\]$", read(self.config_path(name)).decode(), re.M)

    def masked_count(self, lines):
        """The number on the masked report line, which holds `[branch "<card branch>"]`."""
        masked = [l for l in lines if '[branch "<card branch>"]' in l]
        self.assertEqual(len(masked), 1, "no single masked line in %r" % lines)
        nums = re.findall(r"\b(\d+)\b", masked[0].replace("<card branch>", ""))
        self.assertEqual(len(nums), 1, masked[0])
        return int(nums[0])

    def assert_no_names(self, text, *names):
        for n in names:
            self.assertNotIn(n, text, "the report names a branch: %s" % n)


class TestPruneBranchSections(PruneBase):

    def test_rc15_i_noise_added_after_the_record_is_removed_and_the_record_stays(self):
        self.make_repo("claude-library", CL_BASE)
        self.make_repo("kanban-board", KB_BASE)
        self.record()
        record_before = read(self.record_file)
        self.set_config("claude-library", CL_BASE + noise(B18) + noise(B28))
        other = read(self.config_path("kanban-board"))
        lines = self.prune("claude-library")
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE)
        self.assertEqual(read(self.record_file), record_before, "the record changed")
        self.assertEqual(read(self.config_path("kanban-board")), other)
        self.assertEqual(self.masked_count(lines), 2)
        self.assert_no_names("\n".join(lines), B18, B28)
        self.assertTrue([l for l in lines if "passed" in l.lower()], "no guard verdict in %r" % lines)
        self.check_ok()

    def test_rc15_ii_noise_inside_the_record_removes_it_and_updates_only_that_config_digest_and_names(self):
        self.make_repo("claude-library", CL_BASE + noise(B18) + noise(B28) + noise(B29))
        self.make_repo("kanban-board", KB_BASE)
        self.record()
        before = self.record_data()
        mode_before = stat.S_IMODE(os.stat(self.record_file).st_mode)
        os.chmod(self.config_path("claude-library"), 0o640)
        lines = self.prune("claude-library")
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE)
        self.assertEqual(stat.S_IMODE(os.stat(self.config_path("claude-library")).st_mode), 0o640,
                         "the config lost its mode")
        after = self.record_data()
        expect = json.loads(json.dumps(before))
        entry = expect["repositories"]["claude-library"]
        entry["config"] = sha256_text(CL_BASE)
        entry["names"] = self.load_guard().config_names(CL_BASE.encode())
        self.assertEqual(after, expect,
                         "the record changed in more than that repository's config digest and names")
        self.assertEqual(stat.S_IMODE(os.stat(self.record_file).st_mode), 0o600)
        self.assertEqual(self.masked_count(lines), 3)
        self.assert_no_names("\n".join(lines), B18, B28, B29)
        self.check_ok()
        self.assertEqual([n for n in os.listdir(self.out) if n.startswith(".")], [], "a temporary file was left")
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.config_path("claude-library")))
                          if n.startswith(".") or n.endswith(".tmp")], [])

    def test_rc15_iii_a_section_whose_branch_exists_is_kept(self):
        full = CL_BASE + noise(B18) + noise(B28) + noise(B31)
        self.make_repo("claude-library", full, loose=[B31], packed=[B28])
        self.record()
        lines = self.prune("claude-library")
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE + noise(B28) + noise(B31))
        self.assertEqual(self.masked_count(lines), 1)
        self.assertEqual(self.record_data()["repositories"]["claude-library"]["config"],
                         sha256_text(CL_BASE + noise(B28) + noise(B31)))
        self.check_ok()

    def test_rc15_iii_the_branch_is_looked_up_as_files_never_through_git(self):
        # A branch named in packed-refs only, one in refs/heads only, and a similar name that is not a branch.
        full = CL_BASE + noise(B18) + noise(B28) + noise(B29)
        self.make_repo("claude-library", full, loose=[B29 + "-other"], packed=["card/0.28-agent-shell"])
        self.record()
        lines = self.prune("claude-library")
        self.assertEqual(self.masked_count(lines), 3, "a similar branch name kept a section")
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE)

    ODD = [
        ("an extra key", '[branch "card/0.40-odd"]\n\tvscode-merge-base = origin/main\n\tremote = origin\n'),
        ("a comment", '[branch "card/0.40-odd"]\n\tvscode-merge-base = origin/main\n# note\n'),
        # CRLF line ends are not here: any carriage return refuses the prune (CR_CONFIGS, test_sec1).
        ("a backslash continuation", '[branch "card/0.40-odd"]\n\tvscode-merge-base = origin/main \\\n\textra\n'),
        ("a second key line", '[branch "card/0.40-odd"]\n\tvscode-merge-base = origin/main\n'
                              '\tvscode-merge-base = origin/main\n'),
        ("another value", '[branch "card/0.40-odd"]\n\tvscode-merge-base = origin/dev\n'),
        ("spaces for the tab", '[branch "card/0.40-odd"]\n    vscode-merge-base = origin/main\n'),
        ("a blank line inside", '[branch "card/0.40-odd"]\n\n\tvscode-merge-base = origin/main\n'),
        ("a trailing space on the header", '[branch "card/0.40-odd"] \n\tvscode-merge-base = origin/main\n'),
        ("a branch that is not a card branch", '[branch "feature/odd"]\n\tvscode-merge-base = origin/main\n'),
        ("a card name with a capital", '[branch "card/0.40-Odd"]\n\tvscode-merge-base = origin/main\n'),
        ("no newline at the end of the file", '[branch "card/0.40-odd"]\n\tvscode-merge-base = origin/main'),
        ("a main section", '[branch "main"]\n\tvscode-merge-base = origin/main\n'),
    ]

    def test_rc15_iv_a_section_that_is_not_exactly_noise_is_kept(self):
        for label, odd in self.ODD:
            with self.subTest(label + ", recorded together with real noise"):
                shutil.rmtree(os.path.join(self.root, "claude-library"), ignore_errors=True)
                full = CL_BASE + noise(B18) + odd       # the odd section last: it may lack a final newline
                self.make_repo("claude-library", full)
                self.record()
                self.prune("claude-library")
                self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE + odd,
                                 "the odd section was removed, or the noise stayed")

    def test_rc15_iv_and_it_makes_step_4_refuse_when_nothing_else_explains_the_mismatch(self):
        for label, odd in self.ODD:
            with self.subTest(label):
                shutil.rmtree(os.path.join(self.root, "claude-library"), ignore_errors=True)
                self.make_repo("claude-library", CL_BASE)
                self.record()
                record_before = read(self.record_file)
                config = CL_BASE + noise(B18) + odd
                self.set_config("claude-library", config)
                lines = self.prune("claude-library")
                self.assertEqual(read(self.config_path("claude-library")).decode(), config, "the config changed")
                self.assertEqual(read(self.record_file), record_before)
                self.assertIn("config differs from the guard record beyond prunable sections", " ".join(lines))

    def test_rc15_iv_nothing_prunable_says_so_and_writes_nothing(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        self.set_config("claude-library", CL_BASE + self.ODD[0][1])     # looks like noise, is not
        before = tree(self.world)
        lines = self.prune("claude-library")
        self.assertEqual(lines, ["operator_hook: prune-branch-sections: nothing to prune"])
        self.assertEqual(tree(self.world), before)

    def test_rc15_v_any_other_change_to_the_config_refuses(self):
        changes = [("an added section", CL_BASE + "[user]\n\tname = somebody\n"),
                   ("an added key", CL_BASE.replace("\tbare = false\n", "\tbare = false\n\tfsmonitor = x\n")),
                   ("a changed url", CL_BASE.replace("claude-library.git", "elsewhere.git")),
                   ("an added alias", CL_BASE + "[alias]\n\tp = push\n"),
                   ("an added hooksPath", CL_BASE.replace("[core]\n", "[core]\n\thooksPath = /tmp/x\n"))]
        for label, change in changes:
            with self.subTest(label):
                shutil.rmtree(os.path.join(self.root, "claude-library"), ignore_errors=True)
                self.make_repo("claude-library", CL_BASE)
                self.record()
                record_before = read(self.record_file)
                config = change + noise(B18)
                self.set_config("claude-library", config)
                lines = self.prune("claude-library")
                self.assertEqual(read(self.config_path("claude-library")).decode(), config)
                self.assertEqual(read(self.record_file), record_before)
                self.assertIn("config differs from the guard record beyond prunable sections", " ".join(lines))
                self.assertIn("route to [security]", " ".join(lines))

    def test_rc15_v_a_recorded_unrelated_change_is_left_alone_and_only_noise_goes(self):
        self.make_repo("claude-library", CL_BASE + "[user]\n\tname = somebody\n" + noise(B18))
        self.record()
        record_before = read(self.record_file)
        # The record holds the changed config (second rule of step 4): only the noise section goes.
        lines = self.prune("claude-library")
        text = read(self.config_path("claude-library")).decode()
        self.assertNotIn(B18, text)
        self.assertIn("[user]", text, "the hook removed something that is not noise")
        self.assertEqual(self.record_data()["repositories"]["claude-library"]["config"], sha256_text(text))
        self.assertNotEqual(read(self.record_file), record_before)

    def test_rc15_vi_symlinks_are_refused(self):
        with self.subTest(".git is a symlink"):
            self.make_repo("claude-library", CL_BASE)
            self.record()
            real = os.path.join(self.world, "elsewhere", "dot-git")
            os.makedirs(os.path.dirname(real))
            os.rename(os.path.join(self.root, "claude-library", ".git"), real)
            write(os.path.join(real, "config"), CL_BASE + noise(B18))
            os.symlink(real, os.path.join(self.root, "claude-library", ".git"))
            before = tree(self.world)
            lines = self.prune("claude-library")
            self.assertTrue(lines)
            self.assertEqual(tree(self.world), before)
            self.assertTrue(os.path.islink(os.path.join(self.root, "claude-library", ".git")))
            self.assertEqual(read(os.path.join(real, "config")).decode(), CL_BASE + noise(B18))
        with self.subTest(".git/config is a symlink"):
            shutil.rmtree(os.path.join(self.root, "claude-library"))
            shutil.rmtree(os.path.join(self.world, "elsewhere"))
            self.make_repo("claude-library", CL_BASE)
            self.record()
            target = os.path.join(self.world, "elsewhere", "config-target")
            write(target, CL_BASE + noise(B18))
            os.remove(self.config_path("claude-library"))
            os.symlink(target, self.config_path("claude-library"))
            before = tree(self.world)
            lines = self.prune("claude-library")
            self.assertTrue(lines)
            self.assertEqual(tree(self.world), before)
            self.assertTrue(os.path.islink(self.config_path("claude-library")))
            self.assertEqual(read(target).decode(), CL_BASE + noise(B18))

    def test_rc15_a_repository_that_is_not_in_the_record_is_refused(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        self.make_repo("new-repo", CL_BASE + noise(B18))
        before = tree(self.world)
        lines = self.prune("new-repo")
        self.assertTrue(lines, "a refusal must be reported")
        self.assertEqual(tree(self.world), before)
        lines = self.prune("no-such-repo")
        self.assertEqual(tree(self.world), before)

    def test_rc15_a_missing_record_refuses(self):
        self.make_repo("claude-library", CL_BASE + noise(B18))
        before = tree(self.world)
        lines = self.prune("claude-library")
        self.assertTrue(lines)
        self.assertEqual(tree(self.world), before)

    def test_rc15_vii_the_live_shapes_give_exactly_the_prunable_sets(self):
        # claude-library: main (other keys) and this card's branch (it exists) stay; three old sections go.
        full = CL_BASE + noise(B18) + noise(B28) + noise(B29) + noise(B31)
        self.make_repo("claude-library", full, loose=[B31])
        # kanban-board: main, and the unmerged board-schema branch (it exists, other keys) stay; one goes.
        self.make_repo("kanban-board", KB_BASE + KB_UNMERGED + noise(B30), loose=[B4])
        self.record()
        lines = self.prune("claude-library")
        self.assertEqual(self.sections("claude-library"),
                         ["core", 'remote "origin"', 'branch "main"', 'branch "%s"' % B31])
        self.assertEqual(self.masked_count(lines), 3)
        self.assert_no_names("\n".join(lines), B18, B28, B29, B30)
        lines = self.prune("kanban-board")
        self.assertEqual(self.sections("kanban-board"),
                         ["core", 'remote "origin"', 'branch "main"', 'branch "%s"' % B4])
        self.assertEqual(read(self.config_path("kanban-board")).decode(), KB_BASE + KB_UNMERGED)
        self.assertEqual(self.masked_count(lines), 1)
        self.assert_no_names("\n".join(lines), B4, B30)
        self.check_ok()

    def test_rc15_the_report_is_masked_and_holds_no_personal_path(self):
        self.make_repo("claude-library", CL_BASE + noise(B18) + noise(B29))
        self.record()
        code, out, lines = self.hook(PRUNE % "claude-library")
        self.assertNotIn(self.world, out)
        home = os.path.expanduser("~")
        if home and home != "/":            # an empty or root HOME would match every path
            self.assertNotIn(home, out)
        self.assertNotIn("0.18", out)
        self.assertNotIn("agent-sandbox", out)

    def test_rc15_a_real_process_under_dash_i_prunes(self):
        self.make_repo("claude-library", CL_BASE + noise(B18))
        self.record()
        payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash",
                              "tool_input": {"command": PRUNE % "claude-library"}}).encode()
        r = subprocess.run([sys.executable, "-I", self.hook_file, "--hook"], input=payload, cwd=self.world,
                           env=clean_environ(), capture_output=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE)
        context = json.loads(r.stdout.decode())["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith("operator_hook: prune-branch-sections: "))
        self.check_ok()


# ----- 16: request mode is a dry run ------------------------------------------------------------------

class TestRequestMode(SyncBase, PruneBase):

    def test_rc16_prune_request_changes_nothing_and_says_what_the_hook_will_do(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        self.set_config("claude-library", CL_BASE + noise(B18) + noise(B28))
        before = tree(self.world)
        code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
        self.assertEqual(code, 0, out + err)
        self.assertEqual(tree(self.world), before, "request wrote")
        self.assertIn('[branch "<card branch>"]', out)
        self.assert_no_names(out, B18, B28)
        self.assertNotIn(self.world, out + err)
        want = self.masked_count([l for l in out.splitlines()])
        lines = self.prune("claude-library")
        self.assertEqual(self.masked_count(lines), want, "the dry run and the hook disagree on the count")

    def test_rc16_prune_request_prints_the_hooks_refusal_and_exits_1(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        self.set_config("claude-library", CL_BASE + "[user]\n\tname = somebody\n" + noise(B18))
        before = tree(self.world)
        code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
        self.assertEqual(code, 1, out + err)
        self.assertEqual(tree(self.world), before)
        message = "config differs from the guard record beyond prunable sections"
        self.assertIn(message, out)
        self.assertIn(message, " ".join(self.prune("claude-library")))

    def test_rc16_prune_request_with_nothing_to_prune(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        before = tree(self.world)
        code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
        self.assertEqual(code, 0, out + err)
        self.assertIn("nothing to prune", out)
        self.assertEqual(tree(self.world), before)

    def test_rc16_prune_request_refuses_what_the_hook_refuses(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        before = tree(self.world)
        for name in ("not-in-the-record", "../x", "Bad Name"):
            with self.subTest(name):
                code, out, err = self.run_main(["request", "prune-branch-sections", name])
                self.assertNotEqual(code, 0, out + err)
                self.assertEqual(tree(self.world), before)

    def test_rc16_sync_request_changes_nothing(self):
        self.expected_agents()
        write(os.path.join(self.agents, "old-generated.md"), self.generated("old-generated.md"))
        before = tree(self.world)
        net = self.good_net()
        code, out, err = self.run_main(["request", "sync-agents"], net=net)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(tree(self.world), before, "request wrote")
        self.assertEqual(net.urls, [API_URL, TAR_URL], "only the two fixed URLs")
        self.assertIn(SHA[:12], out)
        self.assertIn("2", out, "the dry run does not say how many profiles")
        self.assertNotIn(self.world, out + err)

    def test_rc16_sync_request_refusals_exit_1_and_local_mode_exits_0(self):
        before = tree(self.world)
        code, out, err = self.run_main(["request", "sync-agents"], net=FakeNet(tar=make_tar(
            good_members({"agents/evil.md": ("symlink", "/etc/hosts")}))))
        self.assertEqual(code, 1, out + err)
        self.assertEqual(tree(self.world), before)
        self.write_config(mode="local")
        net = self.good_net()
        code, out, err = self.run_main(["request", "sync-agents"], net=net)
        self.assertEqual(code, 0, out + err)
        self.assertIn("local mode: run sync_agents.py yourself", out)
        self.assertEqual(net.calls, [])

    def test_rc16_an_unknown_request_does_nothing(self):
        before = tree(self.world)
        for argv in (["request"], ["request", "format-disk"], ["request", "sync-agents", "extra"],
                     ["request", "prune-branch-sections"], ["nonsense"], []):
            with self.subTest(argv=argv):
                code, out, err = self.run_main(argv)
                self.assertNotEqual(code, 0, out + err)
                self.assertEqual(tree(self.world), before)
                self.assertEqual(self.net.calls, [])


# ----- 27 to 31: amendment 1 (spec 0.31 section 14) ------------------------------------------------------

def pycaches(top):
    return sorted(os.path.join(d, n) for d, ns, fs in os.walk(top) for n in ns if n == "__pycache__")


def purge_pycaches(top):
    for p in pycaches(top):
        shutil.rmtree(p, ignore_errors=True)


FAKE_NET_WRAPPER = """
import json, sys, types
sys.dont_write_bytecode = False        # the tool itself must turn bytecode off before it loads a copy
# Load the tool from source, not through a SourceFileLoader, so no cache file is written for the tool itself;
# only what the tool imports afterwards (git_guard.py, sync_agents.py) can be cached, and only if the flag is off.
mod = types.ModuleType("operator_hook_wrapped")
mod.__file__ = %(hook)r
with open(%(hook)r, "rb") as f:
    exec(compile(f.read(), %(hook)r, "exec"), mod.__dict__)
with open(%(flag)r, "w") as f:
    f.write(repr(sys.dont_write_bytecode))
with open(%(tar)r, "rb") as f:
    TAR = f.read()
class R:
    def __init__(self, b): self.b, self.p = b, 0
    def __enter__(self): return self
    def __exit__(self, *e): return False
    def read(self, n=-1):
        n = len(self.b) - self.p if n is None or n < 0 else n
        c = self.b[self.p:self.p + n]; self.p += len(c); return c
def fake(req, timeout=None, **kw):
    url = getattr(req, "full_url", req)
    if url.split("/")[2] == "api.github.com":
        return R(json.dumps({"sha": %(sha)r}).encode())
    return R(TAR)
mod.urlopen = fake
sys.exit(mod.main(["--hook"]))
"""


class TestAmendment(SyncBase, PruneBase):

    def hook_payload(self, command):
        return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash",
                           "tool_input": {"command": command}}).encode()

    def load_worktree(self):
        """The tool as the trigger command runs it: <workspace>/claude-library/tools/operator_hook.py, where
        <workspace> is the world (so <workspace>/operator is self.operator and its copies are in self.out)."""
        import importlib.util
        path = os.path.join(self.world, "claude-library", "tools", "operator_hook.py")
        write(path, read(os.path.join(LIBRARY, "tools", "operator_hook.py")))
        spec = importlib.util.spec_from_file_location("operator_hook_worktree", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def use_worktree(self):
        self.installed = self.mod
        self.mod = self.load_worktree()

    def use_installed(self):
        self.mod = self.installed

    # --- 13, frozen (code-reviewer note on the build refactor of section 14.4) -------------------------------
    GOLDEN_MARK = ("<!-- Generated from claude-library/agents/%s by tools/sync_agents.py. Do not edit: change the "
                   "source and sync again. -->")
    GOLDEN_LINE = ("**Before any work, read `claude-library/PLAYBOOK.md`:** how work is done here, step by step "
                   "(branches, tests first, committing, pushing, deleting safely, and what to do when stuck).")
    GOLDEN = {
        "alpha.md": ("---\nname: alpha\ndescription: \"A fixture profile.\"\ntools: Read, Bash\nmodel: haiku\n---\n"
                    + GOLDEN_MARK % "alpha.md" + "\n\n" + GOLDEN_LINE + "\n\n# Fixture (`[alpha]`)\n\nBody.\n"),
        "beta.md": ("---\nname: beta\ndescription: \"A fixture profile.\"\ntools: Read, Bash\nmodel: opus\n---\n"
                   + GOLDEN_MARK % "beta.md" + "\n\n" + GOLDEN_LINE + "\n\n# Fixture (`[beta]`)\n\nMore.\n"),
    }

    def test_rc13_golden_the_hook_and_sync_agents_both_write_these_exact_bytes(self):
        """The expected bytes are stored here, not computed, so a regression in the shared build() that hits the
        hook and sync_agents.py alike is still caught (the two-path comparison alone could not see it)."""
        self.assertEqual(self.expected_agents(), self.GOLDEN, "sync_agents.py itself no longer writes the golden")
        self.context(self.good_net())
        self.assertEqual(sorted(os.listdir(self.agents)), sorted(self.GOLDEN))
        for name, text in self.GOLDEN.items():
            self.assertEqual(read(os.path.join(self.agents, name)), text.encode("utf-8"), name)

    # --- 27: no bytecode -------------------------------------------------------------------------------

    def test_rc27_no_pycache_is_written_by_real_runs_of_the_hook(self):
        self.make_repo("claude-library", CL_BASE + noise(B18))
        self.record()
        tar = os.path.join(self.world, "fake.tar.gz")
        write(tar, make_tar(good_members()))
        flag = os.path.join(self.world, "flag")
        wrapper = os.path.join(self.world, "wrapper.py")
        write(wrapper, FAKE_NET_WRAPPER % {"hook": self.hook_file, "flag": flag, "tar": tar, "sha": SHA})
        purge_pycaches(self.world)          # the in-process load of setUp may have written one
        r = subprocess.run([sys.executable, "-I", self.hook_file, "--hook"], input=self.hook_payload(PRUNE % "claude-library"),
                           cwd=self.world, env=clean_environ(), capture_output=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE, "the prune did not run")
        r = subprocess.run([sys.executable, "-I", wrapper], input=self.hook_payload(SYNC), cwd=self.world,
                           env=clean_environ(), capture_output=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.agents, "alpha.md")), "the sync did not run: %r" % r.stdout)
        with self.subTest("sys.dont_write_bytecode is set by the tool's own code"):
            self.assertEqual(read(flag), b"True")
        with self.subTest("no __pycache__ anywhere in the world, <out> included"):
            self.assertEqual(pycaches(self.world), [])

    # --- 28: the work-tree layout ----------------------------------------------------------------------

    def test_rc28_the_work_tree_copy_finds_config_record_and_copies_and_agrees_with_the_hook(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        self.set_config("claude-library", CL_BASE + noise(B18) + noise(B28))
        self.use_worktree()
        before = tree(self.world)
        code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
        self.assertEqual(code, 0, out + err)
        self.assertEqual(tree(self.world), before, "request wrote")
        self.assertIn("would remove", out)
        want = self.masked_count(out.splitlines())
        self.assertEqual(want, 2)
        self.use_installed()
        lines = self.prune("claude-library")
        self.assertEqual(self.masked_count(lines), want, "the dry run and the hook disagree")
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE)

    def test_rc28_the_work_tree_copy_refuses_what_the_hook_refuses(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        self.set_config("claude-library", CL_BASE + "[user]\n\tname = somebody\n" + noise(B18))
        self.use_worktree()
        code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
        self.assertEqual(code, 1, out + err)
        self.use_installed()
        self.assertIn("config differs from the guard record beyond prunable sections", out)
        self.assertIn("config differs from the guard record beyond prunable sections",
                      " ".join(self.prune("claude-library")))

    def test_rc28_the_work_tree_copy_never_loads_code_from_its_own_work_tree(self):
        marker = os.path.join(self.world, "decoy-ran")
        decoy = "open(%r, 'w').close()\nraise SystemExit(99)\n" % marker
        for name in ("git_guard.py", "sync_agents.py"):
            write(os.path.join(self.world, "claude-library", "tools", name), decoy)
        self.make_repo("claude-library", CL_BASE)
        self.record()
        self.set_config("claude-library", CL_BASE + noise(B18))
        self.use_worktree()
        code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
        self.assertEqual(code, 0, out + err)
        code, out, err = self.run_main(["request", "sync-agents"], net=self.good_net())
        self.assertEqual(code, 0, out + err)
        self.assertFalse(os.path.exists(marker), "the work-tree copy loaded code from its own work tree")

    def test_rc28_request_sync_in_the_work_tree_layout_prints_the_pinned_dry_run_line(self):
        self.use_worktree()
        before = tree(self.world)
        code, out, err = self.run_main(["request", "sync-agents"], net=self.good_net())
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out.splitlines(), ["operator_hook: sync-agents: would sync 2 profiles from main %s: "
                                            "2 to write, 0 to remove" % SHA[:12]])
        self.assertEqual(tree(self.world), before)

    def test_rc28_a_missing_copy_refuses_with_run_init_in_both_layouts(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        self.set_config("claude-library", CL_BASE + noise(B18))
        os.remove(os.path.join(self.out, "git_guard.py"))
        os.remove(os.path.join(self.out, "sync_agents.py"))
        for layout in ("installed", "work-tree"):
            if layout == "work-tree":
                self.use_worktree()
            for argv in (["request", "prune-branch-sections", "claude-library"], ["request", "sync-agents"]):
                with self.subTest(layout=layout, argv=argv[1]):
                    before = tree(self.world)
                    code, out, err = self.run_main(argv, net=self.good_net())
                    self.assertEqual(code, 1, out + err)
                    self.assertIn("run agent_env.py init", out)
                    self.assertEqual(tree(self.world), before)
        self.use_installed()
        code, out, lines = self.hook(PRUNE % "claude-library")
        self.assertIn("run agent_env.py init", " ".join(lines))

    # --- 29: a network failure in request mode ---------------------------------------------------------

    def test_rc29_a_network_failure_in_request_mode_exits_0_and_the_hook_still_refuses(self):
        good_tar = make_tar(good_members())
        failures = [("URLError", urllib.error.URLError("no route")), ("TimeoutError", TimeoutError("timed out")),
                    ("OSError", OSError("refused")),
                    ("HTTPError", urllib.error.HTTPError(API_URL, 403, "forbidden", {}, None))]
        for exc_name, exc in failures:
            for where in ("the commit lookup", "the download"):
                label = "%s in %s" % (exc_name, where)
                net = (lambda: FakeNet(api=exc, tar=good_tar)) if where == "the commit lookup" else \
                      (lambda: FakeNet(tar=exc))
                with self.subTest(label):
                    before = tree(self.world)
                    code, out, err = self.run_main(["request", "sync-agents"], net=net())
                    self.assertEqual(code, 0, out + err)
                    self.assertEqual(tree(self.world), before, "request wrote")
                    self.assertIn("operator_hook: sync-agents: dry run: GitHub not reachable from here (%s); "
                                  "the hook fetches outside the sandbox" % type(exc).__name__, out)
                    if where == "the download":
                        self.assertIn(SHA[:12], out)
                    else:
                        self.assertNotIn(SHA[:12], out)
                    self.assertNotIn(self.world, out + err)
                    lines = self.assert_hook_refuses(label, net())
                    self.assertFalse([l for l in lines if "dry run:" in l], lines)

    def assert_hook_refuses(self, label, net):
        before = tree(self.world)
        code, out, lines = self.hook(SYNC, net=net)
        self.assertEqual(code, 0)
        self.lines_with(lines, "sync-agents")
        self.assertTrue(lines, "%s: the hook reported nothing" % label)
        self.assertFalse([l for l in lines if " synced " in l], lines)
        self.assertEqual(tree(self.world), before, "%s: the hook wrote" % label)
        return lines

    def test_rc29_a_content_refusal_in_request_mode_still_exits_1(self):
        net = FakeNet(tar=make_tar(good_members({"agents/evil.md": ("symlink", "/etc/hosts")})))
        code, out, err = self.run_main(["request", "sync-agents"], net=net)
        self.assertEqual(code, 1, out + err)
        self.assertNotIn("not reachable from here", out)

    # --- 30: sha, profile text, folders ------------------------------------------------------------------

    def test_rc30_an_upper_case_sha_is_refused(self):
        net = FakeNet(sha=SHA.upper(), tar=make_tar(good_members()))
        write(os.path.join(self.agents, "alpha.md"), "an earlier alpha\n")
        before = tree(self.world)
        lines = self.context(net)
        self.assertTrue(lines)
        self.assertFalse([l for l in lines if " synced " in l], lines)
        self.assertEqual(tree(self.world), before)
        self.assertEqual(net.urls, [API_URL], "the archive was downloaded for an upper-case sha")
        code, out, err = self.run_main(["request", "sync-agents"], net=FakeNet(sha=SHA.upper(), tar=make_tar(good_members())))
        self.assertEqual(code, 1, out + err)

    def test_rc30_a_missing_claude_folder_is_refused_and_not_created(self):
        shutil.rmtree(os.path.join(self.root, ".claude"))
        before = tree(self.world)
        lines = self.context(self.good_net())
        text = " ".join(lines)
        self.assertIn(".claude is missing", text)
        self.assertIn("run agent_env.py claude-settings", text)
        self.assertEqual(tree(self.world), before)
        self.assertFalse(os.path.lexists(os.path.join(self.root, ".claude")))
        code, out, err = self.run_main(["request", "sync-agents"], net=self.good_net())
        self.assertEqual(code, 1, out + err)
        self.assertEqual(tree(self.world), before)

    def test_rc30_a_missing_agents_folder_under_a_real_claude_folder_is_created_with_one_mkdir_and_synced(self):
        self.expected_agents()
        shutil.rmtree(self.agents)
        with self.subTest("the dry run says would create and writes nothing"):
            before = tree(self.world)
            code, out, err = self.run_main(["request", "sync-agents"], net=self.good_net())
            self.assertEqual(code, 0, out + err)
            self.assertIn("would create", out)
            self.assertEqual(tree(self.world), before)
            self.assertFalse(os.path.lexists(self.agents))
        with self.subTest("the hook creates it with one mkdir(0o755), never makedirs"):
            made = []
            real_mkdir = os.mkdir

            def mkdir(path, *a, **kw):
                if os.fspath(path) == self.agents:
                    made.append((a, kw))
                return real_mkdir(path, *a, **kw)
            with mock.patch.object(os, "mkdir", mkdir), \
                    mock.patch.object(os, "makedirs", side_effect=AssertionError("makedirs is not allowed")):
                lines = self.context(self.good_net())
            self.assertEqual(len(made), 1, made)
            mode = made[0][0][0] if made[0][0] else made[0][1].get("mode")
            self.assertEqual(mode, 0o755)
            self.assertIn("created <root>/.claude/agents", " ".join(lines))
            self.assertEqual(sorted(os.listdir(self.agents)), ["alpha.md", "beta.md"])
            self.assertTrue(stat.S_ISDIR(os.lstat(self.agents).st_mode))

    def test_rc30_the_new_folder_is_checked_again_after_the_mkdir(self):
        elsewhere = os.path.join(self.world, "elsewhere")
        os.makedirs(elsewhere)
        shutil.rmtree(self.agents)

        def racy_mkdir(path, *a, **kw):                 # a symlink appears where the folder should be
            os.symlink(elsewhere, path)
        with mock.patch.object(os, "mkdir", racy_mkdir):
            lines = self.context(self.good_net())
        self.assertFalse([l for l in lines if " synced " in l], lines)
        self.assertEqual(os.listdir(elsewhere), [], "the hook wrote through a symlink")

    def test_rc30_a_profile_that_is_not_utf8_refuses_the_whole_action(self):
        members = good_members({"agents/delta.md": b"---\nname: delta\n\xff\xfe\n---\n"})
        self.assert_refused("not utf-8", FakeNet(tar=make_tar(members)))
        self.assertFalse(os.path.exists(os.path.join(self.agents, "beta.md")))

    def test_rc30_a_profile_with_a_problem_refuses_the_whole_action(self):
        for label, bad in (("an unknown tier", profile("delta", tier="Bogus")),
                           ("a name that differs from the file", profile("other")),
                           ("no front matter", "no front matter here\n")):
            with self.subTest(label):
                members = good_members({"agents/delta.md": bad.encode()})
                lines = self.assert_refused(label, FakeNet(tar=make_tar(members)))
                self.assertIn("profile problems on main %s; nothing written" % SHA[:12], " ".join(lines))
                self.assertFalse(os.path.exists(os.path.join(self.agents, "beta.md")))
                code, out, err = self.run_main(["request", "sync-agents"], net=FakeNet(tar=make_tar(members)))
                self.assertEqual(code, 1, out + err)

    def test_rc30_crlf_profiles_give_the_same_bytes_as_sync_agents(self):
        crlf = {n: t.replace("\n", "\r\n").encode() for n, t in PROFILES.items()}
        cr = {"alpha.md": PROFILES["alpha.md"].replace("\n", "\r").encode()}
        expected = self.expected_agents()
        for label, files in (("CRLF", crlf), ("CR", dict(crlf, **cr))):
            with self.subTest(label):
                shutil.rmtree(self.agents)
                os.makedirs(self.agents)
                members = {"agents/" + n: d for n, d in files.items()}
                members["README.md"] = b"x\n"
                self.context(FakeNet(tar=make_tar(members)))
                for name, text in expected.items():
                    self.assertEqual(read(os.path.join(self.agents, name)), text.encode("utf-8"), name)

    # --- 31: request exit codes --------------------------------------------------------------------------

    def test_rc31_request_exit_codes(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        before = tree(self.world)
        usage = [["request"], ["request", "format-disk"], ["request", "sync-agents", "extra"],
                 ["request", "prune-branch-sections"], ["request", "prune-branch-sections", "a", "b"],
                 ["request", "prune-branch-sections", "../x"], ["request", "prune-branch-sections", "Bad Name"],
                 ["request", "prune-branch-sections", "-x"], ["request", "prune-branch-sections", ""]]
        for argv in usage:
            with self.subTest(argv=argv):
                net = FakeNet()
                code, out, err = self.run_main(argv, net=net)
                self.assertEqual(code, 2, out + err)
                self.assertEqual(net.calls, [])
                self.assertEqual(tree(self.world), before)
        with self.subTest("a pattern-valid name that is not in the record is 1"):
            code, out, err = self.run_main(["request", "prune-branch-sections", "not-in-the-record"])
            self.assertEqual(code, 1, out + err)
        with self.subTest("a missing guard record is 1"):
            os.remove(self.record_file)
            code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
            self.assertEqual(code, 1, out + err)
            self.assertIn("no guard record", out)
        with self.subTest("nothing to do is 0"):
            self.record()
            code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
            self.assertEqual(code, 0, out + err)
        with self.subTest("a missing guard copy in <out> is 1 for the work-tree copy"):
            self.use_worktree()
            os.remove(os.path.join(self.out, "git_guard.py"))
            code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
            self.assertEqual(code, 1, out + err)
            self.assertIn("run agent_env.py init", out)


# ----- [security] review of card 0.31: finding 4 (must fix) and findings 1, 2, 3, 5 ---------------------------
#
# Names the code must provide (the tests use them as given):
#   MAX_UNPACKED  = 64 * 1024 * 1024   bytes of DECOMPRESSED archive the tool will read, tar headers, long-name
#                                      and pax data and end padding included (not only the sum of member.size)
#   MAX_MEMBERS   = 20000              members the archive may hold, counting every header
#   read_profiles bounds both before any tarfile read; a gzip with data after its member is refused

def tar_bytes(members, fmt=tarfile.GNU_FORMAT, pax=None, top="claude-library-" + SHA):
    """An uncompressed tar. `members` is {relative path under top: bytes}; `pax` is {pax key: value} put on the
    first member."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=fmt) as tf:
        for i, (rel, data) in enumerate(members.items()):
            info = tarfile.TarInfo(top + "/" + rel)
            info.size = len(data)
            info.mode = 0o644
            if pax and i == 0:
                info.pax_headers = dict(pax)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def gz(data):
    import gzip
    return gzip.compress(data, 1, mtime=0)


class TestArchiveBounds(SyncBase):
    """Finding 4: the bound is on the decompressed bytes, checked before any tarfile read."""

    CAP = 64 * 1024

    def assert_bounded(self, label, archive, text="too much data"):
        """Refused with `text`, nothing written, and the archive was never handed to tarfile."""
        with mock.patch.object(self.mod, "MAX_UNPACKED", self.CAP), \
                mock.patch.object(self.mod, "MAX_MEMBERS", 20000, create=True), \
                mock.patch.object(tarfile, "open", wraps=tarfile.open) as opened:
            lines = self.assert_refused(label, FakeNet(tar=archive))
        joined = " ".join(lines)
        self.assertIn(text, joined, label)
        self.assertIn("nothing written", joined, label)
        self.assertEqual(opened.call_count, 0, "%s: tarfile read the archive before the bound refused it" % label)
        return lines

    def test_sec4_f_the_unpacked_cap_is_64_mib(self):
        self.assertEqual(self.mod.MAX_UNPACKED, 64 * 1024 * 1024)

    def test_sec4_f_the_member_cap_is_20000(self):
        self.assertEqual(getattr(self.mod, "MAX_MEMBERS", None), 20000)

    def test_sec4_a_a_gzip_that_inflates_past_the_cap_is_refused(self):
        # Every member is small, so the sum of member.size is far under the cap; the zeros after the tar's end
        # marker are what makes the stream big. The old check cannot see them.
        padded = gz(tar_bytes(good_members()) + b"\0" * (self.CAP * 4))
        self.assertLess(len(padded), 20 * 1024, "fixture: the archive is small, the stream is not")
        self.assert_bounded("zeros after the end of the tar", padded)

    def test_sec4_a_the_bound_is_on_the_stream_not_on_one_gzip_member(self):
        raw = tar_bytes(good_members())
        for label, archive in (("two members that together pass the cap",
                                gz(raw) + gz(b"\0" * (self.CAP * 2))),):
            with self.subTest(label):
                self.assert_bounded(label, archive, text="")

    def test_sec4_b_data_after_the_gzip_member_is_refused(self):
        raw = tar_bytes(good_members())
        good = gz(raw)
        for label, archive in (("a second gzip member", good + gz(b"more data")),
                               ("a second gzip member that is a whole tar", good + gz(raw)),
                               ("garbage after the member", good + b"not a gzip stream"),
                               ("one byte after the member", good + b"x"),
                               ("zero padding after the member", good + b"\0" * 512)):
            with self.subTest(label):
                self.assert_bounded(label, archive, text="")

    def test_sec4_c_a_gnu_long_name_that_declares_a_huge_size_is_refused(self):
        name = "agents/" + "a" * (self.CAP * 3) + ".md"
        archive = gz(tar_bytes({name: b"---\n---\n", "agents/alpha.md": PROFILES["alpha.md"].encode()}))
        self.assertLess(len(archive), 20 * 1024)
        self.assert_bounded("a long-name record of three times the cap", archive)

    def test_sec4_c_a_pax_header_that_declares_a_huge_size_is_refused(self):
        members = good_members()
        archive = gz(tar_bytes(members, fmt=tarfile.PAX_FORMAT, pax={"comment": "x" * (self.CAP * 3)}))
        self.assertLess(len(archive), 20 * 1024)
        self.assert_bounded("a pax record of three times the cap", archive)

    def test_sec4_d_too_many_members_are_refused(self):
        many = {"docs/f%d.txt" % i: b"" for i in range(60)}
        archive = make_tar(good_members(many))
        with mock.patch.object(self.mod, "MAX_MEMBERS", 50, create=True):
            lines = self.assert_refused("60 members, cap 50", FakeNet(tar=archive))
        self.assertIn("nothing written", " ".join(lines))

    def test_sec4_d_directories_and_empty_files_count_alike(self):
        buf = io.BytesIO()
        top = "claude-library-" + SHA
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, text in PROFILES.items():
                info = tarfile.TarInfo("%s/agents/%s" % (top, name))
                info.size = len(text.encode())
                tf.addfile(info, io.BytesIO(text.encode()))
            for i in range(60):
                info = tarfile.TarInfo("%s/dir%d" % (top, i))
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
        with mock.patch.object(self.mod, "MAX_MEMBERS", 50, create=True):
            self.assert_refused("63 members of which 60 folders, cap 50", FakeNet(tar=buf.getvalue()))
        with mock.patch.object(self.mod, "MAX_MEMBERS", 100, create=True):
            lines = self.context(FakeNet(tar=buf.getvalue()))
        self.assertIn("synced 2 profiles", " ".join(lines), "fixture: under a higher cap the archive is fine")

    def test_sec4_e_an_archive_just_under_the_member_cap_works(self):
        archive = make_tar(good_members({"docs/f%d.txt" % i: b"" for i in range(40)}))   # 45 members
        with mock.patch.object(self.mod, "MAX_MEMBERS", 50, create=True):
            lines = self.context(FakeNet(tar=archive))
        self.assertIn("synced 2 profiles", " ".join(lines))
        self.assertEqual(sorted(os.listdir(self.agents)), ["alpha.md", "beta.md"])

    def test_sec4_e_an_archive_whose_stream_is_exactly_the_cap_works_and_one_byte_more_is_refused(self):
        raw = tar_bytes(good_members())
        archive = gz(raw)
        with self.subTest("stream == cap"):
            with mock.patch.object(self.mod, "MAX_UNPACKED", len(raw)):
                lines = self.context(FakeNet(tar=archive))
            self.assertIn("synced 2 profiles", " ".join(lines))
        with self.subTest("stream == cap + 1"):
            shutil.rmtree(self.agents)
            os.makedirs(self.agents)
            with mock.patch.object(self.mod, "MAX_UNPACKED", len(raw) - 1):
                lines = self.assert_refused("one byte over", FakeNet(tar=archive))
            self.assertIn("too much data", " ".join(lines))

    def test_sec4_e_a_real_size_archive_under_the_real_caps_is_unchanged(self):
        # Defaults, nothing patched: the existing archives still work (the byte-identical tests cover content).
        lines = self.context(self.good_net())
        self.assertIn("synced 2 profiles", " ".join(lines))

    def test_sec4_the_dry_run_applies_the_same_bounds(self):
        padded = gz(tar_bytes(good_members()) + b"\0" * (self.CAP * 4))
        before = tree(self.world)
        with mock.patch.object(self.mod, "MAX_UNPACKED", self.CAP):
            code, out, err = self.run_main(["request", "sync-agents"], net=FakeNet(tar=padded))
        self.assertEqual(code, 1, out + err)
        self.assertIn("too much data", out)
        self.assertEqual(tree(self.world), before)


class TestRedirects(HookTest):
    """Finding 5: a redirect may go to either fixed host over https on 443, with no userinfo. Not same-host-only:
    GitHub redirects api.github.com to codeload.github.com by design (spec 4.3)."""

    def follow(self, start, target):
        import urllib.request
        handler = self.mod._SameHosts()
        return handler.redirect_request(urllib.request.Request(start), None, 302, "Found", {}, target)

    def test_sec5_redirects_to_the_two_hosts_over_https_are_followed(self):
        for start, target in (("https://api.github.com/repos/o/r/tarball/x", "https://codeload.github.com/o/r/legacy.tar.gz/x"),
                              ("https://codeload.github.com/o/r/tar.gz/x", "https://codeload.github.com/o/r/tar.gz/y"),
                              ("https://api.github.com/a", "https://api.github.com/b"),
                              ("https://api.github.com/a", "https://api.github.com:443/b"),
                              ("https://api.github.com/a", "https://codeload.github.com:443/b?x=1")):
            with self.subTest(target):
                self.assertIsNotNone(self.follow(start, target))

    def test_sec5_a_port_other_than_443_is_refused(self):
        for target in ("https://api.github.com:8443/x", "https://codeload.github.com:80/x",
                       "https://api.github.com:22/x", "https://codeload.github.com:444/x",
                       "https://api.github.com:0/x"):
            with self.subTest(target):
                with self.assertRaises(urllib.error.URLError):
                    self.follow("https://api.github.com/a", target)

    def test_sec5_userinfo_is_refused(self):
        at = chr(64)                    # built, so the privacy scan does not read these URLs as email addresses
        for target in ("https://user" + at + "api.github.com/x", "https://user:pw" + at + "codeload.github.com/x",
                       "https://:pw" + at + "api.github.com/x", "https://" + at + "api.github.com/x",
                       "https://api.github.com" + at + "codeload.github.com/x"):
            with self.subTest(target):
                with self.assertRaises(urllib.error.URLError):
                    self.follow("https://api.github.com/a", target)

    def test_sec5_other_schemes_and_hosts_are_still_refused(self):
        for target in ("http://api.github.com/x", "https://github.com/x", "https://evil.example/x",
                       "https://api.github.com.evil.example/x", "https://raw.githubusercontent.com/x",
                       "ftp://api.github.com/x", "//api.github.com/x"):
            with self.subTest(target):
                with self.assertRaises(urllib.error.URLError):
                    self.follow("https://api.github.com/a", target)


class TestPruneSecurityFindings(PruneBase):


    def append_to_guard_copy(self, text):
        with open(os.path.join(self.out, "git_guard.py"), "ab") as f:
            f.write(text.encode())

    # --- finding 1: a carriage return refuses ---------------------------------------------------------------

    CR_CONFIGS = [
        ("backslash then CRLF before a section", CL_BASE + "[alias]\n\tp = push \\\r\n" + noise(B18)),
        ("backslash then CRLF in a noise-looking value", CL_BASE + noise(B18) + "[alias]\n\tq = a \\\r\n[branch \"x\"]\n"),
        ("plain CRLF on one line", CL_BASE + "[user]\r\n\tname = somebody\n" + noise(B18)),
        ("plain CRLF on the noise itself", CL_BASE + noise(B18).replace("\n", "\r\n")),
        ("a lone CR", CL_BASE + "[user]\n\tname = some\rbody\n" + noise(B18)),
        ("every line CRLF", (CL_BASE + noise(B18)).replace("\n", "\r\n")),
    ]

    def assert_cr_refused(self, label, config, recorded_with_noise):
        shutil.rmtree(os.path.join(self.root, "claude-library"), ignore_errors=True)
        self.make_repo("claude-library", config if recorded_with_noise else CL_BASE)
        self.record()
        if not recorded_with_noise:
            self.set_config("claude-library", config)
        before = tree(self.world)
        lines = self.prune("claude-library")
        self.assertEqual(tree(self.world), before, "%s: something was written" % label)
        text = " ".join(lines)
        self.assertTrue(lines, "%s: a refusal must be reported" % label)
        self.assertNotIn('[branch "<card branch>"]', text, "%s: it reported a prune" % label)
        self.assertNotIn("nothing to prune", text, "%s: a refusal, not a clean no-op" % label)
        code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
        self.assertEqual(code, 1, "%s: the dry run must refuse too: %s%s" % (label, out, err))
        self.assertEqual(tree(self.world), before)

    def test_sec1_a_carriage_return_in_the_config_refuses_and_changes_nothing(self):
        for label, config in self.CR_CONFIGS:
            for recorded in (True, False):
                with self.subTest("%s, noise %s the record" % (label, "inside" if recorded else "after")):
                    self.assert_cr_refused(label, config, recorded)

    # --- finding 2: the record's names follow the config -----------------------------------------------------

    def test_sec2_a_prune_that_updates_the_digest_refreshes_the_names_in_the_same_write(self):
        self.make_repo("claude-library", CL_BASE + noise(B18) + noise(B28) + noise(B29))
        self.make_repo("kanban-board", KB_BASE + KB_UNMERGED, loose=[B4])
        self.record()
        before = self.record_data()
        guard = self.load_guard()
        self.assertNotEqual(before["repositories"]["claude-library"]["names"],
                            guard.config_names(CL_BASE.encode()), "fixture: the names must change")
        self.prune("claude-library")
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE)
        expect = json.loads(json.dumps(before))
        entry = expect["repositories"]["claude-library"]
        entry["config"] = sha256_text(CL_BASE)
        entry["names"] = guard.config_names(CL_BASE.encode())
        self.assertEqual(self.record_data(), expect, "more than config and names changed, or names are stale")
        self.check_ok()

    def test_sec2_the_names_keep_the_sections_that_stay(self):
        self.make_repo("claude-library", CL_BASE + noise(B18) + noise(B31), loose=[B31])
        self.record()
        guard = self.load_guard()
        self.prune("claude-library")
        kept = CL_BASE + noise(B31)
        self.assertEqual(read(self.config_path("claude-library")).decode(), kept)
        self.assertEqual(self.record_data()["repositories"]["claude-library"]["names"],
                         guard.config_names(kept.encode()))

    def test_sec2_a_prune_that_leaves_the_record_alone_leaves_it_byte_identical(self):
        self.make_repo("claude-library", CL_BASE)
        self.record()
        record_before = read(self.record_file)
        self.set_config("claude-library", CL_BASE + noise(B18))
        self.prune("claude-library")
        self.assertEqual(read(self.record_file), record_before)

    # --- finding 3: a failure after the write says so ----------------------------------------------------------

    AFTER = ("operator_hook: prune-branch-sections: failed (%s) after .git/config was written; "
             "run git_guard.py check and route to [security]")

    def test_sec3_a_guard_check_that_raises_after_the_write_is_reported_as_such(self):
        self.make_repo("claude-library", CL_BASE + noise(B18))
        self.record()
        self.append_to_guard_copy("\n\ndef _boom(names):\n    raise RuntimeError('x')\n\n\ncmd_check = _boom\n")
        lines = self.prune("claude-library")
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE, "fixture: the write happened")
        self.assertIn(self.AFTER % "RuntimeError", lines)
        self.assertNotIn("nothing more was done", " ".join(lines))

    def test_sec3_a_record_write_that_raises_after_the_config_write_is_reported_as_such(self):
        self.make_repo("claude-library", CL_BASE + noise(B18))
        self.record()
        self.append_to_guard_copy("\n\ndef _bad(repos):\n    raise OSError('x')\n\n\nwrite_record = _bad\n")
        lines = self.prune("claude-library")
        self.assertEqual(read(self.config_path("claude-library")).decode(), CL_BASE, "fixture: the write happened")
        self.assertIn(self.AFTER % "OSError", lines)

    def test_sec3_a_failure_before_the_write_still_says_nothing_more_was_done(self):
        self.make_repo("claude-library", CL_BASE + noise(B18))
        self.record()
        config_before = read(self.config_path("claude-library"))
        with mock.patch.object(self.mod, "write_atomic", side_effect=PermissionError("x")):
            lines = self.prune("claude-library")
        self.assertEqual(read(self.config_path("claude-library")), config_before)
        self.assertEqual(lines, ["operator_hook: prune-branch-sections: failed (PermissionError); "
                                 "nothing more was done"])

    def test_sec3_an_error_after_the_write_in_request_mode_cannot_happen_the_dry_run_never_writes(self):
        self.make_repo("claude-library", CL_BASE + noise(B18))
        self.record()
        self.append_to_guard_copy("\n\ndef _boom(names):\n    raise RuntimeError('x')\n\n\ncmd_check = _boom\n")
        before = tree(self.world)
        code, out, err = self.run_main(["request", "prune-branch-sections", "claude-library"])
        self.assertEqual(code, 0, out + err)
        self.assertEqual(tree(self.world), before)


if __name__ == "__main__":
    unittest.main()
