#!/usr/bin/env python3
"""Privacy scan: run before every commit, in every repository (Charter 2.11.3, 2.13.9).

    python3 claude-library/tools/privacy_scan.py <repo-folder>            # scan what would be committed
    python3 claude-library/tools/privacy_scan.py <repo-folder> --history  # also scan every commit already made
    python3 claude-library/tools/privacy_scan.py --message <file>         # check a commit message

It scans every file git would commit (tracked and untracked, minus anything ignored) for email addresses,
personal paths, private IPs, token and private-key patterns, and your private values:
the scan denylist in the secrets file, your global git name and email, your macOS username and home folder,
and this Mac's name. Commit messages are checked separately for format and AI attribution lines. Private values are read at run time and are never printed or stored. gitleaks runs too,
when it is installed. Exit code 0 means clean; anything else means do not commit.

This is the stopgap until the full scan (roadmap 0.20) exists. Standard library only, Python 3.9 or newer.
"""
import getpass
import os
import pathlib
import re
import socket
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(os.path.dirname(HERE))
ALLOWED_EMAIL = re.compile(r"(@users\.noreply\.github\.com|\.example|\.invalid|^git@github\.com$|@example\.(com|org)$|%s)")
PATTERNS = {
    "email address": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.%-]+\.[A-Za-z]{2,}",
    "personal path": r"/Users/[A-Za-z0-9._-]+|/home/[A-Za-z0-9._-]+",
    "private IP": r"\b(10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+)\b",
    "token": r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|npm_[A-Za-z0-9]{30,}|sk-ant-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}",
    "private key": r"BEGIN [A-Z ]*PRIVATE KEY-----\s*[\r\n]+[A-Za-z0-9+/=]{20,}",
}
ATTRIBUTION = r"Co-Authored-By:\s*Claude|Claude-Session|Generated with \[?Claude"   # checked in commit messages only
TYPES = ("feat", "fix", "docs", "test", "refactor", "perf", "build", "ci", "chore", "revert")


def run(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def secret(key):
    cfg = os.path.join(WORKSPACE, "operator", "starlight.config.json")
    try:
        import json
        base = json.load(open(cfg, encoding="utf-8"))["paths"]["secretsFile"]
        for line in open(base, encoding="utf-8"):
            if line.startswith(key + "="):
                return line.split("=", 1)[1].split("#")[0].strip()
    except (OSError, ValueError, KeyError):
        pass
    return ""


def private_values():
    g = lambda k: run(["git", "config", "--global", k]).stdout.strip()
    return {
        "a value from your private scan denylist": [x for x in secret("SCAN_DENYLIST").split(",") if x],
        "your global git name or email": [x for x in (g("user.name"), g("user.email")) if x],
        "your macOS username or home folder": [getpass.getuser(), str(pathlib.Path.home())],
        "this Mac's name": [socket.gethostname().split(".")[0]],
    }


def check_message(path):
    text = open(path, encoding="utf-8").read()
    lines = [l for l in text.splitlines() if not l.startswith("#")]
    bad = []
    if not lines or not re.match(r"^(%s)(\([a-z0-9._-]+\))?!?: [^A-Z\s](.*[^.])?$" % "|".join(TYPES), lines[0]):
        bad.append("header must be `<type>(<scope>): <lowercase summary>` with no full stop (types: %s)" % ", ".join(TYPES))
    elif len(lines[0]) > 72:
        bad.append("header is %d characters; the limit is 72" % len(lines[0]))
    if len(lines) > 1 and lines[1].strip():
        bad.append("leave a blank line after the header")
    for n, l in enumerate(lines[2:], 3):
        if len(l) > 72 and not l.startswith(("Card:", "Agent:", "BREAKING CHANGE:")):
            bad.append("line %d is longer than 72 characters" % n)
    if re.search(ATTRIBUTION, text):
        bad.append("contains an AI attribution line")
    if re.search(r"[\U0001F300-\U0001FAFF☀-➿]", text):
        bad.append("contains an emoji")
    return bad


def main():
    args = sys.argv[1:]
    if args[:1] == ["--message"]:
        bad = check_message(args[1])
        for b in bad:
            print("FAIL  " + b)
        print("commit message is clean" if not bad else "")
        return 1 if bad else 0
    if not args:
        print(__doc__)
        return 2
    repo = os.path.abspath(args[0])
    files = [f for f in run(["git", "ls-files", "-c", "-o", "--exclude-standard"], repo).stdout.split("\n") if f]
    text = {}
    for f in files:
        p = os.path.join(repo, f)
        if os.path.isfile(p) and os.path.getsize(p) < 5_000_000:
            try:
                text[f] = open(p, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                pass
    failed = 0
    print("Scanning %d files in %s" % (len(text), os.path.basename(repo)))
    for name, rx in PATTERNS.items():
        hits = sorted({(f, m.group(0)) for f, t in text.items() for m in re.finditer(rx, t)})
        if name == "email address":
            hits = [h for h in hits if not ALLOWED_EMAIL.search(h[1])]
        print(("PASS  " if not hits else "FAIL  ") + name + ("" if not hits else ": " + "; ".join("%s (%s)" % h for h in hits[:8])))
        failed += bool(hits)
    for name, vals in private_values().items():
        hits = sorted({f for f, t in text.items() for v in vals if v and v.lower() in t.lower()})
        print(("PASS  " if not hits else "FAIL  ") + name + ("" if not hits else " found in: " + ", ".join(hits)))
        failed += bool(hits)
    gl = run(["gitleaks", "dir", repo, "--no-banner", "--redact"])
    if gl.returncode == 127 or "not found" in gl.stderr:
        print("SKIP  gitleaks is not installed")
    else:
        print(("PASS  " if gl.returncode == 0 else "FAIL  ") + "gitleaks (files)")
        failed += gl.returncode != 0
        if "--history" in args and os.path.isdir(os.path.join(repo, ".git")):
            gh = run(["gitleaks", "git", repo, "--no-banner", "--redact"])
            print(("PASS  " if gh.returncode == 0 else "FAIL  ") + "gitleaks (history)")
            failed += gh.returncode != 0
    print("\nCLEAN: safe to commit." if not failed else "\n%d check(s) failed: do not commit." % failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
