#!/usr/bin/env python3
"""The operator's git guard (card 0.18, specs/0.18-agent-sandbox.md section 5.4.1 part 2).

Inside the sandbox an agent can rename a .git folder, plant a gitfile, a .git/commondir or a
.git/modules, or make the workshop root look like a repository, so that a git command the operator
runs later, outside the sandbox, uses configuration or hooks an agent wrote. This guard checks for
that before the operator runs git. It never runs git or any other program, and reads no file content
except to hash it.

    python3 -I <root>/operator/agent-env/git_guard.py check [<repo folder name>...]
    python3 -I <root>/operator/agent-env/git_guard.py record [<repo folder name>...]

Always run the copy that `agent_env.py init` puts in <paths.operator>/agent-env (no agent can write
it), with -I and from a shell whose PATH holds no workshop folder (or an absolute interpreter path).
The copy finds the workshop root from its own location: <its folder>/../starlight.config.json.

A repository is a direct subfolder of the root whose .git is a real folder (not a symlink or a file).

record writes <paths.operator>/agent-env/git-guard.json (mode 0600): per repository, the SHA-256 of
.git/config and the sorted list of entries under .git/hooks (path, type, mode, SHA-256 or link text).
Named repositories replace only their own entries. It refuses (exit 2, nothing written) when the root
holds a .git or HEAD entry (any letter case, any type) other than the empty placeholder pair (an empty
.git folder and an empty HEAD file, both present), when a subfolder's .git is not a real folder, or
when a .git holds commondir or modules (any letter case).

check (run before every Claude Code session start or restart in the workshop, and before any git
command outside the sandbox) exits 0 when the root holds no such entry and every repository (the named
ones, or every recorded and found one) still matches the record; 1 with one line per failing part,
never file contents; 2 when the record or a config is missing or invalid, or a repository is not in
the record. A failed check means: stop, do not start the session or run git there, route to [security].

Standard library only. Python 3.9 or newer.
"""
import hashlib
import json
import os
import stat
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.dirname(HERE), "starlight.config.json")
RECORD = os.path.join(HERE, "git-guard.json")
ROOT_NAMES = (".git", "head")             # compared after str.casefold()
GIT_NAMES = ("commondir", "modules")      # compared after str.casefold()
ROOT_LABEL = "workshop root"


