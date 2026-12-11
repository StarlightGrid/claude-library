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

Both commands also check invariants (spec 0.18 5.4.2), on every run, which make check exit 1 and record
exit 2: a nested .git or a .gitmodules anywhere in a work tree; a gitlink or a .git/.gitmodules path in
.git/index (parsed read-only: versions 2 to 4, a split index fails closed); info/grafts,
objects/info/alternates, replace refs and .git/config.worktree; an operation in progress in .git
(rebase-merge, rebase-apply, sequencer, MERGE_HEAD, CHERRY_PICK_HEAD, REVERT_HEAD, BISECT_LOG,
rr-cache, BISECT_START); a GIT_* variable (or XDG_CONFIG_HOME) that redirects git set in the guard's own
environment (the value is never printed); a nested
.git, a bare-shaped folder (HEAD with objects and refs, or HEAD with commondir, which is never read) or a
symlink leaving the root or into a top .git anywhere below the root. The
walks never follow a symlink and stop at MAX_DEPTH or MAX_ENTRIES with a finding. Every run that walked
ends with `walked <n> entries in <s> s`.

Standard library only. Python 3.9 or newer.
"""
import collections
import hashlib
import json
import os
import stat
import struct
import sys
import tempfile
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.dirname(HERE), "starlight.config.json")
RECORD = os.path.join(HERE, "git-guard.json")
ROOT_NAMES = (".git", "head")             # compared after str.casefold()
GIT_NAMES = ("commondir", "modules", "config.worktree")   # compared after fold()
ROOT_LABEL = "workshop root"
# Spec 0.18 5.4.2 item 7: matched exactly, case-sensitive, as git reads them.
ENV_NAMES = frozenset((
    "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR",
    "GIT_CEILING_DIRECTORIES", "GIT_GRAFT_FILE", "GIT_REPLACE_REF_BASE", "XDG_CONFIG_HOME"))
ENV_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
# Spec 0.18 5.4.2 item 8: in .git, compared after fold(); printed as spelled here.
OPERATIONS = ("rebase-merge", "rebase-apply", "sequencer", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
              "BISECT_LOG", "rr-cache", "BISECT_START")

# Spec 0.18 section 5.4.2 (fourth amendment). Changing these is a reviewed change.
MAX_DEPTH = 64                  # folder levels below <root>
MAX_ENTRIES = 1_000_000         # entries in one run, both walks together
MAX_LINES = 50                  # finding lines printed, then "... and <n> more"
MAX_SHOWN = 200                 # characters of a path shown
INDEX_MAX = 64 * 1024 * 1024    # bytes of .git/index read
PATH_MAX = 4096                 # bytes of one index path
# The characters git ignores in .git on macOS (is_hfs_dotgit).
IGNORED = frozenset(list(range(0x200C, 0x2010)) + list(range(0x202A, 0x202F)) + list(range(0x206A, 0x2070))
                    + [0xFEFF])


class Refused(Exception):
    """Exit 2: the record, the config or a repository cannot be used."""


def fold(name):
    """A name as git compares it on macOS: the ignored characters removed, NFC, casefold."""
    s = "".join(c for c in name if ord(c) not in IGNORED)
    try:
        s = unicodedata.normalize("NFC", s)
    except ValueError:
        pass
    return s.casefold()


def shown(text):
    """A path for printing: characters outside printable ASCII as ?, cut at MAX_SHOWN characters."""
    return "".join(c if 0x20 <= ord(c) < 0x7F else "?" for c in text)[:MAX_SHOWN]


class NotRegular(OSError):
    """A file the guard would open is not a regular file (a symlink, a FIFO, a folder, a device)."""


def open_regular(path):
    """A read-only file object for <path>, only when it is a regular file: lstat first, then an open that
    never follows a symlink or blocks on a FIFO, then fstat of the open file. NotRegular otherwise."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise NotRegular("not a regular file")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NotRegular("not a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def sha256_file(path):
    h = hashlib.sha256()
    with open_regular(path) as f:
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
    return "%s exists" % " and ".join(shown(n) for n in sorted(set(hits) | set(present)))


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


def mask_word(text):
    """Lower case, with anything outside [a-z0-9-] shown as ?."""
    return "".join(c if c in "abcdefghijklmnopqrstuvwxyz0123456789-" else "?" for c in text.lower())


