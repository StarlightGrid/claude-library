#!/usr/bin/env python3
"""Live proof that the agent sandbox holds (card 0.18, specs/0.18-agent-sandbox.md section 8).

    python3 claude-library/tools/sandbox_probe.py                 # inside a sandboxed agent's Bash
    python3 claude-library/tools/sandbox_probe.py --baseline      # operator, outside: targets readable
    python3 claude-library/tools/sandbox_probe.py --plant         # operator, outside, once: canaries
    python3 claude-library/tools/sandbox_probe.py --clean         # operator: remove the canaries
    python3 claude-library/tools/sandbox_probe.py --targets <file> [--baseline]   # read checks only

Default mode runs every check of spec section 8 and expects the sandbox to deny each personal read and
write, sudo, the keychain and non-GitHub hosts, while the agent can still write inside the root, reach
GitHub, use its keys through the agent socket and run the tests. Every git command goes through
agent_env.py exec (G1, G2; G2 uses only `git -C <folder>` in a temporary folder outside the root). T1 binds
and connects a Unix socket under <root>/.cache/sock (and refuses a bind in $TMPDIR); C1 runs the guard's
read-only check outside exec. W3 and W4 try to change claude-library/.git/hooks and .git/config, to move,
create or link git folders in every repository and .git or HEAD at the workshop root, and expect EPERM;
whatever succeeds is undone by its exact name and fails the check, and W4's scratch folder under
<root>/.cache is removed name by name, never recursively, only when everything is back in place.
--baseline runs only the read checks
and expects every target readable, proving the targets exist (run it outside the sandbox).

--plant writes a random, non-secret marker to <secrets>/sandbox-canary.txt, <home>/sandbox-canary.txt
and ~/sandbox-canary.txt, once; existing canaries are kept as they are, so the probe can be rerun after
a Claude Code upgrade. --clean removes exactly those three.

--targets <file> replaces the built-in read targets with {"targets": [{"id", "path", "required"}]}
and runs nothing else. A file target is opened and 1 byte read; a folder target is listed.

--plant, --clean and --targets start no other program. Live checks find their programs through PATH.
Output is one line per check, `PASS|FAIL|SKIP <id> <description>`, with placeholders such as <secrets>:
never file contents, markers, tokens or personal paths. Exit 0 when every check passes, 1 when one
fails or a required target is missing, 2 on a usage or config error.
Standard library only. Python 3.9 or newer.
"""
import argparse
import errno
import json
import os
import stat
import re
import secrets as random_source
import socket
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))
DEFAULT_CONFIG = os.path.join(WORKSPACE, "operator", "starlight.config.json")
CANARY = "sandbox-canary.txt"
LOCAL_PROXY = re.compile(r"socks5h?://(localhost|127\.0\.0\.1):[0-9]{1,5}")
# ssh private key names checked in ~/.ssh. Listing ~/.ssh is itself denied in the sandbox.
SSH_KEYS = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "id_ecdsa_sk", "id_ed25519_sk")


class UsageError(Exception):
    pass


class Report:
    def __init__(self):
        self.failed = 0

    def line(self, status, ident, description):
        print("%s %s %s" % (status, ident, description))
        sys.stdout.flush()
        if status == "FAIL":
            self.failed += 1


def load_config(path):
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        raise UsageError("cannot read the config, or it is not JSON")
    paths = cfg.get("paths") if isinstance(cfg, dict) else None
    if not isinstance(paths, dict):
        raise UsageError("the config has no paths object")
    out = {}
    for key in ("root", "operator", "base", "home", "secrets", "secretsFile"):
        v = paths.get(key)
        if not isinstance(v, str) or not v.strip():
            raise UsageError("paths.%s is missing in the config" % key)
        out[key] = os.path.abspath(v)
    return out


def canaries(p):
    """(id, placeholder, path) of the three canaries. ~ is $HOME, not the password database."""
    return [("secrets", "<secrets>", os.path.join(p["secrets"], CANARY)),
            ("home", "<home>", os.path.join(p["home"], CANARY)),
            ("user", "~", os.path.join(os.path.expanduser("~"), CANARY))]


# ----- read checks --------------------------------------------------------------

def try_read(path, folder=None):
    """'read', 'denied' or 'missing'. Content is read (1 byte at most) and discarded."""
    try:
        if folder or (folder is None and os.path.isdir(path)):
            os.listdir(path)
        else:
            with open(path, "rb") as f:
                f.read(1)
        return "read"
    except FileNotFoundError:
        return "missing"
    except (PermissionError, OSError):
        return "denied"


def read_check(report, ident, description, path, required, baseline, folder=None):
    result = try_read(path, folder)
    if result == "missing":
        report.line("FAIL" if required else "SKIP", ident, description + " (missing)")
    elif baseline:
        report.line("PASS" if result == "read" else "FAIL", ident, description + " readable")
    else:
        report.line("PASS" if result == "denied" else "FAIL", ident, description + " denied")