class Refused(Exception):
    """Exit 2: the record, the config or a repository cannot be used."""


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def lstat_or_none(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def root_entry(root):
    """None when <root> holds no .git or HEAD entry, or exactly the empty placeholder pair (spec 0.18
    5.4.1 part 1, the root entry test); otherwise a short reason naming the entry, never a path. An entry
    is found by lstat of <root>/.git and <root>/HEAD (any type) or by a name in the root's listing equal
    to .git or head after casefold, so the result does not depend on the volume's case rule."""
    try:
        names = os.listdir(root)
        found = {n: lstat_or_none(os.path.join(root, n)) for n in (".git", "HEAD")}
    except OSError as e:
        return "cannot check the root (%s)" % type(e).__name__
    hits = sorted(n for n in names if n.casefold() in ROOT_NAMES)
    present = [n for n, st in found.items() if st is not None]
    if not hits and not present:
        return None
    git, head = found[".git"], found["HEAD"]
    if hits == [".git", "HEAD"] and git is not None and head is not None and stat.S_ISDIR(git.st_mode) \
            and stat.S_ISREG(head.st_mode) and head.st_size == 0:
        try:
            if os.listdir(os.path.join(root, ".git")) == []:
                return None
        except OSError:
            pass
    return "%s exists" % " and ".join(sorted(set(hits) | set(present)))


def repositories(root):
    """(repository names, names whose .git exists but is not a real folder), each sorted."""
    repos, bad = [], []
    try:
        names = sorted(os.listdir(root))
    except OSError as e:
        raise Refused("%s: cannot list the root (%s)" % (ROOT_LABEL, type(e).__name__))
    for name in names:
        st = lstat_or_none(os.path.join(root, name))
        if st is None or not stat.S_ISDIR(st.st_mode):
            continue
        try:
            git = lstat_or_none(os.path.join(root, name, ".git"))
        except OSError:
            bad.append(name)
            continue
        if git is None:
            continue
        (repos if stat.S_ISDIR(git.st_mode) else bad).append(name)
    return repos, bad


def hooks_list(hooks):
    """Sorted [path, type, mode, SHA-256 or link text or None] for .git/hooks and everything under it.
    Symlinks are recorded by their text and never followed."""
    out = []

    def walk(path, rel):
        st = lstat_or_none(path)
        if st is None:
            return
        mode = "%04o" % stat.S_IMODE(st.st_mode)
        if stat.S_ISLNK(st.st_mode):
            out.append([rel, "link", mode, os.readlink(path)])
        elif stat.S_ISDIR(st.st_mode):
            out.append([rel, "dir", mode, None])
            for n in sorted(os.listdir(path)):
                walk(os.path.join(path, n), n if rel == "." else rel + "/" + n)
        elif stat.S_ISREG(st.st_mode):
            out.append([rel, "file", mode, sha256_file(path)])
        else:
            out.append([rel, "other", mode, None])
    walk(hooks, ".")
    return sorted(out, key=lambda e: e[0])


def inspect(root, name):
    """(entry, problems) for one repository. entry is None when .git is not a real folder. An OSError
    while listing or hashing inside .git is a refusal naming the repository."""
    repo = os.path.join(root, name)
    st = lstat_or_none(repo)
    if st is None:
        return None, ["%s: the repository folder is missing" % name]
    if not stat.S_ISDIR(st.st_mode):
        return None, ["%s: the repository folder is not a real folder" % name]
    git = os.path.join(repo, ".git")
    st = lstat_or_none(git)
    if st is None:
        return None, ["%s: .git is missing" % name]
    if not stat.S_ISDIR(st.st_mode):
        return None, ["%s: .git is not a folder" % name]
    problems = []
    try:
        listed = sorted(n for n in os.listdir(git) if n.casefold() in GIT_NAMES)
        for n in GIT_NAMES:
            if lstat_or_none(os.path.join(git, n)) is not None and not [x for x in listed if x.casefold() == n]:
                listed.append(n)
        for n in sorted(listed):
            problems.append("%s: .git/%s exists" % (name, n))
        config = os.path.join(git, "config")
        st = lstat_or_none(config)
        if st is None or not stat.S_ISREG(st.st_mode):
            raise Refused("%s: .git/config is missing or not a regular file" % name)
        entry = {"config": sha256_file(config), "hooks": hooks_list(os.path.join(git, "hooks"))}
    except OSError as e:
        raise Refused("%s: cannot read .git (%s)" % (name, type(e).__name__))
    return entry, problems


def load_root():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        root = cfg["paths"]["root"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("cannot read paths.root from the starlight.config.json next to the guard's folder")
    if not isinstance(root, str) or not os.path.isabs(root):
        raise Refused("paths.root in starlight.config.json is not an absolute path")
    return os.path.abspath(root)


def load_record():
    try:
        with open(RECORD, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise Refused("no record; run git_guard.py record")
    except (OSError, ValueError):
        raise Refused("the record git-guard.json cannot be read or is not JSON")
    repos = data.get("repositories") if isinstance(data, dict) and data.get("schema") == 1 else None
    if not isinstance(repos, dict) or not all(isinstance(v, dict) for v in repos.values()):
        raise Refused("the record git-guard.json has an unknown shape")
    return repos


def write_record(repos):
    data = json.dumps({"schema": 1, "repositories": repos}, indent=2, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".git-guard.", dir=HERE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, RECORD)
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


def cmd_record(names):
    root = load_root()
    reason = root_entry(root)
    if reason:
        raise Refused("%s: %s; nothing recorded" % (ROOT_LABEL, reason))
    repos, bad = repositories(root)
    if bad:
        raise Refused("; ".join("%s: .git is not a folder" % n for n in bad) + "; nothing recorded")
    for n in names:
        if n not in repos:
            raise Refused("%s: not a repository in the workshop root; nothing recorded" % n)
    entries, problems = {}, []
    for n in repos:
        entry, found = inspect(root, n)
        problems += found
        entries[n] = entry
    if problems:
        raise Refused("; ".join(problems) + "; nothing recorded")
    if names:
        try:
            record = load_record()
        except Refused:
            if os.path.lexists(RECORD):
                raise
            record = {}
        for n in names:
            record[n] = entries[n]
    else:
        record = entries
    write_record(record)
    print("git_guard: recorded %s" % (", ".join(sorted(names or entries)) or "no repository"))
    return 0


def cmd_check(names):
    root = load_root()
    lines, refused = [], []
    reason = root_entry(root)
    if reason:
        lines.append("%s: %s" % (ROOT_LABEL, reason))
    try:
        record = load_record()
        repos, bad = repositories(root)
    except Refused:
        for l in lines:
            print(l)
        raise
    targets = list(names) if names else sorted(set(record) | set(repos) | set(bad))
    for n in targets:
        if n not in record and not names and n in bad:
            lines.append("%s: .git is not a folder" % n)
            continue
        if n not in record:
            refused.append("%s: not in the record; run git_guard.py record %s if it is yours" % (n, n))
            continue
        try:
            entry, problems = inspect(root, n)
        except Refused as e:
            refused.append(str(e))
            continue
        lines += problems
        if entry is None:
            continue
        if entry["config"] != record[n].get("config"):
            lines.append("%s: .git/config changed" % n)
        if entry["hooks"] != record[n].get("hooks"):
            lines.append("%s: .git/hooks changed" % n)
    for l in lines + refused:
        print(l)
    if refused:
        return 2
    if lines:
        print("git_guard: check failed; do not start the session or run git here; route to [security]")
        return 1
    print("git_guard: check passed")
    return 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if args else 2
    command, names = args[0], args[1:]
    if command not in ("record", "check") or any(n.startswith("-") or "/" in n or n in (".", "..")
                                                  for n in names):
        print("usage: git_guard.py record|check [<repo folder name>...]", file=sys.stderr)
        return 2
    try:
        return cmd_record(names) if command == "record" else cmd_check(names)
    except Refused as e:
        print("git_guard: %s" % e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