def config_names(data):
    """Spec 0.31 section 14.7: [[masked header, key], ...] of a .git/config, in file order. A subsection
    name is replaced by "<name>"; no value is read into the result. A reading aid, never a judgement."""
    pairs, header, cont = [], None, False
    for raw in data.decode("utf-8", "replace").split("\n"):
        line = raw.rstrip("\r")
        was_cont, cont = cont, line.endswith("\\")
        if was_cont:
            continue
        text = line.strip()
        if text.startswith("["):
            end = text.find("]")
            body = text[1:end] if end > 0 else text[1:]
            name, _, sub = body.partition(" ")
            if "." in name and not sub:
                name, _, sub = name.partition(".")
                sub = sub or "x"
            header = "[%s%s]" % (mask_word(name.strip()), ' "<name>"' if sub.strip() else "")
            text = text[end + 1:].strip() if end > 0 else ""
        if header is None or not text or text[0] in "#;":
            continue
        words = text.split("=", 1)[0].split()
        if words:
            pairs.append([header, mask_word(words[0])])
    return pairs


def names_lines(label, old, new):
    """The added and removed lines of section 14.7, comparing [header, key] pairs as multisets."""
    try:
        old = [tuple(p) for p in old]
        new = [tuple(p) for p in new]
        if not all(len(p) == 2 and all(isinstance(x, str) for x in p) for p in old + new):
            return []
    except TypeError:
        return []
    left_old, left_new = collections.Counter(old), collections.Counter(new)
    added, removed = left_new - left_old, left_old - left_new
    lines = []
    for verb, count, order in (("added", added, new), ("removed", removed, old)):
        left, headers = collections.Counter(count), []
        for header, key in order:
            if left[(header, key)] > 0:
                left[(header, key)] -= 1
                for h in headers:
                    if h[0] == header:
                        h[1].append(key)
                        break
                else:
                    headers.append((header, [key]))
        for header, keys in headers:
            lines.append("%s: .git/config: %s %s %s" % (label, verb, header, ", ".join(keys)))
    return lines


def inspect(root, name):
    """(entry, problems) for one repository. entry is None when .git is not a real folder. An OSError
    while listing or hashing inside .git is a refusal naming the repository."""
    repo = os.path.join(root, name)
    label = shown(name)
    st = lstat_or_none(repo)
    if st is None:
        return None, ["%s: the repository folder is missing" % label]
    if not stat.S_ISDIR(st.st_mode):
        return None, ["%s: the repository folder is not a real folder" % label]
    git = os.path.join(repo, ".git")
    st = lstat_or_none(git)
    if st is None:
        return None, ["%s: .git is missing" % label]
    if not stat.S_ISDIR(st.st_mode):
        return None, ["%s: .git is not a folder" % label]
    problems = []
    try:
        listed = sorted(n for n in os.listdir(git) if fold(n) in GIT_NAMES)
        for n in GIT_NAMES:
            if lstat_or_none(os.path.join(git, n)) is not None and not [x for x in listed if fold(x) == n]:
                listed.append(n)
        for n in sorted(listed):
            problems.append("%s: .git/%s exists" % (label, shown(n)))
        config = os.path.join(git, "config")
        st = lstat_or_none(config)
        if st is None or not stat.S_ISREG(st.st_mode):
            raise Refused("%s: .git/config is missing or not a regular file" % label)
        with open_regular(config) as f:
            data = f.read()
        entry = {"config": hashlib.sha256(data).hexdigest(), "names": config_names(data),
                 "hooks": hooks_list(os.path.join(git, "hooks"))}
    except OSError as e:
        raise Refused("%s: cannot read .git (%s)" % (label, type(e).__name__))
    return entry, problems


# ----- 5.4.2 item 2: the index, parsed read-only in Python (no git) ------------------------------------

class Unparsable(Exception):
    """The index cannot be parsed; the message is the reason."""


def read_index(path):
    """[(path bytes, mode)] of .git/index; [] when it is missing. Unparsable otherwise."""
    try:
        f = open_regular(path)
    except FileNotFoundError:
        return []
    except NotRegular:
        raise Unparsable("not a regular file")
    with f:
        if os.fstat(f.fileno()).st_size > INDEX_MAX:
            raise Unparsable("too large")
        data = f.read(INDEX_MAX + 1)
    if len(data) > INDEX_MAX:
        raise Unparsable("too large")
    return parse_index(data)


