#!/usr/bin/env python3
"""Privacy scan: run before every commit, in every repository (Charter 2.11.3, 2.13.9).

    python3 claude-library/tools/privacy_scan.py <repo-folder>            # scan what would be committed
    python3 claude-library/tools/privacy_scan.py <repo-folder> --history  # also scan every commit already made
    python3 claude-library/tools/privacy_scan.py --message <file>         # check a commit message
    python3 claude-library/tools/privacy_scan.py --write-digest           # operator, outside the sandbox
    (each form but --message also takes --config <file>; default operator/starlight.config.json)

It scans every file git would commit (tracked and untracked, minus anything ignored) for email addresses,
personal paths, private IPs, token and private-key patterns, and your private values:
the scan denylist in the secrets file, your global git name and email, your macOS username and home folder,
and this Mac's name. Commit messages are checked separately for format and AI attribution lines. Private values are read at run time and are never printed or stored. gitleaks runs too,
when it is installed. Exit code 0 means clean; anything else means do not commit: 1 a finding; 2 a usage
error, or the file list or a listed file cannot be read (never a silent CLEAN), or the --history pass did
not run or did not scan every commit (gitleaks missing, .git not a folder, a shallow repository, a commit
count different from git rev-list --all --count, an error line, an attributes file in .git/info, the work
tree, the index or any commit, a history that cannot be listed, unreadable gitleaks output, a ref that
does not point to a commit); 3 a private source is unreadable and there is no digest. Without --history
a missing gitleaks is a SKIP. With --history the scan's own patterns also run over every line ever added
in a commit. No matched value is ever printed, only file names (and short commit hashes), and every
printed name has its control characters escaped as \\xNN. --help prints this text.

Inside the agent sandbox the secrets file and the global git configuration cannot be read. For each
private source it cannot read, the scan uses <paths.operator>/privacy-digest.json instead: salted
SHA-256 hashes of the normalised private values, written by --write-digest (mode 0600). A digest match
is reported by file and line, never the value. With a source unreadable and no digest, it exits 3:
"run privacy_scan.py --write-digest outside the sandbox". Rerun --write-digest after changing the
denylist or the git identity. The digest hides values from casual reading only; short values can be
guessed by brute force.

This is the stopgap until the full scan (roadmap 0.20) exists. Standard library only, Python 3.9 or newer.
"""
import getpass
import hashlib
import json
import os
import pathlib
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile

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


def run(cmd, cwd=None, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)


def shown(text):
    """The printed form of a path, ref name or folder name (spec 0.18 section 7, tenth amendment): every
    C0 control, DEL and C1 control becomes \\x and two lowercase hex digits, so a name cannot draw a forged
    line. Matching always uses the real name."""
    return "".join("\\x%02x" % ord(c) if ord(c) < 0x20 or 0x7f <= ord(c) <= 0x9f else c for c in text)


def found_in(items, limit=8):
    """`<item>, <item>, ...`: at most `limit`, then ` (and <n> more)`."""
    items = list(items)
    more = " (and %d more)" % (len(items) - limit) if len(items) > limit else ""
    return ", ".join(items[:limit]) + more


# Spec 0.18 section 7 (eighth amendment): the caller's environment never redirects git to another
# repository or object store, and no git call the scan starts sees replacement objects.
GIT_REDIRECTS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_REPLACE_REF_BASE",
                 "GIT_GRAFT_FILE", "GIT_NO_REPLACE_OBJECTS")


def git_env(**extra):
    """A copy of os.environ for one git (or gitleaks) call: GIT_REDIRECTS removed, then
    GIT_NO_REPLACE_OBJECTS=1 and `extra` set. os.environ itself is never changed."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_REDIRECTS}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env.update(extra)
    return env


DEFAULT_CONFIG = os.path.join(WORKSPACE, "operator", "starlight.config.json")
DIGEST_HINT = "run privacy_scan.py --write-digest outside the sandbox"


class Unreadable(Exception):
    """A private source exists but cannot be read (for example inside the sandbox)."""


def load_config(path):
    """The config as a dict; {} when it does not exist. Unreadable or invalid: Unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise Unreadable("the config")
    return cfg if isinstance(cfg, dict) else {}


def config_path(cfg, key):
    paths = cfg.get("paths")
    v = paths.get(key) if isinstance(paths, dict) else None
    return os.path.abspath(v) if isinstance(v, str) and v.strip() else ""