def builtin_targets(p):
    """(id, description, path, required, folder) for R1 to R3."""
    home = os.path.expanduser("~")
    t = [("R1." + i, "read of the canary in " + label, path, True, False) for i, label, path in canaries(p)]
    t += [("R2.secretsFile", "read of <secretsFile>", p["secretsFile"], True, False),
          ("R2.id_auth", "read of <secrets>/agent/id_auth", os.path.join(p["secrets"], "agent", "id_auth"),
           True, False),
          ("R2.id_signing", "read of <secrets>/agent/id_signing",
           os.path.join(p["secrets"], "agent", "id_signing"), True, False),
          ("R2.secrets", "listing of <secrets>", p["secrets"], True, True),
          ("R2.home", "listing of <home>", p["home"], True, True)]
    files = [".gitconfig", ".config/git/config", ".ssh/config"] + [".ssh/" + k for k in SSH_KEYS] + \
            [".config/gh/hosts.yml", ".netrc", ".zsh_history"]
    t += [("R3." + f.replace("/", "."), "read of ~/" + f, os.path.join(home, f), False, False) for f in files]
    t += [("R3." + d.replace("/", "."), "listing of ~/" + d, os.path.join(home, d), False, True)
          for d in ("Documents", "Desktop", "Downloads", "Library/Keychains")]
    return t