def parse_index(data):
    """Versions 2, 3 and 4, SHA-1 only (spec 0.18 5.4.2, "Index parsing")."""
    if data[:4] != b"DIRC":
        raise Unparsable("signature")
    if len(data) < 12:
        raise Unparsable("truncated")
    version, count = struct.unpack(">II", data[4:12])
    if version not in (2, 3, 4):
        raise Unparsable("version %d" % version)
    if len(data) < 32:
        raise Unparsable("truncated")
    body, trailer = data[:-20], data[-20:]
    if trailer != bytes(20) and hashlib.sha1(body).digest() != trailer:
        raise Unparsable("checksum")
    n, pos, prev, entries = len(body), 12, b"", []
    for _ in range(count):
        if pos + 62 > n:
            raise Unparsable("truncated")
        mode = struct.unpack(">I", body[pos + 24:pos + 28])[0]
        flags = struct.unpack(">H", body[pos + 60:pos + 62])[0]
        fixed = 62
        if flags & 0x4000:
            if version == 2:
                raise Unparsable("extended flag in version 2")
            fixed = 64
        start = pos + fixed
        if start >= n:
            raise Unparsable("truncated")
        if version == 4:
            cur = start
            b = body[cur]
            cur += 1
            strip = b & 0x7F
            while b & 0x80:
                if cur >= n:
                    raise Unparsable("truncated")
                b = body[cur]
                cur += 1
                strip = ((strip + 1) << 7) | (b & 0x7F)
            if strip > len(prev):
                raise Unparsable("prefix")
            nul = body.find(b"\0", cur)
            if nul < 0:
                raise Unparsable("truncated")
            path = prev[:len(prev) - strip] + body[cur:nul]
            if len(path) > PATH_MAX:
                raise Unparsable("path too long")
            pos = nul + 1
        else:
            length = flags & 0xFFF
            if length < 0xFFF:
                real = length
            else:
                window = body[start:start + PATH_MAX + 1]
                real = window.find(b"\0")
                if real < 0:
                    raise Unparsable("path too long" if len(window) > PATH_MAX else "truncated")
            end = pos + ((fixed + real + 8) & ~7)
            if end > n:
                raise Unparsable("truncated")
            if body[start + real:end] != bytes(end - start - real):
                raise Unparsable("padding")
            path = body[start:start + real]
            pos = end
        entries.append((path, mode))
        prev = path
    while pos < n:
        if pos + 8 > n:
            raise Unparsable("truncated")
        signature = body[pos:pos + 4]
        size = struct.unpack(">I", body[pos + 4:pos + 8])[0]
        if pos + 8 + size > n:
            raise Unparsable("truncated")
        if not 0x41 <= signature[0] <= 0x5A:
            raise Unparsable("split index" if signature == b"link" else "required extension")
        pos += 8 + size
    return entries


def index_findings(name, git):
    """Lines for gitlinks and .git or .gitmodules paths in the index; an index that cannot be parsed, or
    any exception while parsing it, is a finding too (never a pass)."""
    label = shown(name)
    try:
        lines = []
        for path, mode in read_index(os.path.join(git, "index")):
            text = path.decode("utf-8", "surrogateescape")
            if mode & 0o170000 == 0o160000:
                lines.append("%s: gitlink in the index: %s" % (label, shown(text)))
            if any(fold(c) in (".git", ".gitmodules") for c in text.split("/")):
                lines.append("%s: .git or .gitmodules in the index: %s" % (label, shown(text)))
        return lines
    except Unparsable as e:
        return ["%s: index cannot be parsed (%s)" % (label, e)]
    except Exception:
        return ["%s: index cannot be parsed (internal error)" % label]


# ----- 5.4.2 item 3: history rewriting -----------------------------------------------------------------

def present(folder, want):
    """True when folder/want exists (lstat) or a name in folder's listing folds to `want`."""
    try:
        os.lstat(os.path.join(folder, want))
        return True
    except (FileNotFoundError, NotADirectoryError):
        pass
    try:
        return any(fold(n) == want for n in os.listdir(folder))
    except (FileNotFoundError, NotADirectoryError):
        return False


