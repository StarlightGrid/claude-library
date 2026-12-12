#!/usr/bin/env python3
"""The operator hook (card 0.31, specs/0.31-agent-runnable-checks.md sections 4, 6.3 and 14).

Two jobs, both started by an agent through one fixed Bash command:

    python3 claude-library/tools/operator_hook.py request sync-agents
    python3 claude-library/tools/operator_hook.py request prune-branch-sections <repo>

`request` runs inside the sandbox. It is a dry run: it changes nothing and prints what the hook would do.
`--hook` is the Claude Code PostToolUse command (/usr/bin/python3 -I <operator>/agent-env/operator_hook.py
--hook). It runs outside the sandbox and acts only when the whole Bash command, with surrounding whitespace
removed, is exactly one of the two request commands. Anything else: it prints nothing and exits 0.

sync-agents   copies the agent profiles of claude-library `main` on GitHub (anonymous, two fixed hosts, size
              limits, the archive is never extracted) into <root>/.claude/agents, rendered by the reviewed
              copy of sync_agents.py.
prune-branch-sections
              removes from <repo>/.git/config the sections that are exactly
              [branch "card/<id>-<slug>"] with the single line `vscode-merge-base = origin/main`, whose
              branch no longer exists, when that is all that differs from the guard record. It never runs git.

The tool loads git_guard.py and sync_agents.py only from <operator>/agent-env (the copies `agent_env.py init`
makes, which no agent can write), never from a work tree. Standard library only. Python 3.9 or newer.
"""
import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
import re
import stat
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
import zlib

sys.dont_write_bytecode = True      # before any copy is loaded: no __pycache__ in the workshop

HOSTS = ("api.github.com", "codeload.github.com")
REPO_NAME = "claude-library"
TIMEOUT = 30
MAX_API = 1024 * 1024               # bytes of the commit reply
MAX_TAR = 20 * 1024 * 1024          # bytes of the archive
MAX_PROFILE = 256 * 1024            # bytes of one profile
MAX_UNPACKED = 64 * 1024 * 1024     # bytes the archive may inflate to (a guard against a decompression bomb)
MAX_MEMBERS = 20000                 # entries in the archive, folders and empty files included
MAX_STDIN = 8 * 1024 * 1024
MAX_CONFIG = 1024 * 1024
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
OWNER = re.compile(r"[A-Za-z0-9-]+")
SHA = re.compile(r"[0-9a-f]{40}")
PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9-]*\.md")
TRIGGER_SYNC = "python3 claude-library/tools/operator_hook.py request sync-agents"
TRIGGER_PRUNE = re.compile(r"python3 claude-library/tools/operator_hook\.py request prune-branch-sections "
                           r"([a-z0-9][a-z0-9-]*)")
HEADER = re.compile(rb'\[branch "(card/[A-Z0-9]+\.[0-9]+[a-z]?-[a-z0-9][a-z0-9-]*)"\]\n')
NOISE_LINE = b"\tvscode-merge-base = origin/main\n"
CONFIG_DIFFERS = ("config differs from the guard record beyond prunable sections; run git_guard.py check and "
                  "route to [security]")


class Refuse(Exception):
    """The action is refused; the message is the one-line reason."""


class AfterWrite(Exception):
    """Something failed after .git/config was written; args[0] is the exception class name."""


class NetFail(Exception):
    """GitHub could not be reached; `name` is the exception class name."""

    def __init__(self, name):
        Exception.__init__(self, name)
        self.name = name


# ----- the network seam --------------------------------------------------------------------------------

