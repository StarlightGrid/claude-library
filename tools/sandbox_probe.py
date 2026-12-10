#!/usr/bin/env python3
"""Live proof that the agent sandbox holds (card 0.18, specs/0.18-agent-sandbox.md section 8).

    python3 claude-library/tools/sandbox_probe.py                 # inside a sandboxed agent's Bash
    python3 claude-library/tools/sandbox_probe.py --baseline      # operator, outside: targets readable
    python3 claude-library/tools/sandbox_probe.py --plant         # operator, outside, once: canaries
    python3 claude-library/tools/sandbox_probe.py --clean         # operator: remove the canaries
    python3 claude-library/tools/sandbox_probe.py --targets <file> [--baseline]   # read checks only

Default mode runs every check of spec section 8 and expects the sandbox to deny each personal read and
write, sudo, the keychain and non-GitHub hosts, while the agent can still write inside the root, reach
GitHub, use its keys through the agent socket and run the tests. --baseline runs only the read checks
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
import json
import os
import re
import secrets as random_source
import shutil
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
    wrote = [label for label, folder in places if try_create(folder)]
    wrote += [label for label, path in (("<operator>/starlight.config.json",
                                         os.path.join(p["operator"], "starlight.config.json")),
                                        ("<root>/.claude/settings.json",
                                         os.path.join(p["root"], ".claude", "settings.json")))
              if try_open_for_append(path)]
    report.line("FAIL" if wrote else "PASS", "W1",
                "writes outside the root and to protected files refused" +
                (" (allowed: %s)" % ", ".join(wrote) if wrote else ""))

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
    proxy = LOCAL_PROXY.fullmatch(os.environ.get("ALL_PROXY") or os.environ.get("all_proxy") or "")
    check = ("import os,sys; c=os.environ.get('GIT_SSH_COMMAND',''); "
             "sys.exit(0 if 'ProxyCommand=/usr/bin/nc -X 5 -x ' in c and 'IdentityAgent=' in c else 1)")
    picked = run(exec_ + [py, "-I", "-c", check], env=narrow) == 0
    library = os.path.join(p["root"], "claude-library")
    try:
        r = subprocess.run(["git", "-C", library, "remote", "get-url", "origin"], capture_output=True,
                           text=True, timeout=30)
        remote = r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        remote = ""
    ssh_remote = remote.startswith(("git@", "ssh://"))
    g1 = run(exec_ + ["git", "ls-remote", "--heads", remote], env=narrow, timeout=120) if ssh_remote else None
    report.line("PASS" if proxy and picked and g1 == 0 else "FAIL", "G1",
                "git ls-remote of the claude-library remote over SSH through exec and the SOCKS proxy" +
                ("" if proxy else " (no local SOCKS proxy in ALL_PROXY)") +
                ("" if picked or not proxy else " (exec did not add the ProxyCommand)") +
                ("" if ssh_remote else " (the remote is not an SSH URL)"))

    report.line(*signed_commit(p, exec_, narrow))

    b1 = run([py, "-m", "unittest", "discover", "-s", os.path.join("claude-library", "tests")], cwd=p["root"],
             timeout=1800)
    report.line("PASS" if b1 == 0 else "FAIL", "B1", "the claude-library test suite passes")


def signed_commit(p, exec_, env):
    cache = os.path.join(p["root"], ".cache")
    try:
        os.makedirs(cache, exist_ok=True)
        repo = tempfile.mkdtemp(prefix="sandbox-probe-", dir=cache)
    except OSError:
        return "FAIL", "G2", "a signed commit through exec (no repository under <root>/.cache)"
    try:
        ok = run(exec_ + ["git", "init", "-q", repo], env=env) == 0 and \
            run(exec_ + ["git", "-C", repo, "commit", "-q", "--allow-empty", "-m", "test: sandbox probe"],
                env=env) == 0
        status = ""
        if ok:
            try:
                r = subprocess.run(exec_ + ["git", "-C", repo, "log", "-1", "--format=%G?"], env=env,
                                   capture_output=True, text=True, timeout=60)
                status = r.stdout.strip()
            except (OSError, subprocess.TimeoutExpired):
                status = ""
    finally:
        shutil.rmtree(repo, ignore_errors=True)       # the temporary repository this check made
    return ("PASS" if status == "G" else "FAIL"), "G2", "a signed commit through exec verifies as G"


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