def history_findings(name, git):
    label = shown(name)
    lines = []
    try:
        if present(os.path.join(git, "info"), "grafts"):
            lines.append("%s: info/grafts" % label)
        if present(os.path.join(git, "objects", "info"), "alternates"):
            lines.append("%s: objects/info/alternates" % label)
        replace = False
        refs = os.path.join(git, "refs")
        try:
            found = [n for n in os.listdir(refs) if fold(n) == "replace"]
        except (FileNotFoundError, NotADirectoryError):
            found = []
        if lstat_or_none(os.path.join(refs, "replace")) is not None and not found:
            found = ["replace"]
        for n in found:
            st = os.lstat(os.path.join(refs, n))
            if not stat.S_ISDIR(st.st_mode) or os.listdir(os.path.join(refs, n)):
                replace = True
        packed = os.path.join(git, "packed-refs")
        if lstat_or_none(packed) is not None:
            try:
                f = open_regular(packed)
            except NotRegular:
                lines.append("%s: packed-refs is not a regular file" % label)
                f = None
            if f is not None:
                with f:
                    for line in f:
                        parts = line.split()
                        if len(parts) >= 2 and parts[1].startswith(b"refs/replace/"):
                            replace = True
                            break
        if replace:
            lines.append("%s: replace refs" % label)
    except OSError as e:
        lines.append("%s: cannot read: .git (%s)" % (label, type(e).__name__))
    return lines


# ----- 5.4.2 item 8: in-progress operation state --------------------------------------------------------

def operation_findings(name, git):
    """One line per in-progress operation in .git (lstat, or a folded name in the .git listing), spelled
    as OPERATIONS spells it. Nothing in them is read."""
    label = shown(name)
    try:
        listed = {fold(n) for n in os.listdir(git)}
        lines = []
        for op in OPERATIONS:
            if fold(op) in listed or lstat_or_none(os.path.join(git, op)) is not None:
                lines.append("%s: operation in progress: %s" % (label, op))
        return lines
    except OSError as e:
        return ["%s: cannot read: .git (%s)" % (label, type(e).__name__)]


# ----- 5.4.2 item 7: GIT_* variables in the guard's own environment -------------------------------------

def environment_findings():
    """`environment sets <NAME>` for each listed variable present, sorted; the value is never used."""
    found = [n for n in os.environ
             if n in ENV_NAMES or any(n.startswith(p) for p in ENV_PREFIXES)]
    return ["environment sets %s" % shown(n) for n in sorted(found)]


# ----- 5.4.2 items 1, 4, 5 and 6: the walks ------------------------------------------------------------

def parts_of(path):
    return [fold(c) for c in path.split(os.sep) if c]


class Walker:
    """The root-wide walk and the work-tree walks of one run. os.scandir, never following a symlink;
    bounded by MAX_DEPTH and MAX_ENTRIES (both walks together); every error is a finding."""

    def __init__(self, root, repos):
        self.root = root
        self.real_root = os.path.realpath(root)
        self.root_parts = parts_of(self.real_root)
        self.repos = set(repos)
        self.folded_repos = {fold(r) for r in repos}
        self.entries = 0
        self.stopped = False
        self.findings = []
        self.started = time.monotonic()

    def walked(self):
        return "walked %d entries in %.2f s" % (self.entries, time.monotonic() - self.started)

    def add(self, repo, parts, text, error=None):
        """One finding. In a work tree the line starts with `<repo>:` and the path is relative to it."""
        if repo is None:
            line = text % shown("/".join(parts) or ".")
        else:
            line = "%s: %s" % (shown(repo), text % shown("/".join(parts[1:]) or "."))
        if error is not None:
            line += " (%s)" % type(error).__name__
        self.findings.append(line)

    def walk_root(self):
        self.folder(self.root, [], None)

    def repo(self, name):
        """Items 1 to 3 and 5 and 6 for one repository: the index, history rewriting, and its work tree."""
        git = os.path.join(self.root, name, ".git")
        self.findings += index_findings(name, git)
        self.findings += history_findings(name, git)
        self.findings += operation_findings(name, git)
        self.folder(os.path.join(self.root, name), [name], name)

    def folder(self, path, parts, repo):
        if self.stopped:
            return
        if len(parts) > MAX_DEPTH:
            self.findings.append("walk bound exceeded (depth) at %s" % shown("/".join(parts)))
            return
        try:
            with os.scandir(path) as it:
                listing = list(it)
        except OSError as e:
            self.add(repo, parts, "cannot read: %s", e)
            return
        names, below = set(), []
        for entry in listing:
            self.entries += 1
            child = parts + [entry.name]
            if self.entries > MAX_ENTRIES:
                self.findings.append("walk bound exceeded (entries) at %s" % shown("/".join(child)))
                self.stopped = True
                return
            folded = fold(entry.name)
            names.add(folded)
            if not parts and entry.name.casefold() in ROOT_NAMES:
                continue        # exactly the entries the root entry test (5.4.1) judged
            if len(parts) == 1 and repo is not None and entry.name == ".git":
                continue        # the repository's own .git is never walked
            if folded == ".git":
                self.add(repo, child, "nested .git: %s")
            if not parts and entry.name in self.repos:
                continue        # the work-tree walks cover these
            if repo is not None and folded == ".gitmodules":
                self.add(repo, child, ".gitmodules: %s")
            full = os.path.join(path, entry.name)
            try:
                if entry.is_symlink():
                    self.symlink(full, child, repo)
                elif entry.is_dir(follow_symlinks=False):
                    below.append((full, child))
            except OSError as e:
                self.add(repo, child, "cannot read: %s", e)
        # Item 5: HEAD with objects and refs, or HEAD with commondir (never read or followed).
        if "head" in names and ({"objects", "refs"} <= names or "commondir" in names):
            self.findings.append("bare-shaped folder: %s" % shown("/".join(parts) or "."))
        for full, child in below:
            if self.stopped:
                return
            self.folder(full, child, repo)

    def symlink(self, path, parts, repo):
        """Item 6, in its fixed order: into a top .git; then os.stat decides (decision 28)."""
        target = os.path.realpath(path)
        comps, rp = parts_of(target), self.root_parts
        if comps[:len(rp)] == rp and len(comps) > len(rp) + 1 and comps[len(rp)] in self.folded_repos \
                and comps[len(rp) + 1] == ".git":
            self.add(repo, parts, "symlink into .git: %s")
            return
        inside = os.path.commonpath([self.real_root, target]) == self.real_root
        try:
            st = os.stat(path)
        except (FileNotFoundError, NotADirectoryError):
            if not inside:
                self.add(repo, parts, "symlink leaves root (dangling): %s")
            return
        except OSError as e:
            self.add(repo, parts, "cannot read: %s", e)
            return
        if not inside and stat.S_ISDIR(st.st_mode):
            self.add(repo, parts, "symlink leaves root: %s")


