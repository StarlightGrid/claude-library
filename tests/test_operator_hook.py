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
        self.expected_agents()
        net = self.good_net(good_members({"docs/guide.md": b"x", "agents/README.txt": b"x",
                                          "agents/Bad Name.md": b"x", "agents/sub/deep.md": b"x"}))
        self.context(net)
        self.assertEqual(sorted(os.listdir(self.agents)), ["alpha.md", "beta.md"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.root, ".claude"))), ["agents"])
        self.assertEqual(sorted(os.listdir(self.root)), [".claude"])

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

    def test_rc15_ii_noise_inside_the_record_removes_it_and_updates_only_that_digest(self):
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
        expect["repositories"]["claude-library"]["config"] = sha256_text(CL_BASE)
        self.assertEqual(after, expect, "the record changed in more than that repository's config digest")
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
        ("CRLF line ends", '[branch "card/0.40-odd"]\r\n\tvscode-merge-base = origin/main\r\n'),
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
        self.assertNotIn(os.path.expanduser("~"), out)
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


if __name__ == "__main__":
    unittest.main()