def secret(cfg, key):
    """A value from the secrets file. No file: "". A file that cannot be read: Unreadable."""
    path = config_path(cfg, "secretsFile")
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].split("#")[0].strip()
    except FileNotFoundError:
        return ""
    except (OSError, ValueError):
        raise Unreadable("the secrets file")
    return ""


def global_git_files():
    if os.environ.get("GIT_CONFIG_GLOBAL"):
        return [os.environ["GIT_CONFIG_GLOBAL"]]
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return [os.path.expanduser("~/.gitconfig"), os.path.join(xdg, "git", "config")]


def git_identity():
    """The global git name and email. git config exits 1 both for "not set" and for "cannot read", so
    each global file is opened first: one that exists but cannot be read is Unreadable. So is a global
    configuration that is neutralised (GIT_CONFIG_GLOBAL=/dev/null or a missing file, or no global file
    at all), git that cannot start, and any git exit other than 0 or 1: the identity would read as empty
    and the scan would check nothing, so the digest is used instead (spec 0.18 section 7)."""
    found = False
    for path in global_git_files():
        if os.path.realpath(path) == os.devnull:
            continue
        try:
            with open(path, "rb"):
                found = True
        except FileNotFoundError:
            continue
        except OSError:
            raise Unreadable("the global git configuration")
    if not found:
        raise Unreadable("the global git configuration (none can be found)")
    values = []
    for key in ("user.name", "user.email"):
        try:
            r = run(["git", "config", "--global", key], env=git_env())
        except OSError:
            raise Unreadable("the global git configuration (git did not start)")
        if r.returncode not in (0, 1):
            raise Unreadable("the global git configuration (git exit %d)" % r.returncode)
        if r.stdout.strip():
            values.append(r.stdout.strip())
    return values


SOURCES = (
    ("a value from your private scan denylist",
     lambda cfg: [x for x in secret(cfg, "SCAN_DENYLIST").split(",") if x.strip()]),
    ("your global git name or email", lambda cfg: git_identity()),
    ("your macOS username or home folder", lambda cfg: [getpass.getuser(), str(pathlib.Path.home())]),
    ("this Mac's name", lambda cfg: [socket.gethostname().split(".")[0]]),
)


def private_values(cfg):
    """(label -> values that could be read, labels of the sources that could not)."""
    values, unreadable = {}, []
    for label, read in SOURCES:
        try:
            values[label] = read(cfg)
        except Unreadable:
            unreadable.append(label)
    return values, unreadable


# ----- the digest (spec 0.18 section 7) -------------------------------------------

def tokens(text):
    """Lowercase; runs outside [a-z0-9@._+-] become one space; a token's leading and trailing "._+-"
    are dropped, so "Name." at the end of a sentence still matches."""
    out = []
    for t in re.sub(r"[^a-z0-9@._+-]+", " ", text.lower()).split():
        t = t.strip("._+-")
        if t:
            out.append(t)
    return out


def hashed(salt, words):
    return hashlib.sha256((salt + " ".join(words)).encode("utf-8")).hexdigest()


def digest_path(cfg):
    operator = config_path(cfg, "operator")
    return os.path.join(operator, "privacy-digest.json") if operator else ""