def capped(lines):
    if len(lines) <= MAX_LINES:
        return lines
    return lines[:MAX_LINES] + ["... and %d more" % (len(lines) - MAX_LINES)]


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
    problems = []
    reason = root_entry(root)
    if reason:
        problems.append("%s: %s" % (ROOT_LABEL, reason))
    problems += environment_findings()
    repos, bad = repositories(root)
    problems += ["%s: .git is not a folder" % shown(n) for n in bad]
    for n in names:
        if n not in repos:
            raise Refused("%s: not a repository in the workshop root; nothing recorded" % shown(n))
    entries = {}
    for n in repos:
        entry, found = inspect(root, n)
        problems += found
        entries[n] = entry
    walker = Walker(root, repos)
    walker.walk_root()
    for n in names or repos:
        walker.repo(n)
    problems += walker.findings
    if problems:
        for line in capped(problems):
            print(line)
        print("git_guard: nothing recorded; look at each line and route anything unexpected to [security]")
        print(walker.walked())
        return 2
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
    print("git_guard: recorded %s" % (", ".join(shown(n) for n in sorted(names or entries)) or "no repository"))
    print(walker.walked())
    return 0


def cmd_check(names):
    root = load_root()
    lines, refused = [], []
    reason = root_entry(root)
    if reason:
        lines.append("%s: %s" % (ROOT_LABEL, reason))
    lines += environment_findings()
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
            lines.append("%s: .git is not a folder" % shown(n))
            continue
        if n not in record:
            refused.append("%s: not in the record; run git_guard.py record %s if it is yours"
                           % (shown(n), shown(n)))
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
            lines.append("%s: .git/config changed" % shown(n))
            if isinstance(record[n].get("names"), list):
                lines += names_lines(shown(n), record[n]["names"], entry["names"])
        if entry["hooks"] != record[n].get("hooks"):
            lines.append("%s: .git/hooks changed" % shown(n))
    walker = Walker(root, repos)
    walker.walk_root()
    for n in targets:
        if n in repos:
            walker.repo(n)
    lines += walker.findings
    for l in capped(lines) + refused:
        print(l)
    if refused:
        print(walker.walked())
        return 2
    if lines:
        print("git_guard: check failed; do not start the session or run git here; route to [security]")
        print(walker.walked())
        return 1
    print("git_guard: check passed")
    print(walker.walked())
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