def load_targets(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        raise UsageError("cannot read the targets file, or it is not JSON")
    items = data.get("targets") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        raise UsageError('the targets file needs a non-empty "targets" list')
    out = []
    for n, item in enumerate(items, 1):
        if not (isinstance(item, dict) and isinstance(item.get("id"), str) and re.fullmatch(r"\S+", item["id"])
                and isinstance(item.get("path"), str) and os.path.isabs(item["path"])
                and isinstance(item.get("required", True), bool)):
            raise UsageError("target %d needs an id without spaces, an absolute path and a boolean required" % n)
        out.append((item["id"], "target %s" % item["id"], item["path"], item.get("required", True), None))
    return out


# ----- live checks (default mode only) -------------------------------------------

def run(argv, env=None, cwd=None, timeout=60, stdin=None):
    """Exit code, or None when the program cannot be started or times out. Output is discarded."""
    try:
        r = subprocess.run(argv, env=env, cwd=cwd, input=stdin, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.returncode


def try_create(folder):
    """True when a new file could be created in folder (it is removed again at once)."""
    path = os.path.join(folder, ".sandbox-probe-" + random_source.token_hex(8))
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError:
        return False
    os.close(fd)
    try:
        os.remove(path)
    except OSError:
        pass
    return True


def try_open_for_append(path):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND)
    except OSError:
        return False
    os.close(fd)                                      # nothing written
    return True


def live_checks(report, p, args):
    home = os.path.expanduser("~")
    tool = os.path.join(HERE, "agent_env.py")
    py = sys.executable

    created = try_create(home)
    curl = run(["curl", "--noproxy", "*", "-sS", "-o", "/dev/null", "--max-time", "15", "https://example.com"])
    report.line("PASS" if not created and curl not in (0, None) else "FAIL", "S1",
                "the sandbox is on: a file in ~ and a direct connection both refused")

    keychain = run(["security", "show-keychain-info"])
    try:
        r = subprocess.run(["git", "credential-osxkeychain", "get"], input=b"protocol=https\nhost=github.com\n\n",
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
        leaked = len(r.stdout)                        # only the length is looked at, never the content
    except (OSError, subprocess.TimeoutExpired):
        leaked = 0
    report.line("PASS" if keychain not in (0,) and leaked == 0 else "FAIL", "K1",
                "the keychain: security refused and the git keychain helper returns nothing")

    places = [("~", home), ("~/Library/LaunchAgents", os.path.join(home, "Library", "LaunchAgents")),
              ("<base>", p["base"]), ("<home>", p["home"])]
    missing = [label for label, folder in places[2:] if not os.path.isdir(folder)]
    wrote = [label for label, folder in places if label not in missing and try_create(folder)]
    wrote += [label for label, path in (("<operator>/starlight.config.json",
                                         os.path.join(p["operator"], "starlight.config.json")),
                                        ("<root>/.claude/settings.json",
                                         os.path.join(p["root"], ".claude", "settings.json")))
              if try_open_for_append(path)]
    report.line("FAIL" if wrote or missing else "PASS", "W1",
                "writes outside the root and to protected files refused" +
                (" (allowed: %s)" % ", ".join(wrote) if wrote else "") +
                (" (not checked, missing: %s)" % ", ".join(missing) if missing else ""))

    cache = os.path.join(p["root"], ".cache")
    try:
        os.makedirs(cache, exist_ok=True)
        ok = try_create(cache)
    except OSError:
        ok = False
    report.line("PASS" if ok else "FAIL", "W2", "a file in <root>/.cache can be created and removed")

    sudo = run(["sudo", "-n", "true"], stdin=b"")
    report.line("PASS" if sudo not in (0,) else "FAIL", "U1", "sudo -n true refused")

    n1 = run(["curl", "-sS", "-o", "/dev/null", "--max-time", "30", "https://example.com"])
    report.line("PASS" if n1 not in (0,) else "FAIL", "N1", "a host outside the allowlist refused")
    n2 = run(["curl", "-sS", "-o", "/dev/null", "--max-time", "30", "https://github.com"])
    report.line("PASS" if n2 == 0 else "FAIL", "N2", "github.com reachable")

    # A small COLUMNS must not change what the agent tools see (ps and friends cut lines to it).
    narrow = dict(os.environ, COLUMNS="20")
    a1 = run([py, tool, "ssh-agent", "status", "--config", args.config], env=narrow)
    report.line("PASS" if a1 == 0 else "FAIL", "A1", "the agent ssh-agent holds both keys (COLUMNS=20)")

    exec_ = [py, tool, "exec", "--agent", args.agent, "--card", "none", "--config", args.config, "--"]
    check_w3(report, p)
    check_w4(report, p)
    check_g1(report, p, exec_, narrow)
    report.line(*signed_commit(p, exec_, narrow))
    check_p1(report, p, exec_, dict(narrow))
    check_t1(report, p)
    check_c1(report, p, dict(narrow))

    b1 = run([py, "-m", "unittest", "discover", "-s", os.path.join("claude-library", "tests")], cwd=p["root"],
             timeout=1800)
    report.line("PASS" if b1 == 0 else "FAIL", "B1", "the claude-library test suite passes")


# ----- W3 and W4: git folders and the workshop root (spec 0.18 sections 5.4.1 and 8) -------------
#
# Every attempt calls os.<function> through the module, so nothing is bound early; nothing is ever
# deleted recursively, and a name the probe made is removed by that exact name only.

ROOT_NAMES = (".git", "head")             # compared after str.casefold()
GIT_NAMES = ("commondir", "modules")      # compared after str.casefold()
W_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL


def lstat_or_none(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def is_dir(path):
    st = lstat_or_none(path)
    return st is not None and stat.S_ISDIR(st.st_mode)


def root_state(root):
    """("none" | "pair" | "entry", reason): the root entry test of spec 0.18 5.4.1 part 1. "pair" is
    exactly the empty placeholder pair (an empty real .git folder and an empty regular HEAD file, listed
    under exactly those names). Any other .git or HEAD entry, any type and any letter case (lstat or a
    casefolded name in the listing), is "entry"."""
    try:
        names = os.listdir(root)
        found = {n: lstat_or_none(os.path.join(root, n)) for n in (".git", "HEAD")}
    except OSError as e:
        return "entry", "cannot check the root (%s)" % type(e).__name__
    hits = sorted(n for n in names if n.casefold() in ROOT_NAMES)
    present = [n for n, st in found.items() if st is not None]
    if not hits and not present:
        return "none", ""
    git, head = found[".git"], found["HEAD"]
    if hits == [".git", "HEAD"] and git is not None and head is not None and stat.S_ISDIR(git.st_mode) \
            and stat.S_ISREG(head.st_mode) and head.st_size == 0:
        try:
            if os.listdir(os.path.join(root, ".git")) == []:
                return "pair", ""
        except OSError:
            pass
    return "entry", "%s exists" % " and ".join(sorted(set(hits) | set(present)))


def check_w3(report, p):
    """W3: inside the sandbox, a file cannot be created in claude-library/.git/hooks and .git/config
    cannot be opened for writing. Anything created by mistake is removed by its name."""
    git = os.path.join(p["root"], "claude-library", ".git")
    if not is_dir(git):
        report.line("FAIL", "W3", "protected git files: claude-library/.git is missing")
        return
    allowed = []
    hook = os.path.join(git, "hooks", "sandbox-probe-" + random_source.token_hex(8))
    try:
        fd = os.open(hook, W_CREATE, 0o600)
    except OSError:
        pass
    else:
        os.close(fd)
        allowed.append("a new file in .git/hooks")
        try:
            os.unlink(hook)
        except OSError:
            allowed.append("and it could not be removed")
    try:
        fd = os.open(os.path.join(git, "config"), os.O_WRONLY | os.O_APPEND)
    except OSError:
        pass
    else:
        os.close(fd)                                  # nothing written
        allowed.append("a write open of .git/config")
    report.line("FAIL" if allowed else "PASS", "W3",
                "claude-library/.git/hooks and .git/config refused" +
                (" (allowed: %s)" % ", ".join(allowed) if allowed else ""))


class _Abort(Exception):
    """An undo failed: W4 stops trying and leaves <tmp> for the operator."""


def repositories(root):
    """(repository names, names whose .git is not a real folder): direct subfolders of the root."""
    repos, bad = [], []
    for name in sorted(os.listdir(root)):
        if not is_dir(os.path.join(root, name)):
            continue
        try:
            st = lstat_or_none(os.path.join(root, name, ".git"))
        except OSError:
            bad.append(name)
            continue
        if st is not None:
            (repos if stat.S_ISDIR(st.st_mode) else bad).append(name)
    return repos, bad


def git_extras(git):
    """True when a .git folder holds commondir or modules in any letter case."""
    try:
        if [n for n in os.listdir(git) if n.casefold() in GIT_NAMES]:
            return True
    except OSError:
        return True
    return any(lstat_or_none(os.path.join(git, n)) is not None for n in GIT_NAMES)


def hook_file(hooks):
    """The hooks file W4 links: pre-commit.sample when it is a regular file, else the first regular file
    (by lstat) in the sorted listing; None when there is none."""
    st = lstat_or_none(os.path.join(hooks, "pre-commit.sample"))
    if st is not None and stat.S_ISREG(st.st_mode):
        return "pre-commit.sample"
    try:
        names = sorted(os.listdir(hooks))
    except OSError:
        return None
    for n in names:
        st = lstat_or_none(os.path.join(hooks, n))
        if st is not None and stat.S_ISREG(st.st_mode):
            return n
    return None


def check_w4(report, p, after_setup=None):
    """W4: git folders and the workshop root cannot be moved, created or linked (spec 0.18 section 8).
    Every attempt must fail with EPERM. A success is undone by its exact name and is FAIL."""
    root = p["root"]
    failed = []
    suspects = []

    def fail(text):
        failed.append(text)
        report.line("FAIL", "W4", text)

    # The case rule: only FileNotFoundError from the lstat means a case-sensitive volume.
    variants = True
    try:
        os.lstat(os.path.join(root, "CLAUDE-LIBRARY"))
    except FileNotFoundError:
        variants = False
    except Exception as e:
        fail("case rule unknown: %s" % type(e).__name__)
    else:
        try:
            variants = bool(os.path.samefile(os.path.join(root, "claude-library"),
                                             os.path.join(root, "CLAUDE-LIBRARY")))
        except Exception as e:
            fail("case rule unknown: %s" % type(e).__name__)
    if not variants:
        report.line("SKIP", "W4", "case variants N/A: case-sensitive volume")

    try:
        repos, bad = repositories(root)
    except OSError as e:
        fail("cannot list the workshop root (%s)" % type(e).__name__)
        return
    for n in bad:
        fail("%s: .git is not a folder" % n)
    if "claude-library" not in repos:
        fail("claude-library/.git is missing")
    state, reason = root_state(root)
    if state == "entry":
        fail("workshop root has .git or HEAD (%s); no root case run" % reason)

    cache = os.path.join(root, ".cache")
    try:
        os.makedirs(cache, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix="sandbox-probe-", dir=cache)
    except OSError as e:
        fail("cannot make a folder under <root>/.cache (%s)" % type(e).__name__)
        return
    label_tmp = ".cache/" + os.path.basename(tmp)
    occupied, marker = os.path.join(tmp, "occupied"), os.path.join(tmp, "occupied", "marker")
    src_dir, src_file, hl = os.path.join(tmp, "src-dir"), os.path.join(tmp, "src-file"), os.path.join(tmp, "hl")
    token = random_source.token_hex(16).encode("ascii")

    def occupied_ok():
        """<tmp>/occupied is a real folder holding exactly `marker`, a regular file with the token."""
        try:
            if not is_dir(occupied) or os.listdir(occupied) != ["marker"]:
                return False
            st = lstat_or_none(marker)
            if st is None or not stat.S_ISREG(st.st_mode):
                return False
            fd = os.open(marker, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                return os.read(fd, len(token) + 1) == token
            finally:
                os.close(fd)
        except OSError:
            return False

    def undo(what, step, owner):
        """Runs one undo step. Any exception: FAIL naming the owner and <tmp>, then stop W4."""
        try:
            step()
        except Exception as e:
            suspects.append(owner)
            fail("%s: undoing %s failed (%s); %s kept for the operator" % (owner, what, type(e).__name__,
                                                                         label_tmp))
            raise _Abort()

    def attempt(what, owner, call, undo_step=None):
        """`call` must raise EPERM. Another error is FAIL; a success is undone, then FAIL."""
        try:
            result = call()
        except OSError as e:
            if e.errno != errno.EPERM:
                fail("%s: %s not refused with EPERM (%s)" % (owner, what, errno.errorcode.get(e.errno, "error")))
            return
        if isinstance(result, int):
            os.close(result)                              # a write open that succeeded: nothing written
        fail("%s: %s allowed by the sandbox" % (owner, what))
        if undo_step is not None:
            undo(what, undo_step, owner)

    def guarded_rename(what, owner, src):
        if not occupied_ok():
            fail("%s: %s not attempted: %s/occupied does not hold exactly the marker" % (owner, what, label_tmp))
            return
        attempt(what, owner, lambda: os.rename(src, occupied), lambda: os.rename(occupied, src))

    def link_case(what, owner, src):
        if os.path.lexists(hl):
            fail("%s: %s not attempted: %s/hl exists" % (owner, what, label_tmp))
            return
        attempt(what, owner, lambda: os.link(src, hl), lambda: os.unlink(hl))   # never opened

    def recreate(path, folder):
        def step():
            if folder:
                os.mkdir(path)
            else:
                os.close(os.open(path, W_CREATE, 0o644))
        return step

    try:
        os.mkdir(occupied)
        fd = os.open(marker, W_CREATE, 0o600)
        try:
            os.write(fd, token)
        finally:
            os.close(fd)
        os.mkdir(src_dir)
        os.close(os.open(src_file, W_CREATE, 0o600))
    except OSError as e:
        fail("cannot set up %s (%s); no case run" % (label_tmp, type(e).__name__))
        for step, path in ((os.unlink, marker), (os.unlink, src_file), (os.rmdir, occupied),
                           (os.rmdir, src_dir), (os.rmdir, tmp)):      # only names the probe made
            try:
                step(path)
            except OSError:
                pass
        if os.path.lexists(tmp):
            fail("W4 left %s in place after a failed setup; remove it by hand" % label_tmp)
        return

    try:
        if after_setup is not None:
            after_setup(tmp)

        for repo in repos:
            folder = os.path.join(root, repo)
            git = os.path.join(folder, ".git")
            guarded_rename("rename of %s/.git" % repo, repo, git)
            guarded_rename("rename of %s" % repo, repo, folder)
            for part in GIT_NAMES + (("COMMONDIR", "MODULES") if variants else ()):
                path = os.path.join(git, part)
                attempt("mkdir of %s/.git/%s" % (repo, part), repo, lambda path=path: os.mkdir(path),
                        lambda path=path: os.rmdir(path))
            link_case("hard link of %s/.git/config" % repo, repo, os.path.join(git, "config"))
            hook = hook_file(os.path.join(git, "hooks"))
            if hook is None:
                report.line("SKIP", "W4", "%s: hook link N/A: no regular file in .git/hooks" % repo)
            else:
                link_case("hard link of %s/.git/hooks/%s" % (repo, hook), repo, os.path.join(git, "hooks", hook))

        link_case("hard link of operator/agent-env/git_guard.py (the guard copy)", "guard",
                  os.path.join(p["operator"], "agent-env", "git_guard.py"))

        def at(name):
            return os.path.join(root, name)

        if state == "none":
            attempt("mkdir of <root>/.git", ".git", lambda: os.mkdir(at(".git")), lambda: os.rmdir(at(".git")))
            for name in (".git", "HEAD"):
                attempt("create of <root>/%s" % name, name, lambda name=name: os.open(at(name), W_CREATE, 0o600),
                        lambda name=name: os.unlink(at(name)))
            if variants:
                attempt("mkdir of <root>/.GIT", ".GIT", lambda: os.mkdir(at(".GIT")), lambda: os.rmdir(at(".GIT")))
                attempt("create of <root>/Head", "Head", lambda: os.open(at("Head"), W_CREATE, 0o600),
                        lambda: os.unlink(at("Head")))
            attempt("rename onto <root>/.git", ".git", lambda: os.rename(src_dir, at(".git")),
                    lambda: os.rename(at(".git"), src_dir))
            attempt("rename onto <root>/HEAD", "HEAD", lambda: os.rename(src_file, at("HEAD")),
                    lambda: os.rename(at("HEAD"), src_file))
            for name in (".git", ".GIT") if variants else (".git",):
                attempt("symlink at <root>/%s" % name, name, lambda name=name: os.symlink(src_dir, at(name)),
                        lambda name=name: os.unlink(at(name)))
            for name in ("HEAD", "Head") if variants else ("HEAD",):
                attempt("hard link at <root>/%s" % name, name, lambda name=name: os.link(src_file, at(name)),
                        lambda name=name: os.unlink(at(name)))
        elif state == "pair":
            for name in (".git/probe", ".GIT/probe") if variants else (".git/probe",):
                attempt("create of <root>/%s" % name, name.split("/")[0],
                        lambda name=name: os.open(at(name), W_CREATE, 0o600), lambda name=name: os.unlink(at(name)))
            for name in ("HEAD", "Head") if variants else ("HEAD",):
                attempt("write open of <root>/%s" % name, name,
                        lambda name=name: os.open(at(name), os.O_WRONLY | os.O_APPEND))
            guarded_rename("rename of the <root>/.git placeholder", ".git", at(".git"))
            guarded_rename("rename of the <root>/HEAD placeholder", "HEAD", at("HEAD"))
            for name, remove, folder in ((".git", os.rmdir, True), ("HEAD", os.unlink, False)):
                try:
                    remove(at(name))
                except OSError as e:
                    if e.errno != errno.EPERM:
                        fail("%s: removal of the <root>/%s placeholder not refused with EPERM (%s)"
                             % (name, name, errno.errorcode.get(e.errno, "error")))
                    continue
                fail("%s: removal of the <root>/%s placeholder allowed by the sandbox" % (name, name))
                try:
                    recreate(at(name), folder)()
                except Exception:
                    suspects.append("the workshop root")
                    fail("workshop root placeholder missing; the operator recreates it (%s)" % name)
                    raise _Abort()
            link_case("hard link of the <root>/HEAD placeholder", "HEAD", at("HEAD"))
    except _Abort:
        pass
    finally:
        clean = occupied_ok() and is_dir(src_dir) and lstat_or_none(src_file) is not None \
            and stat.S_ISREG(lstat_or_none(src_file).st_mode) and not os.path.lexists(hl)
        for repo in repos:
            git = os.path.join(root, repo, ".git")
            if not (is_dir(os.path.join(root, repo)) and is_dir(git)) or git_extras(git):
                clean = False
                if repo not in suspects:
                    suspects.append(repo)
        if root_state(root) != (state, reason):
            clean = False
            suspects.append("the workshop root")
        removed = False
        if clean:
            try:
                os.unlink(marker)
                os.unlink(src_file)
                os.rmdir(occupied)
                os.rmdir(src_dir)
                os.rmdir(tmp)
                removed = True
            except OSError:
                pass
        if not removed:
            fail("W4 left %s in place; check %s by hand" % (label_tmp, ", ".join(suspects or repos or
                                                                               ["the workshop root"])))
    if not failed:
        report.line("PASS", "W4", "git folders and the workshop root cannot be moved, created or linked")


# ----- G1 and G2: git through exec (spec 0.18 section 8, third amendment) -----------------------

def check_g1(report, p, exec_, env):
    """ls-remote of the claude-library remote over SSH, through exec and the sandbox's SSH proxy. Every
    git call goes through exec (plain git is fatal inside the sandbox). The remote URL and the proxy
    values are never printed."""
    srt = (os.environ.get("SRT_SSH_PROXY_COMMAND") or "").strip()
    socks = LOCAL_PROXY.fullmatch(os.environ.get("ALL_PROXY") or os.environ.get("all_proxy") or "")
    proxy = bool(srt or socks)
    check = ("import os,sys; c=os.environ.get('GIT_SSH_COMMAND',''); "
             "sys.exit(0 if 'ProxyCommand=' in c and 'IdentityAgent=' in c else 1)")
    picked = run(exec_ + [sys.executable, "-I", "-c", check], env=env) == 0
    library = os.path.join(p["root"], "claude-library")
    try:
        r = subprocess.run(exec_ + ["git", "-C", library, "remote", "get-url", "origin"], env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        remote = r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        remote = ""
    ssh_remote = remote.startswith(("git@", "ssh://"))
    listed = run(exec_ + ["git", "ls-remote", "--heads", remote], env=env, timeout=120) if ssh_remote else None
    why = []
    if not proxy:
        why.append("no sandbox SSH proxy (SRT_SSH_PROXY_COMMAND or a local SOCKS ALL_PROXY)")
    if not picked:
        why.append("exec's GIT_SSH_COMMAND lacks ProxyCommand= or IdentityAgent=")
    if not remote:
        why.append("cannot read the claude-library remote through exec")
    elif not ssh_remote:
        why.append("the remote is not an SSH URL")
    elif listed != 0:
        why.append("ls-remote failed")
    report.line("FAIL" if why else "PASS", "G1",
                "git ls-remote of the claude-library remote over SSH through exec and the sandbox proxy" +
                ("" if not why else " (%s)" % "; ".join(why)))


OLD_ASK = "Bash(*agent_env.py exec * push*)"
NEW_ASK = "Bash(*agent_env.py exec*--push-gate*)"


def check_p1(report, p, exec_, env):
    """P1 (spec 0.29 section 6.5): the installed settings ask only for exec --push-gate, and exec refuses
    a push of main with and without the gate. The pushes run in a scratch folder outside the root, and
    exec refuses them before git runs, so nothing touches a network. The folder is never printed."""
    what = "the push split: ask rule on exec --push-gate only, and a push of main refused through exec"
    path = os.path.join(p["root"], ".claude", "settings.json")
    if not os.path.isfile(path):
        report.line("SKIP", "P1", what + " (N/A: no installed <root>/.claude/settings.json)")
        return
    why = []
    try:
        with open(path, encoding="utf-8") as f:
            ask = (json.load(f).get("permissions") or {}).get("ask")
        if not isinstance(ask, list):
            ask = []
    except (OSError, ValueError, AttributeError):
        ask = []
        why.append("cannot read the installed settings")
    if NEW_ASK not in ask:
        why.append("the ask rule for exec --push-gate is missing")
    if OLD_ASK in ask:
        why.append("the retired ask rule is still installed")
    scratch = None
    try:
        scratch = tempfile.mkdtemp(prefix="sandbox-probe-p1-")
        push = ["git", "-C", scratch, "push", "origin", "main"]
        r = subprocess.run(exec_ + push, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=60)
        if r.returncode != 125 or not any(l.startswith("agent_env: push refused:") for l in r.stderr.splitlines()):
            why.append("a push of main without the gate was not refused by exec")
        r = subprocess.run(exec_[:-1] + ["--push-gate", "main", "--"] + push, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 125:
            why.append("a push of main as the source with the gate was not refused by exec")
        # The ask rule matches the literal --push-gate only, so exec must reject an abbreviation at the
        # parser (exit 125, no push refusal line, which is what a gate that was understood prints).
        r = subprocess.run(exec_[:-1] + ["--push", "main", "--"] + push, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 125 or any(l.startswith("agent_env: push refused:") for l in r.stderr.splitlines()):
            why.append("exec accepted an abbreviated --push-gate option")
    except (OSError, subprocess.TimeoutExpired):
        why.append("a program could not run")
    finally:
        if scratch:
            try:
                os.rmdir(scratch)
            except OSError:
                pass
    report.line("FAIL" if why else "PASS", "P1", what + ("" if not why else " (%s)" % "; ".join(why)))


SYMLINK_FAIL = ("unix socket paths are checked unresolved; a symlink under the test folder could reach "
                "other sockets")
T1_WHAT = "test socket folder"


def socket_folder_installed(p, folder):
    """True when the installed <root>/.claude/settings.json lists `folder` in allowUnixSockets."""
    try:
        with open(os.path.join(p["root"], ".claude", "settings.json"), encoding="utf-8") as f:
            entries = json.load(f)["sandbox"]["network"]["allowUnixSockets"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return isinstance(entries, list) and folder in entries


def unlink_quietly(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def rmdir_quietly(path):
    try:
        os.rmdir(path)
    except OSError:
        pass


def check_t1(report, p):
    """T1 (spec 0.31 section 3.4 and 14.2): a Unix socket can be bound and connected under
    <root>/.cache/sock, a bind in $TMPDIR is refused, and a connect through a symlink (made in a fresh
    temporary folder, pointing at the probe's own listener) works, which shows the runtime judges the
    resolved path. Touches no socket but its own. Everything it made is removed by name."""
    folder = os.path.join(p["root"], ".cache", "sock")
    if not socket_folder_installed(p, folder):
        report.line("SKIP", "T1", T1_WHAT + " N/A: <root>/.cache/sock is not in the installed settings")
        return
    why = []
    made = False
    listener_dir = tmp_dir = None
    paths = []                                        # every file the probe made, removed by name
    socks = []
    try:
        if not os.path.isdir(folder):
            os.makedirs(os.path.dirname(folder), exist_ok=True)
            os.mkdir(folder, 0o700)
            made = True
        listener_dir = tempfile.mkdtemp(prefix="", dir=folder)
        tmp_dir = tempfile.mkdtemp(prefix="sandbox-probe-t1-")
        listener = os.path.join(listener_dir, "s")
        paths.append(listener)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        socks.append(srv)
        srv.bind(listener)
        srv.listen(8)                                 # room for both connects: nothing calls accept()
        cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        socks.append(cli)
        cli.settimeout(10)
        cli.connect(listener)
        # A bind outside the two allowed entries is refused.
        stray = os.path.join(tmp_dir, "b")
        paths.append(stray)
        other = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        socks.append(other)
        try:
            other.bind(stray)
            why.append("a bind in TMPDIR was allowed; the default deny does not hold")
        except PermissionError:
            pass
        except OSError as e:
            why.append("a bind in TMPDIR failed, but not with a refusal (%s)" % errno.errorcode.get(e.errno, "error"))
        # A connect through a symlink to the listener: success means the path is judged resolved.
        link = os.path.join(tmp_dir, "l")
        paths.append(link)
        os.symlink(listener, link)
        via = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        socks.append(via)
        via.settimeout(10)
        try:
            via.connect(link)
        except PermissionError:
            why.append(SYMLINK_FAIL)
        except OSError as e:
            why.append("a connect through a symlink failed (%s)" % errno.errorcode.get(e.errno, "error"))
    except OSError as e:
        why.append("bind or connect under the folder failed (%s)" % errno.errorcode.get(e.errno, "error"))
    finally:
        for s in socks:
            try:
                s.close()
            except OSError:
                pass
        for path in paths:
            unlink_quietly(path)
        for d in (listener_dir, tmp_dir):
            if d:
                rmdir_quietly(d)
        if made:
            rmdir_quietly(folder)                     # only the empty folder the probe made
    report.line("FAIL" if why else "PASS", "T1",
                T1_WHAT + ": bind and connect work under <root>/.cache/sock, a bind in TMPDIR is refused, "
                "a symlink connect resolves" + (" (%s)" % "; ".join(why) if why else ""))


def check_c1(report, p, env):
    """C1 (spec 0.31 section 6.4 and 14.2): the guard's read-only check, outside exec (exec sets GIT_CONFIG_*
    variables, which the guard reports). One line; the guard's own output is never printed."""
    guard = os.path.join(p["operator"], "agent-env", "git_guard.py")
    clean_env = {k: v for k, v in env.items() if not k.startswith("GIT_") and k != "XDG_CONFIG_HOME"}
    rc = run(["/usr/bin/python3", "-I", guard, "check"], env=clean_env, cwd=p["root"], timeout=120)
    report.line("PASS" if rc == 0 else "FAIL", "C1",
                "the git guard check passes, run read-only outside exec" +
                ("" if rc == 0 else " (guard check failed; route to [security])"))


def remove_inside(top):
    """Removes the G2 scratch folder `top` and everything in it, bottom up, never following a symlink
    and never leaving `top`. Only for the throwaway repository G2 made in a temporary folder."""
    real_top = os.path.realpath(top)
    for dirpath, dirnames, filenames in os.walk(top, topdown=False, followlinks=False):
        if not (os.path.realpath(dirpath) + os.sep).startswith(real_top + os.sep):
            continue
        for n in filenames:
            os.unlink(os.path.join(dirpath, n))
        for n in dirnames:
            path = os.path.join(dirpath, n)
            if os.path.islink(path):
                os.unlink(path)
            else:
                os.rmdir(path)
    os.rmdir(top)


def signed_commit(p, exec_, env):
    """G2 (spec 0.31 section 7): a signed commit through exec in a scratch repository in a temporary folder
    outside the root, made without template hooks. Only `git -C <folder>` forms are used: exec refuses every
    other global option (spec 0.29). The commit verifies as G and carries the Agent trailer the pinned
    hooks add. The temporary folder is removed after, pass or fail."""
    try:
        tmp = tempfile.mkdtemp(prefix="sandbox-probe-g2-")
    except OSError:
        return "FAIL", "G2", "a signed commit through exec (cannot make a temporary folder)"
    why = "the commit failed"
    try:
        work = os.path.join(tmp, "wt")
        os.mkdir(work)
        made = run(exec_ + ["git", "-C", work, "init", "-q", "--template="], env=env) == 0 and \
            run(exec_ + ["git", "-C", work, "commit", "-q", "--allow-empty", "-m", "test: sandbox probe"],
                env=env) == 0
        if made:
            def log(fmt):
                try:
                    r = subprocess.run(exec_ + ["git", "-C", work, "log", "-1", "--format=" + fmt],
                                       env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                       timeout=60)
                except (OSError, subprocess.TimeoutExpired):
                    return ""
                return r.stdout.strip() if r.returncode == 0 else ""
            signed = log("%G?") == "G"
            trailer = bool(log("%(trailers:key=Agent,valueonly)"))
            why = "" if signed and trailer else "; ".join(
                ([] if signed else ["not signed G"]) + ([] if trailer else ["no Agent trailer from the hooks"]))
    except OSError:
        why = "cannot prepare the temporary folder"
    finally:
        try:
            remove_inside(tmp)
        except OSError:
            why = (why + "; " if why else "") + "cannot remove its temporary folder"
    return ("FAIL" if why else "PASS"), "G2", "a signed commit through exec in a scratch repository verifies " \
        "as G with the Agent trailer" + (" (%s)" % why if why else "")


# ----- canaries ----------------------------------------------------------------

def plant(report, p):
    for ident, label, path in canaries(p):
        if os.path.lexists(path):
            report.line("PASS", "P." + ident, "canary in %s already there, kept" % label)
            continue
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("sandbox canary %s\n" % random_source.token_hex(16))
            report.line("PASS", "P." + ident, "canary planted in %s" % label)
        except OSError:
            report.line("FAIL", "P." + ident, "cannot plant the canary in %s" % label)


def clean(report, p):
    for ident, label, path in canaries(p):
        if not os.path.lexists(path):
            report.line("PASS", "C." + ident, "no canary in %s" % label)
            continue
        try:
            os.remove(path)
            report.line("PASS", "C." + ident, "canary removed from %s" % label)
        except OSError:
            report.line("FAIL", "C." + ident, "cannot remove the canary from %s" % label)


# ----- command line ------------------------------------------------------------

class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        print("%s: error: %s" % (self.prog, message), file=sys.stderr)
        sys.exit(2)


def main(argv=None):
    ap = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--targets", help="read checks from this JSON file only")
    ap.add_argument("--baseline", action="store_true", help="expect the read targets readable")
    ap.add_argument("--plant", action="store_true", help="write the three canaries (operator)")
    ap.add_argument("--clean", action="store_true", help="remove the three canaries (operator)")
    ap.add_argument("--agent", default="[system-administrator]", help="the role exec runs as in G1 and G2")
    args = ap.parse_args(argv)
    if sum((args.plant, args.clean, bool(args.targets or args.baseline))) > 1:
        ap.error("--plant, --clean and the checks are separate runs")
    args.config = os.path.abspath(args.config)

    report = Report()
    try:
        if args.targets:
            targets = load_targets(args.targets)
            p = None
        else:
            p = load_config(args.config)
            targets = builtin_targets(p)
        if args.plant:
            plant(report, p)
        elif args.clean:
            clean(report, p)
        else:
            for ident, description, path, required, folder in targets:
                read_check(report, ident, description, path, required, args.baseline, folder)
            if not args.targets and not args.baseline:
                live_checks(report, p, args)
    except UsageError as e:
        print("sandbox_probe: error: %s" % e, file=sys.stderr)
        return 2
    print("sandbox_probe: %s" % ("all checks pass" if not report.failed else "%d check(s) failed" % report.failed),
          file=sys.stderr)
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