class _SameHosts(urllib.request.HTTPRedirectHandler):
    """A redirect may only lead to the other fixed host, over https."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        try:
            port = parts.port
        except ValueError:
            port = -1
        # no other port, and no userinfo (even an empty one)
        if parts.scheme != "https" or parts.hostname not in HOSTS or port not in (None, 443) \
                or "@" in parts.netloc:
            raise urllib.error.URLError("redirect refused")
        return urllib.request.HTTPRedirectHandler.redirect_request(self, req, fp, code, msg, headers, newurl)


def urlopen(request, timeout=None):
    """The only network call. Tests replace it."""
    return urllib.request.build_opener(_SameHosts).open(request, timeout=timeout)


def get(url, limit):
    """The body of one GET, anonymous, at most `limit` bytes; NetFail on a network error."""
    request = urllib.request.Request(url, headers={"User-Agent": "starlight-operator-hook",
                                                   "Accept": "application/vnd.github+json"})
    chunks, total = [], 0
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            while total <= limit:
                chunk = response.read(min(65536, limit + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
    except (OSError, http.client.HTTPException) as e:
        raise NetFail(type(e).__name__)
    if total > limit:
        raise Refuse("the reply from GitHub is over the %d byte limit; nothing written" % limit)
    return b"".join(chunks)


# ----- where things are --------------------------------------------------------------------------------

def locate():
    """<operator>/agent-env: the folder of the installed copy, or, for the work-tree copy, the one beside it."""
    here = os.path.dirname(os.path.realpath(__file__))
    if os.path.basename(here) == "agent-env":
        return here
    return os.path.join(os.path.dirname(os.path.dirname(here)), "operator", "agent-env")


def lstat_or_none(path):
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None


def load_copy(out, name):
    path = os.path.join(out, name)
    st = lstat_or_none(path)
    if st is None or not stat.S_ISREG(st.st_mode):
        raise Refuse("%s is missing from the operator folder; run agent_env.py init" % name)
    spec = importlib.util.spec_from_file_location("_operator_hook_" + name[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_config(out):
    try:
        with open(os.path.join(os.path.dirname(out), "starlight.config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        raise Refuse("cannot read starlight.config.json next to the operator folder")
    if not isinstance(cfg, dict):
        raise Refuse("starlight.config.json is not an object")
    return cfg


def workshop_root(cfg):
    paths = cfg.get("paths")
    root = paths.get("root") if isinstance(paths, dict) else None
    if not isinstance(root, str) or not os.path.isabs(root):
        raise Refuse("paths.root in starlight.config.json is not an absolute path")
    return os.path.abspath(root)


def write_atomic(folder, final, data, mode):
    """Write `data` to <folder>/<final> through a new temporary file in the same folder, then os.replace."""
    tmp = os.path.join(folder, ".operator-hook-" + os.urandom(6).hex())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        os.fchmod(fd, mode)
        f = os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        os.unlink(tmp)
        raise
    try:
        with f:
            f.write(data)
        os.replace(tmp, os.path.join(folder, final))
    except BaseException:
        if lstat_or_none(tmp) is not None:
            os.unlink(tmp)
        raise


# ----- sync-agents -------------------------------------------------------------------------------------

def check_folders(claude, agents):
    """True when <root>/.claude/agents has to be created; Refuse when the folders are not what they should be."""
    st = lstat_or_none(claude)
    if st is None:
        raise Refuse("<root>/.claude is missing; run agent_env.py claude-settings")
    if not stat.S_ISDIR(st.st_mode):
        raise Refuse("<root>/.claude is not a real folder")
    st = lstat_or_none(agents)
    if st is None:
        return True
    if not stat.S_ISDIR(st.st_mode):
        raise Refuse("<root>/.claude/agents is not a real folder")
    return False


def fetch_sha(owner):
    body = get("https://api.github.com/repos/%s/%s/commits/main" % (owner, REPO_NAME), MAX_API)
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        raise Refuse("the commit reply from GitHub is not JSON; nothing written")
    sha = data.get("sha") if isinstance(data, dict) else None
    if not isinstance(sha, str) or not SHA.fullmatch(sha):
        raise Refuse("the commit reply from GitHub holds no valid commit id; nothing written")
    return sha


def gunzip_bounded(archive):
    """The decompressed bytes of exactly one gzip member, never more than MAX_UNPACKED (a decompression bomb
    is stopped while it inflates, before tarfile sees it)."""
    d = zlib.decompressobj(31)
    parts, total, pos, pending = [], 0, 0, b""
    while not d.eof:
        if not pending:
            if pos >= len(archive):
                break
            pending = archive[pos:pos + 65536]
            pos += len(pending)
        out = d.decompress(pending, MAX_UNPACKED + 1 - total)
        pending = d.unconsumed_tail
        total += len(out)
        if total > MAX_UNPACKED:
            raise Refuse("the archive holds too much data; nothing written")
        parts.append(out)
    if not d.eof or d.unused_data or pending or pos < len(archive):
        raise Refuse("the archive cannot be read; nothing written")
    return b"".join(parts)


def read_profiles(archive):
    """{file name: text} from the agents/ folder of the archive, which is only read, never extracted."""
    raw, top, total, count = {}, None, 0, 0
    try:
        stream = gunzip_bounded(archive)
        with tarfile.open(fileobj=io.BytesIO(stream), mode="r:") as tf:
            for member in tf:
                count += 1
                if count > MAX_MEMBERS:
                    raise Refuse("the archive holds too many members; nothing written")
                parts = member.name.split("/")
                if member.name.startswith("/") or any(p in ("", ".", "..") for p in parts):
                    raise Refuse("the archive holds an unsafe path; nothing written")
                if top is None:
                    top = parts[0]
                elif parts[0] != top:
                    raise Refuse("the archive holds more than one top folder; nothing written")
                if not (member.isreg() or member.isdir()):
                    raise Refuse("the archive holds a link or a special file; nothing written")
                total += member.size
                if total > MAX_UNPACKED:
                    raise Refuse("the archive holds too much data; nothing written")
                if member.isreg() and len(parts) == 3 and parts[1] == "agents" and PROFILE_NAME.fullmatch(parts[2]):
                    if member.size > MAX_PROFILE:
                        raise Refuse("a profile is over %d bytes; nothing written" % MAX_PROFILE)
                    if parts[2] in raw:
                        raise Refuse("the archive holds a profile twice; nothing written")
                    raw[parts[2]] = tf.extractfile(member).read(member.size)
    except (tarfile.TarError, EOFError, zlib.error, OSError):
        raise Refuse("the archive cannot be read; nothing written")
    if not raw:
        raise Refuse("the archive holds no profiles; nothing written")
    files = {}
    for fn, data in raw.items():
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise Refuse("a profile is not UTF-8; nothing written")
        files[fn] = text.replace("\r\n", "\n").replace("\r", "\n")
    return files


def current_bytes(path):
    """The bytes of a regular file, or None when it is missing or not a regular file."""
    st = lstat_or_none(path)
    if st is None or not stat.S_ISREG(st.st_mode):
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as f:
        return f.read()


def is_generated(path):
    st = lstat_or_none(path)
    if st is None or not stat.S_ISREG(st.st_mode):
        return False
    data = current_bytes(path)
    return data is not None and b"by tools/sync_agents.py" in data[:600]


def plan(agents, rendered, exists):
    """(names to write, stale generated names to remove) for the rendered {file name: text}."""
    changed = [fn for fn in sorted(rendered)
               if not exists or current_bytes(os.path.join(agents, fn)) != rendered[fn].encode("utf-8")]
    stale = []
    if exists:
        stale = [fn for fn in sorted(os.listdir(agents))
                 if fn.endswith(".md") and fn not in rendered and is_generated(os.path.join(agents, fn))]
    return changed, stale


def action_sync(apply, request):
    out = locate()
    cfg = load_config(out)
    if cfg.get("githubMode") == "local":
        return 0, ["local mode: run sync_agents.py yourself"]
    sync = load_copy(out, "sync_agents.py")
    owner_cfg = cfg.get("owner")
    owner = owner_cfg.get("slug") if isinstance(owner_cfg, dict) else None
    if not isinstance(owner, str) or not OWNER.fullmatch(owner):
        raise Refuse("owner.slug in starlight.config.json is missing or not a valid account name")
    root = workshop_root(cfg)
    claude = os.path.join(root, ".claude")
    agents = os.path.join(claude, "agents")
    create = check_folders(claude, agents)
    sha = None
    try:
        sha = fetch_sha(owner)
        files = read_profiles(get("https://codeload.github.com/%s/%s/tar.gz/%s" % (owner, REPO_NAME, sha), MAX_TAR))
    except NetFail as e:
        if request:
            return 0, ["dry run: GitHub not reachable from here (%s); the hook fetches outside the sandbox%s"
                       % (e.name, " (main %s)" % sha[:12] if sha else "")]
        raise Refuse("GitHub is not reachable (%s); nothing written" % e.name)
    rendered, skipped, problems = sync.build(cfg, files)
    if problems:
        raise Refuse("%d profile problems on main %s; nothing written" % (len(problems), sha[:12]))
    changed, stale = plan(agents, rendered, not create)
    lines = []
    if not apply:
        if create:
            lines.append("would create <root>/.claude/agents")
        lines.append("would sync %d profiles from main %s: %d to write, %d to remove"
                     % (len(rendered), sha[:12], len(changed), len(stale)))
        return 0, lines
    if create:
        os.mkdir(agents, 0o755)
        st = lstat_or_none(agents)
        if st is None or not stat.S_ISDIR(st.st_mode):
            raise Refuse("<root>/.claude/agents is not a real folder after it was created; nothing more was done")
        lines.append("created <root>/.claude/agents")
    for fn in changed:
        write_atomic(agents, fn, rendered[fn].encode("utf-8"), 0o644)
    for fn in stale:
        os.unlink(os.path.join(agents, fn))
    remaining, _ = plan(agents, rendered, True)
    lines.append("synced %d profiles from main %s: %d written, %d removed; check: %d to write"
                 % (len(rendered), sha[:12], len(changed), len(stale), len(remaining)))
    return 0, lines


# ----- prune-branch-sections ---------------------------------------------------------------------------

def split_lines(data):
    lines, pos = [], 0
    while pos < len(data):
        nl = data.find(b"\n", pos)
        end = len(data) if nl < 0 else nl + 1
        lines.append(data[pos:end])
        pos = end
    return lines


def split_sections(data):
    """[(is header-led, [lines])]: a preamble, then one entry per section. A line that starts with `[` is a
    header unless the line before it ends in a backslash (a continuation)."""
    if b"\r" in data:       # git reads a CR in ways this split does not model: refuse, never guess
        raise Refuse("a carriage return in .git/config; nothing written; run git_guard.py check and route to "
                     "[security]")
    sections, current = [], []
    for line in split_lines(data):
        previous = current[-1] if current else b""
        if line.startswith(b"[") and not previous.endswith(b"\\\n") and not previous.endswith(b"\\"):
            if current:
                sections.append(current)
            current = []
        current.append(line)
    if current:
        sections.append(current)
    return sections


def tolerated_name(section):
    """The branch name when the section is, byte for byte, a header and the one noise line; else None."""
    if len(section) != 2 or section[1] != NOISE_LINE:
        return None
    match = HEADER.fullmatch(section[0])
    return match.group(1).decode("ascii") if match else None


def packed_branches(guard, git):
    path = os.path.join(git, "packed-refs")
    if lstat_or_none(path) is None:
        return set()
    try:
        with guard.open_regular(path) as f:
            lines = f.read().split(b"\n")
    except OSError:
        raise Refuse("packed-refs cannot be read; nothing written")
    names = set()
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[1].startswith(b"refs/heads/"):
            names.add(parts[1][len(b"refs/heads/"):].decode("utf-8", "replace"))
    return names


def action_prune(repo, apply):
    out = locate()
    guard = load_copy(out, "git_guard.py")
    cfg = load_config(out)
    root = workshop_root(cfg)
    if lstat_or_none(os.path.join(out, "git-guard.json")) is None:
        raise Refuse("no guard record; the operator runs git_guard.py record")
    try:
        record = guard.load_record()
    except guard.Refused as e:
        raise Refuse(str(e))
    if repo not in record:
        raise Refuse("%s is not in the guard record" % repo)
    folder = os.path.join(root, repo)
    git = os.path.join(folder, ".git")
    config = os.path.join(git, "config")
    for path, what, want in ((folder, "the repository folder", stat.S_ISDIR), (git, ".git", stat.S_ISDIR),
                             (config, ".git/config", stat.S_ISREG)):
        st = lstat_or_none(path)
        if st is None or not want(st.st_mode):
            raise Refuse("%s of %s is not a real %s" % (what, repo, "file" if want is stat.S_ISREG else "folder"))
    try:
        with guard.open_regular(config) as f:
            mode = stat.S_IMODE(os.fstat(f.fileno()).st_mode)
            data = f.read(MAX_CONFIG + 1)
    except OSError:
        raise Refuse("%s: .git/config cannot be read" % repo)
    if len(data) > MAX_CONFIG:
        raise Refuse("%s: .git/config is too large" % repo)
    packed = packed_branches(guard, git)
    kept, removed = [], 0
    for section in split_sections(data):
        name = tolerated_name(section)
        if name is not None and lstat_or_none(os.path.join(git, "refs", "heads", *name.split("/"))) is None \
                and name not in packed:
            removed += 1
        else:
            kept.extend(section)
    if not removed:
        return 0, ["nothing to prune"]
    new = b"".join(kept)
    old_digest = record[repo].get("config")
    if hashlib.sha256(new).hexdigest() == old_digest:
        update = False
    elif hashlib.sha256(data).hexdigest() == old_digest:
        update = True
    else:
        raise Refuse(CONFIG_DIFFERS)
    masked = '%s %d sections [branch "<card branch>"]; record %s'
    if not apply:
        return 0, [masked % ("would remove", removed,
                             "config digest would be updated" if update else "would stay unchanged")]
    write_atomic(git, "config", new, mode)
    try:
        if update:
            record[repo]["config"] = hashlib.sha256(new).hexdigest()
            record[repo]["names"] = guard.config_names(new)
            guard.write_record(record)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                code = guard.cmd_check([repo])
        except guard.Refused:
            code = 2
    except Exception as e:
        raise AfterWrite(type(e).__name__)
    verdict = "guard check passed" if code == 0 else "guard check failed; route to [security]"
    return 0, [masked % ("removed", removed, "config digest updated" if update else "unchanged"),
               "%s: %s" % (repo, verdict)]


# ----- the two entry points ----------------------------------------------------------------------------

def run(action, repo, apply, request):
    """(exit code, lines each starting `operator_hook: <action>: `). Never raises."""
    try:
        code, lines = action_sync(apply, request) if action == "sync-agents" else action_prune(repo, apply)
    except Refuse as e:
        code, lines = 1, [str(e)]
    except AfterWrite as e:
        code, lines = 1, ["failed (%s) after .git/config was written; run git_guard.py check and route to "
                          "[security]" % e.args[0]]
    except Exception as e:
        code, lines = 1, ["failed (%s); nothing more was done" % type(e).__name__]
    return code, ["operator_hook: %s: %s" % (action, line) for line in lines]


def hook():
    try:
        stream = getattr(sys.stdin, "buffer", None)
        raw = stream.read(MAX_STDIN) if stream is not None else sys.stdin.read(MAX_STDIN)
        data = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict) or data.get("tool_name") != "Bash":
        return 0
    tool_input = data.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return 0
    command = command.strip()
    if command == TRIGGER_SYNC:
        action, repo = "sync-agents", None
    else:
        match = TRIGGER_PRUNE.fullmatch(command)
        if not match:
            return 0
        action, repo = "prune-branch-sections", match.group(1)
    _, lines = run(action, repo, True, False)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                             "additionalContext": "\n".join(lines)}}))
    return 0


def usage():
    print("usage: operator_hook.py request sync-agents | request prune-branch-sections <repo> | --hook",
          file=sys.stderr)
    return 2


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args == ["--hook"]:
        return hook()
    if args == ["request", "sync-agents"]:
        action, repo = "sync-agents", None
    elif len(args) == 3 and args[:2] == ["request", "prune-branch-sections"] and NAME.fullmatch(args[2]):
        action, repo = "prune-branch-sections", args[2]
    else:
        return usage()
    code, lines = run(action, repo, False, True)
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