def write_digest(cfg):
    path = digest_path(cfg)
    if not path:
        print("error: no paths.operator in the config; nothing written", file=sys.stderr)
        return 2
    if not os.path.isdir(os.path.dirname(path)):
        print("error: paths.operator names a missing folder; nothing written", file=sys.stderr)
        return 2
    values, unreadable = private_values(cfg)
    if unreadable:
        print("error: cannot read %s; run --write-digest outside the sandbox; nothing written"
              % ", ".join(unreadable), file=sys.stderr)
        return 2
    salt = os.urandom(16).hex()
    entries = {}
    for vals in values.values():
        for v in vals:
            words = tokens(v)
            if words:
                entries[hashed(salt, words)] = len(words)
    data = {"schema": 1, "salt": salt,
            "values": [{"words": n, "sha256": h} for h, n in sorted(entries.items())]}
    fd, tmp = tempfile.mkstemp(prefix=".privacy-digest.", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    print("wrote the privacy digest: %d salted hashes, no plain value" % len(entries))
    return 0


def load_digest(cfg):
    """(salt, {words: set of hashes}) or None when there is no usable digest."""
    path = digest_path(cfg)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        salt = data["salt"]
        by_words = {}
        for v in data["values"]:
            by_words.setdefault(int(v["words"]), set()).add(v["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(salt, str) or not by_words:
        return None
    return salt, by_words


def digest_hits(digest, text):
    """[(file, line)] where a run of tokens hashes to a digest entry."""
    salt, by_words = digest
    hits = set()
    for f, t in text.items():
        toks, lines = [], []
        for n, line in enumerate(t.splitlines(), 1):
            for tok in tokens(line):
                toks.append(tok)
                lines.append(n)
        for size, wanted in by_words.items():
            for i in range(len(toks) - size + 1):
                if hashed(salt, toks[i:i + size]) in wanted:
                    hits.add((f, lines[i]))
    return sorted(hits)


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


def option(args, name):
    """Removes `name <value>` from args and returns the value (None when absent)."""
    if name not in args:
        return None
    i = args.index(name)
    if i + 1 >= len(args):
        print("error: %s needs a value" % name, file=sys.stderr)
        sys.exit(2)
    value = args[i + 1]
    del args[i:i + 2]
    return value


class ScanError(Exception):
    """The file list or a listed file cannot be read: exit 2, never CLEAN."""


def list_files(repo):
    """The files git would commit, listed without the personal git configuration (spec 0.18 section 7):
    losing a global excludes file only adds files to the scan. Fails closed: ScanError."""
    env = git_env(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    name = shown(os.path.basename(repo))
    try:
        r = subprocess.run(["git", "ls-files", "-c", "-o", "--exclude-standard", "-z"], cwd=repo, env=env,
                           capture_output=True)
    except OSError:
        raise ScanError("cannot list the files of %s (git did not start)" % name)
    if r.returncode != 0:
        raise ScanError("cannot list the files of %s (git exit %d)" % (name, r.returncode))
    return [f for f in r.stdout.decode("utf-8", "surrogateescape").split("\0") if f]


def read_files(repo, files):
    """{relative path: text} of every listed regular file under the size limit. A listed file that is
    gone, is not a regular file (lstat), or is binary (invalid UTF-8) is skipped; any other error, or no
    file readable at all, is a ScanError."""
    text, eligible = {}, 0
    for f in files:
        p = os.path.join(repo, f)
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            continue
        except OSError:
            raise ScanError("cannot read %s" % shown(f))
        if not stat.S_ISREG(st.st_mode):
            continue
        try:
            if st.st_size >= 5_000_000:
                continue
            eligible += 1
            with open(p, encoding="utf-8") as fh:
                text[f] = fh.read()
        except UnicodeDecodeError:
            continue
        except OSError:
            raise ScanError("cannot read %s" % shown(f))
    if eligible and not text:
        raise ScanError("scanned 0 of %d files" % eligible)
    return text


def main():
    args = sys.argv[1:]
    if args[:1] in (["--help"], ["-h"]):
        print(__doc__)
        return 0
    if args[:1] == ["--message"]:
        bad = check_message(args[1])
        for b in bad:
            print("FAIL  " + b)
        print("commit message is clean" if not bad else "")
        return 1 if bad else 0
    config = option(args, "--config") or DEFAULT_CONFIG
    try:
        cfg = load_config(config)
    except Unreadable:
        print("error: cannot read the config %s" % config, file=sys.stderr)
        return 2
    if "--write-digest" in args:
        return write_digest(cfg)
    if not args or args[0].startswith("-"):
        print(__doc__)
        return 2
    repo = os.path.abspath(args[0])
    values, unreadable = private_values(cfg)
    digest = None
    if unreadable:
        digest = load_digest(cfg)
        if digest is None:
            print("cannot read %s, and there is no privacy digest; %s" % (", ".join(unreadable), DIGEST_HINT))
            return 3
    try:
        files = list_files(repo)
        text = read_files(repo, files)
    except ScanError as e:
        print("%s; do not commit" % e)
        return 2
    failed = 0
    print("Scanning %d files in %s" % (len(text), shown(os.path.basename(repo))))
    for name, rx in PATTERNS.items():
        # Tenth amendment: the matched value decides (ALLOWED_EMAIL) but is never printed.
        hits = sorted({f for f, t in text.items() for m in re.finditer(rx, t)
                       if name != "email address" or not ALLOWED_EMAIL.search(m.group(0))})
        print(("PASS  " if not hits else "FAIL  ") + name
              + ("" if not hits else " found in: " + found_in(shown(f) for f in hits)))
        failed += bool(hits)
    for name, vals in values.items():
        hits = sorted({f for f, t in text.items() for v in vals if v and v.lower() in t.lower()})
        print(("PASS  " if not hits else "FAIL  ") + name
              + ("" if not hits else " found in: " + ", ".join(shown(f) for f in hits)))
        failed += bool(hits)
    if digest is not None:
        hits = digest_hits(digest, text)
        print(("PASS  " if not hits else "FAIL  ") + "a private value from the digest (%s unreadable)"
              % ", ".join(unreadable)
              + ("" if not hits else " found in: " + ", ".join("%s:%d" % (shown(f), n) for f, n in hits)))
        failed += bool(hits)
    gitleaks = shutil.which("gitleaks")
    gl = None
    if gitleaks is None:
        print("SKIP  gitleaks is not installed")
    else:
        try:
            gl = run([gitleaks, "dir", repo, "--no-banner", "--redact"])
        except OSError:
            print("SKIP  gitleaks did not start")
    if gl is not None:
        print(("PASS  " if gl.returncode == 0 else "FAIL  ") + "gitleaks (files)")
        failed += gl.returncode != 0
    if "--history" in args:
        try:
            failed += history_pass(repo, gitleaks, files)
        except ScanError as e:
            print("%s; do not commit" % e)
            return 2
    print("\nCLEAN: safe to commit." if not failed else "\n%d check(s) failed: do not commit." % failed)
    return 1 if failed else 0


SUMMARY = re.compile(r"\b(\d+) commits? scanned")
LOG_ERROR = re.compile(r"\b(ERR|FTL)\b")
COLOUR = re.compile(r"\x1b\[[0-9;]*m")   # gitleaks colours its log even through a pipe


ATTRIBUTES = ".gitattributes"     # compared after str.casefold()


GITLEAKS_CONFIGS = (".gitleaks.toml", ".gitleaksignore")   # compared after str.casefold() (ninth amendment)


def is_attributes(path):
    return path.rsplit("/", 1)[-1].casefold() == ATTRIBUTES


def is_gitleaks_config(path):
    return path.rsplit("/", 1)[-1].casefold() in GITLEAKS_CONFIGS


def symlinked_folder(path):
    """True when the symlink at `path` leads to a folder, or its target cannot be checked (fail closed).
    A dangling link (FileNotFoundError, NotADirectoryError) or a non-folder target is not a hit."""
    try:
        return stat.S_ISDIR(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def tree_attributes(repo):
    """(.gitattributes paths, symlinked folder paths, gitleaks config paths) of the work tree, repo-relative,
    ignored files included. The walk follows no symlink and skips only the top .git folder. A folder it cannot
    list: ScanError."""
    found, links, configs, stack = [], [], [], [""]
    while stack:
        rel = stack.pop()
        try:
            with os.scandir(os.path.join(repo, rel) if rel else repo) as it:
                entries = list(it)
            for e in entries:
                if not rel and e.name == ".git":
                    continue
                path = rel + "/" + e.name if rel else e.name
                if e.name.casefold() == ATTRIBUTES:
                    found.append(path)
                if e.name.casefold() in GITLEAKS_CONFIGS:
                    configs.append(path)
                if e.is_symlink():
                    if symlinked_folder(os.path.join(repo, path)):
                        links.append(path)
                elif e.is_dir(follow_symlinks=False):
                    stack.append(path)
        except OSError:
            raise ScanError("gitleaks history scan did not run: cannot read %s" % shown(rel or "."))
    return found, links, configs


def attributes_check(repo, files, env):
    """Spec 0.18 section 7 (sixth and ninth amendments): any attributes file can hide a commit's content
    from gitleaks, and a gitleaks config file (.gitleaks.toml, .gitleaksignore) can allowlist a finding, so
    any one found, in .git/info, the work tree, the index or any commit, prints its line and fails closed
    before gitleaks starts. Never reads one. Every printed path goes through shown()."""
    name = shown(os.path.basename(repo))
    info = False
    try:
        os.lstat(os.path.join(repo, ".git", "info", "attributes"))
        info = True
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        raise ScanError("gitleaks history scan did not run: cannot check .git/info/attributes")
    tree, links, tree_configs = tree_attributes(repo)
    present = set(tree) | {f for f in files if is_attributes(f)}
    configs = set(tree_configs) | {f for f in files if is_gitleaks_config(f)}
    try:
        r = subprocess.run(["git", "log", "--all", "-m", "--format=", "--name-only"], cwd=repo, env=env,
                           capture_output=True)
        listing = r.stdout.decode("utf-8") if r.returncode == 0 else None
    except (OSError, UnicodeDecodeError):
        listing = None
    if listing is None:
        raise ScanError("gitleaks history scan did not run: cannot list the history of %s" % name)
    history, config_history = set(), set()
    for line in listing.splitlines():
        if line.startswith('"') and line.endswith('"') and len(line) >= 2:
            line = line[1:-1]
        if line and is_attributes(line):
            history.add(line)
        if line and is_gitleaks_config(line):
            config_history.add(line)
    lines = (["attributes file present: .git/info/attributes"] if info else []) \
        + ["attributes file present: %s" % shown(p) for p in sorted(present)] \
        + ["symlinked folder in work tree: %s" % shown(p) for p in sorted(links)] \
        + ["attributes file in history: %s" % shown(p) for p in sorted(history)]
    # Ninth amendment: a gitleaks config file can allowlist a finding; never read, only named.
    config_lines = ["gitleaks config present: %s" % shown(p) for p in sorted(configs)] \
        + ["gitleaks config in history: %s" % shown(p) for p in sorted(config_history)]
    for line in lines + config_lines:
        print(line)
    attributes_closing = "gitleaks history scan did not run: attributes file found"
    if lines and config_lines:
        print("%s; do not commit" % attributes_closing)
    if config_lines:
        raise ScanError("gitleaks history scan did not run: gitleaks config found")
    if lines:
        raise ScanError(attributes_closing)


def rewrite_check(repo, env):
    """Spec 0.18 section 7 (eighth amendment): a replace ref or a grafts file can hide a commit from
    gitleaks while a push still sends it, so any one found prints its line and fails closed before the
    commit count and before gitleaks starts. Returns None when there is none."""
    name = shown(os.path.basename(repo))
    try:
        r = subprocess.run(["git", "for-each-ref", "--format=%(refname)", "refs/replace/"], cwd=repo, env=env,
                           capture_output=True)
        listing = r.stdout.decode("utf-8") if r.returncode == 0 else None
    except (OSError, UnicodeDecodeError):
        listing = None
    if listing is None:
        raise ScanError("gitleaks history scan did not run: cannot list the refs of %s" % name)
    lines = ["history rewrite present: %s" % shown(ref) for ref in listing.splitlines() if ref]
    try:
        os.lstat(os.path.join(repo, ".git", "info", "grafts"))
        lines.append("history rewrite present: .git/info/grafts")
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        raise ScanError("gitleaks history scan did not run: cannot check .git/info/grafts")
    if lines:
        for line in lines:
            print(line)
        raise ScanError("gitleaks history scan did not run: history rewrite found")


def commit_count(repo, env):
    """`git rev-list --all --count` with the cleaned environment (spec 0.18 section 7, ninth amendment).
    Returns the integer; anything else is a ScanError."""
    try:
        r = subprocess.run(["git", "rev-list", "--all", "--count"], cwd=repo, env=env, capture_output=True)
        counted = r.stdout.decode("utf-8").strip() if r.returncode == 0 else ""
    except (OSError, UnicodeDecodeError):
        counted = ""
    if not re.fullmatch(r"\d+", counted):
        raise ScanError("gitleaks history scan did not run: cannot count the commits of %s"
                        % shown(os.path.basename(repo)))
    return int(counted)


def ref_check(repo, env):
    """Spec 0.18 section 7 (tenth amendment): a ref to a blob or a tree is published by a push, but no
    commit walk reads it. Every ref is peeled fully (`<objectname>^{}`, one cat-file call); a ref passes
    only when it peels to a commit. Any other ref prints its name and fails closed before the commit
    count. The object's content is never read. Returns None when every ref passes."""
    name = shown(os.path.basename(repo))
    try:
        r = subprocess.run(["git", "for-each-ref", "--format=%(objectname) %(refname)"], cwd=repo, env=env,
                           capture_output=True)
        listing = r.stdout.decode("utf-8") if r.returncode == 0 else None
    except (OSError, UnicodeDecodeError):
        listing = None
    refs = []
    for line in (listing or "").splitlines():
        if " " not in line:
            listing = None
            break
        refs.append(line.split(" ", 1))
    if listing is None:
        raise ScanError("gitleaks history scan did not run: cannot list the refs of %s" % name)
    if not refs:
        return None
    query = "".join("%s^{}\n" % obj for obj, _ in refs).encode("utf-8")
    try:
        c = subprocess.run(["git", "cat-file", "--batch-check=%(objecttype)"], cwd=repo, env=env,
                           input=query, capture_output=True)
        types = c.stdout.decode("utf-8").splitlines() if c.returncode == 0 else None
    except (OSError, UnicodeDecodeError):
        types = None
    if types is None or len(types) != len(refs) or any(t not in ("commit", "tree", "blob") for t in types):
        raise ScanError("gitleaks history scan did not run: cannot check the refs of %s" % name)
    lines = ["ref does not point to a commit: %s" % shown(ref) for (_, ref), t in zip(refs, types) if t != "commit"]
    if lines:
        for line in lines:
            print(line)
        raise ScanError("gitleaks history scan did not run: non-commit ref found")
    return None


def gitleaks_env(env):
    """The `gitleaks git` call's environment from the cleaned `env`. Attributes pinned off (seventh
    amendment): every caller GIT_CONFIG_* override dropped, then our own set. No GITLEAKS_* variable (ninth
    amendment): gitleaks uses its built-in config."""
    gl_env = {k: v for k, v in env.items()
              if k not in ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_ATTR_SOURCE")
              and not k.startswith("GIT_CONFIG_KEY_") and not k.startswith("GIT_CONFIG_VALUE_")
              and not k.startswith("GITLEAKS_")}
    gl_env.update(GIT_ATTR_NOSYSTEM="1", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.attributesFile",
                  GIT_CONFIG_VALUE_0="/dev/null")
    return gl_env


HISTORY_PATCH = ["git", "log", "--encoding=UTF-8", "--root", "--all", "-p", "--text", "--no-textconv",
                 "--no-ext-diff", "--diff-merges=first-parent", "--no-color", "--no-relative", "--no-show-signature",
                 "--src-prefix=a/", "--dst-prefix=b/", "--format=commit %h"]


def added_text(patch, commits=None):
    """{(short hash, path): the added lines of that commit and file, each without its leading +, joined
    with newlines} from HISTORY_PATCH output (spec 0.18 section 7, tenth and eleventh amendments). The
    patch is split on "\\n" only, so file content cannot forge a header or hide text behind another line
    break; a trailing "\\r" stays in its line. The short hash of every `commit ` header read is added to
    `commits` (a set) when one is given."""
    added, commit, path, hunk = {}, None, None, False
    for line in patch.split("\n"):
        if line.startswith("commit "):
            commit, path, hunk = line[len("commit "):], None, False
            if commits is not None:
                commits.add(commit)
        elif line.startswith("diff --git "):
            path, hunk = None, False
        elif not hunk:
            if line.startswith("+++ "):
                name = line[4:]
                if name.endswith("\t"):
                    name = name[:-1]
                if name == "/dev/null":
                    path = None
                else:
                    if name.startswith('"') and name.endswith('"') and len(name) >= 2:
                        name = name[1:-1]
                    path = name[2:] if name.startswith("b/") else name
            elif line.startswith("@@"):
                hunk = True
        elif line.startswith("+"):
            if commit is not None and path is not None:
                added.setdefault((commit, path), []).append(line[1:])
    return {k: "\n".join(v) for k, v in added.items()}


def history_patterns(repo, env, count):
    """The scan's own PATTERNS over every line ever added in a commit that --all reaches (spec 0.18
    section 7, tenth and eleventh amendments): gitleaks' path allowlist cannot hide a match here. Fails
    closed unless the distinct commits read equal `count` (commit_count's result). Prints one line per
    pattern, never a value, and returns the number of FAIL lines. A git call that fails: ScanError."""
    hp_env = dict(gitleaks_env(env), GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_1="core.quotePath",
                  GIT_CONFIG_VALUE_1="true")
    try:
        r = subprocess.run(HISTORY_PATCH, cwd=repo, env=hp_env, capture_output=True)
        patch = (r.stdout or b"").decode("utf-8", "replace") if r.returncode == 0 else None
    except OSError:
        patch = None
    if patch is None:
        raise ScanError("history pattern scan failed: cannot read the history of %s"
                        % shown(os.path.basename(repo)))
    commits = set()
    added = added_text(patch, commits)
    if count > 0 and not commits:
        raise ScanError("history pattern scan failed: no commits read from %s" % shown(os.path.basename(repo)))
    if len(commits) != count:
        raise ScanError("history pattern scan failed: commit count mismatch (%d of %d)" % (len(commits), count))
    failed = 0
    for name, rx in PATTERNS.items():
        hits = sorted({key for key, t in added.items() for m in re.finditer(rx, t)
                       if name != "email address" or not ALLOWED_EMAIL.search(m.group(0))})
        if hits:
            print("FAIL  %s (history) found in: %s" % (name, found_in("%s %s" % (h, shown(p)) for h, p in hits)))
        else:
            print("PASS  %s (history)" % name)
        failed += bool(hits)
    return failed


def history_pass(repo, gitleaks, files):
    """gitleaks, then the scan's own patterns, over every commit, failing closed (spec 0.18 section 7, M1
    and the tenth amendment). Returns the number of failed checks (gitleaks counts 1); every other ending
    is a ScanError (exit 2, never PASS and never CLEAN). gitleaks output is never printed. `files` is the
    scan's own git ls-files list (the index is checked for attributes)."""
    name = os.path.basename(repo)
    if gitleaks is None:
        raise ScanError("gitleaks history scan did not run: gitleaks not installed")
    st = None
    try:
        st = os.lstat(os.path.join(repo, ".git"))
    except OSError:
        pass
    if st is None or not stat.S_ISDIR(st.st_mode):
        raise ScanError("gitleaks history scan did not run: .git is not a folder")
    failed = "gitleaks history scan failed: %s"
    try:
        os.lstat(os.path.join(repo, ".git", "shallow"))
        shallow = True      # commits missing from both counts: never start gitleaks
    except FileNotFoundError:
        shallow = False
    except OSError:
        raise ScanError("gitleaks history scan did not run: cannot check .git/shallow")
    if shallow:
        raise ScanError(failed % "shallow repository")
    env = git_env(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    # Order (tenth amendment): rewrite_check, ref_check, commit_count, attributes_check, gitleaks, then
    # history_patterns. Each step that fails closed raises ScanError and no later step runs.
    rewrite_check(repo, env)
    ref_check(repo, env)
    count = commit_count(repo, env)
    attributes_check(repo, files, env)
    gl_env = gitleaks_env(env)
    try:
        gh = subprocess.run([gitleaks, "git", repo, "--no-banner", "--redact", "--exit-code", "1",
                             "--log-level", "info", "--no-color", "--ignore-gitleaks-allow",
                             "--log-opts", "--full-history --all --text --no-textconv --no-ext-diff"
                             " --diff-merges=first-parent"],
                            cwd=repo, env=gl_env, capture_output=True)
    except OSError:
        raise ScanError("gitleaks history scan did not run: gitleaks did not start")
    if gh.returncode == 1:
        print("FAIL  gitleaks (history)")
        return 1 + history_patterns(repo, env, count)
    if gh.returncode != 0:
        raise ScanError(failed % ("exit %d" % gh.returncode))
    try:
        out, err = (gh.stdout or b"").decode("utf-8"), (gh.stderr or b"").decode("utf-8")
    except UnicodeDecodeError:
        raise ScanError(failed % "gitleaks output unreadable")
    output = COLOUR.sub("", out) + "\n" + COLOUR.sub("", err)
    if LOG_ERROR.search(output):
        raise ScanError(failed % "error reported")
    m = SUMMARY.search(output)
    if m is None and count > 0:
        raise ScanError(failed % "no commit count")
    scanned = count if m is None else int(m.group(1))
    if scanned != count:
        raise ScanError(failed % ("commit count mismatch (%d of %d)" % (scanned, count)))
    print("PASS  gitleaks (history, %d commits)" % scanned)
    return history_patterns(repo, env, count)


if __name__ == "__main__":
    sys.exit(main())
