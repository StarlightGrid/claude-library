#!/usr/bin/env python3
"""Give every agent process its own Git and GitHub identity (cards 0.13 and 0.18;
specs/0.13-agent-git-env.md, specs/0.18-agent-sandbox.md).

Agents commit and push as the identity in operator/starlight.config.json, without changing or reading
the operator's own Git configuration, SSH configuration, or gh login.

    python3 claude-library/tools/agent_env.py init [--check]            # operator only: write operator/agent-env/
    python3 claude-library/tools/agent_env.py claude-settings [--check] # operator only: sandbox and permissions
    python3 claude-library/tools/agent_env.py exec --agent '[role]' --card <id|none> [--push-gate main|delete] -- <command> [args...]
    python3 claude-library/tools/agent_env.py ssh-agent install|uninstall [--check]   # operator only
    python3 claude-library/tools/agent_env.py ssh-agent start|stop|status             # operator only

init writes the generated files (gitconfig, allowed_signers, hooks/, gh/, manifest.json) to
<paths.operator>/agent-env, copies the public files id_auth.pub, id_signing.pub and known_hosts
there from <paths.secrets>/agent (none in local mode), and copies git_guard.py, the operator's guard
(spec 0.18 section 5.4.1), and operator_hook.py with sync_agents.py, which the operator hook runs
(spec 0.31 section 4.2). It never opens a private key. --check writes
nothing and exits 1 when something would change.

claude-settings renders sandbox_policy.json (next to this file) with the paths from the config and
merges it into <paths.root>/.claude/settings.json: the sandbox object is replaced, permission rules
are added to the existing ones, the managed env keys are set, and attribution and agent teams stay
off (0.13); permissions.disableBypassPermissionsMode is "disable". Everything else is kept. It
refuses (exit 2, nothing written; --check exits 1) a policy that auto-allows Bash without a closed
sandbox or has guard keys that are not booleans, a secrets, home or base folder inside the root or
the root inside one of them, Claude Code older than 2.1.341, and a widening entry in settings.json or
settings.local.json (for example a Bash allow rule, or an Edit rule outside the root). It also installs
the managed PostToolUse hook (the operator hook, spec 0.31 section 4.4) and keeps the operator's other
hooks; it refuses (exit 2) when <out>/operator_hook.py does not match the manifest (run init first). The
{testSockets} entry (<root>/.cache/sock) is left out, with one line, when a fixture socket would not
fit in 103 bytes. The policy's
{repo} entries are repeated for every direct subfolder of the root whose .git is a real folder; a .git
that is a symlink or a file, and a .git or HEAD entry at the root (any letter case) other than the
empty placeholder pair, are refused (spec 0.18 section 5.4.1).

exec runs the command (never through a shell) with the agent environment and returns its exit code.
It never writes and never opens anything under paths.secrets: ssh and git signing use the .pub copies
through the agent-only ssh-agent at <paths.operator>/agent-ssh/agent.sock. Inside the sandbox ssh goes
through the sandbox's proxy: when SRT_SSH_PROXY_COMMAND is set, a fixed ProxyCommand that evaluates
it by name (its value, which holds the proxy login, is never copied); otherwise, when ALL_PROXY is a
local SOCKS5 URL, nc through that proxy. It exits 125 if init was never run, the
generated files are stale ("run agent_env.py init"), the agent socket lacks a key ("run agent_env.py
ssh-agent start"), or the role, card, or config is invalid; like env(1), 126 when the command is
found but cannot be run and 127 when it is not found. init and exec refuse paths that ssh -o cannot
take (a space, %, a quote or a control character).

ssh-agent runs the agent-only ssh-agent that holds the two agent keys with no lifetime, on
<paths.operator>/agent-ssh/agent.sock. install writes the LaunchAgent org.starlightgrid.agent-ssh
(a /bin/sh script that runs only system binaries) and loads it with launchctl; uninstall removes it.
start loads the LaunchAgent when installed, otherwise spawns ssh-agent and ssh-add itself; stop
revokes the keys until the next login or start; status exits 0 when both keys are loaded, else 1.
Keys with a passphrase are refused. --launch-agents-dir and --launchctl are test seams.

exec accepts three git push forms only (spec 0.29 section 6.2), each with global option -C <repo> at most:
push origin <card-branch> (no gate), push origin <card-branch>:main (--push-gate main) and push origin
--delete <card-branch> (--push-gate delete), where <card-branch> is card/<--card value>-<slug>. They are
rewritten to explicit full refspecs; any other push is refused before git runs with exit 125 and
"agent_env: push refused: <reason>". STARLIGHT_PUSH_GATE carries the gate to the generated pre-push hook,
which checks the real refs a second time. claude-settings removes the retired ask rule RETIRED_ASK.

Needs git 2.32 or newer: older git silently ignores GIT_CONFIG_GLOBAL and GIT_CONFIG_COUNT, which
would leak the operator's identity and credential helper, so init and exec refuse it.

Run init and claude-settings again after any change to starlight.config.json or the agent keys.
Run privacy_scan.py outside exec: inside, it would see the agent's identity instead of the operator's.
Exit codes: 0 done; 1 --check found changes; 2 usage, config or file error (exec: 125 instead).
Standard library only. Python 3.9 or newer.
"""
import argparse
import plistlib
import signal
import time
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
LIBRARY = os.path.dirname(HERE)
WORKSPACE = os.path.dirname(LIBRARY)
DEFAULT_CONFIG = os.path.join(WORKSPACE, "operator", "starlight.config.json")
MODES = ("agent", "own", "local")
NOREPLY = "@users.noreply.github.com"
INIT_HINT = "run agent_env.py init"
AGENT_HINT = "run agent_env.py ssh-agent start"
POLICY = os.path.join(HERE, "sandbox_policy.json")
PLACEHOLDERS = ("root", "operator", "base", "secrets", "secretsFile", "home", "agentSocket", "testSockets",
                "repo")
MIN_CLAUDE = (2, 1, 341)
PUBLIC_FILES = ("id_auth.pub", "id_signing.pub", "known_hosts")     # copied from <secrets>/agent by init
LABEL = "org.starlightgrid.agent-ssh"
MAX_SOCKET = 103                    # bytes in a Unix socket path on macOS
GUARD_KEYS = ("enabled", "autoAllowBashIfSandboxed", "allowUnsandboxedCommands", "failIfUnavailable")
LOCAL_PROXY = re.compile(r"socks5h?://(localhost|127\.0\.0\.1):([0-9]{1,5})")
# The sandbox runtime's own SSH proxy (spec 0.18 section 5.4, third amendment): a fixed literal that
# names the variable. Its value holds the proxy credential and never appears in an argument or a file.
SRT_PROXY = "SRT_SSH_PROXY_COMMAND"
SRT_PROXY_COMMAND = ("ProxyCommand=/bin/sh -c 'eval \"${SRT_SSH_PROXY_COMMAND:?not inside the sandbox}\"' "
                     "sh '%h' %p")
GUARD = "git_guard.py"              # copied by init next to the generated files (spec 0.18 5.4.1 part 2)
HOOK_COPY = "operator_hook.py"      # copied by init too (spec 0.31 section 4.2), with the sync code it loads
SYNC_COPY = "sync_agents.py"
COPIED = (GUARD, HOOK_COPY, SYNC_COPY)   # the operator's tools: not part of the agent environment
TEST_SOCKET_ENTRY = "{testSockets}"
FIXTURE_SOCKET_EXTRA = 30           # bytes a fixture socket adds to the test socket folder (spec 0.31 3.1)
ROOT_NAMES = (".git", "head")       # root entry test, compared after str.casefold()
TEAMS = "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"
# Not a credential. With a token variable set, gh never falls back to the operator's keychain login;
# GitHub rejects this value, so gh calls under exec fail instead of acting as the operator.
GH_SENTINEL = "agent-env-no-token"
ATTRIBUTION = {"commit": "", "pr": "", "sessionUrl": False}
ROLE = re.compile(r"\[([a-z0-9][a-z0-9-]*)\]")
CARD = re.compile(r"[A-Z0-9]+\.[0-9]+[a-z]?")
MIN_GIT = (2, 32)
GENERATED = "Generated by claude-library/tools/agent_env.py init. Do not edit: run init again."

# githooks(5) client hooks. Each one chains to the repository's own hook of the same name.
# reference-transaction and post-index-change run often (every ref update, every index write) and cost
# about 20 ms each through _chain; they are kept so a repository's own hook of that name still runs.
HOOKS = (
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit",
    "prepare-commit-msg", "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge",
    "pre-push", "pre-auto-gc", "post-rewrite", "sendemail-validate", "reference-transaction",
    "post-index-change",
)

# Removed from the caller's environment (spec section 5), plus every GIT_CONFIG_KEY_* and _VALUE_*.
# GH_TOKEN is removed here and then set to GH_SENTINEL, so an inherited value never reaches the child.
REMOVED = (
    "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL",
    "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_SYSTEM", "GIT_SSH", "GIT_ASKPASS", "SSH_ASKPASS",
    "SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "GH_HOST",
    "STARLIGHT_HOOK_CHAIN",     # an inherited one would switch off hook chaining
    "STARLIGHT_PUSH_GATE",      # set by exec only (spec 0.29 section 6.3); an inherited one would open the gate
)

# Spec 0.29 section 6.1: the one ask rule claude-settings may remove from an existing settings.json.
RETIRED_ASK = "Bash(*agent_env.py exec * push*)"
PUSH_GATES = ("main", "delete")

CHAIN = r"""#!/bin/sh
# %(generated)s
# Runs the repository's own hook of the same name first, then (for commit-msg) the agent trailer check.
OUT=%(out)s
name=$1
shift

# pre-push reads its update lines from stdin, which can be read once: buffer it for the repository's
# hook and for the push check (spec 0.29 section 6.3).
tmp=
if [ "$name" = pre-push ]; then
    tmp=$(mktemp "${TMPDIR:-/tmp}/agent-env-pre-push.XXXXXX") || {
        echo "agent_env: push refused (hook): cannot buffer the update lines" >&2
        exit 1
    }
    trap 'rm -f "$tmp"' EXIT
    cat > "$tmp"
fi

if [ -z "${STARLIGHT_HOOK_CHAIN:-}" ]; then
    dir=$(git config --local --type=path core.hooksPath 2>/dev/null) || dir=
    if [ -z "$dir" ]; then
        common=$(git rev-parse --git-common-dir 2>/dev/null) && dir=$common/hooks
    fi
    if [ -n "$dir" ] && [ -f "$dir/$name" ] && [ -x "$dir/$name" ]; then
        real=$(cd -P "$dir" 2>/dev/null && pwd)
        own=$(cd -P "$OUT/hooks" 2>/dev/null && pwd)
        if [ "$real" != "$own" ]; then
            if [ -n "$tmp" ]; then
                STARLIGHT_HOOK_CHAIN=1 "$dir/$name" "$@" < "$tmp" || exit $?
            else
                STARLIGHT_HOOK_CHAIN=1 "$dir/$name" "$@" || exit $?
            fi
        fi
    fi
fi

if [ "$name" = pre-push ]; then
    gate=${STARLIGHT_PUSH_GATE:-}
    card=${STARLIGHT_CARD:-none}
    refuse() {
        echo "agent_env: push refused (hook): $*" >&2
        exit 1
    }
    while read -r local_ref local_sha remote_ref remote_sha; do
        [ -n "$remote_ref" ] || continue
        case $local_sha in *[!0]*) deleting= ;; *) deleting=1 ;; esac
        own=
        if [ "$card" != none ]; then
            case $remote_ref in "refs/heads/card/$card-"?*) own=1 ;; esac
        fi
        if [ "$remote_ref" = refs/heads/main ]; then
            [ "$gate" = main ] || refuse "main needs --push-gate main"
            [ -z "$deleting" ] || refuse "main is never deleted"
            git merge-base --is-ancestor "$remote_sha" "$local_sha" < /dev/null 2>/dev/null \
                || refuse "main moves only by fast-forward"
        elif [ -n "$deleting" ]; then
            [ "$gate" = delete ] || refuse "a deletion needs --push-gate delete"
            [ -n "$own" ] || refuse "only this card's branches are deleted: $remote_ref"
        else
            [ -z "$gate" ] || refuse "--push-gate $gate allows no other update: $remote_ref"
            [ -n "$own" ] || refuse "only this card's branches are pushed: $remote_ref"
        fi
    done < "$tmp"
    exit 0
fi

[ "$name" = commit-msg ] || exit 0

fail() {
    echo "agent_env commit-msg: $*" >&2
    exit 1
}

if [ -z "${STARLIGHT_AGENT:-}" ]; then
    fail "no agent role. Commit through: python3 claude-library/tools/agent_env.py exec --agent '[role]' --card <id|none> -- git commit ..."
fi

case $1 in
    /*) msg=$1 ;;
    *) msg=$(pwd)/$1 ;;
esac

# Empty or only comment lines (above any scissors line): reject, so no trailer-only commit is made.
sed -e '/^# -* >8 -*$/,$d' "$msg" | grep -v '^#' | grep -q '[^[:space:]]' || fail "the commit message is empty"

# The whole file as given: git commit -F keeps comment lines and anything below a scissors line.
if grep -Eiq 'co-authored-by:.*(claude|anthropic)|claude-session|generated with \[?claude' "$msg"; then
    fail "AI attribution is not allowed in commit messages (Charter 2.11.7)"
fi

# git interpret-trailers with no repository, global, system or command-line configuration.
trailers() {
    (
        unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_CONFIG_PARAMETERS
        GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_COUNT=0
        export GIT_CONFIG_GLOBAL GIT_CONFIG_NOSYSTEM GIT_CONFIG_COUNT
        cd "$OUT" || exit 1
        git interpret-trailers "$@"
    )
}

lower() {
    printf '%%s' "$1" | tr '[:upper:]' '[:lower:]'
}

parsed=$(trailers --parse < "$msg") || fail "git interpret-trailers failed"

# has KEY VALUE: 0 when KEY: VALUE is present, 1 when KEY is absent; rejects KEY with another value.
has() {
    want_key=$(lower "$1")
    found=1
    while IFS= read -r line; do
        case $line in *:*) ;; *) continue ;; esac
        [ "$(lower "${line%%%%:*}")" = "$want_key" ] || continue
        value=$(printf '%%s' "${line#*:}" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')
        [ "$value" = "$2" ] || fail "trailer '$1: $value' does not match '$1: $2' from agent_env.py exec"
        found=0
    done <<EOF
$parsed
EOF
    return $found
}

add_card=
if [ "${STARLIGHT_CARD:-none}" != none ]; then
    has Card "$STARLIGHT_CARD" || add_card=1
fi
add_agent=
has Agent "$STARLIGHT_AGENT" || add_agent=1

if [ -n "$add_card" ]; then
    trailers --in-place --trailer "Card: $STARLIGHT_CARD" "$msg" || fail "could not add the Card trailer"
fi
if [ -n "$add_agent" ]; then
    trailers --in-place --trailer "Agent: $STARLIGHT_AGENT" "$msg" || fail "could not add the Agent trailer"
fi
exit 0
"""

HOOK = """#!/bin/sh
# %(generated)s
exec %(chain)s %(name)s "$@"
"""


class ToolError(Exception):
    """A usage or config error: exit 2 (exec: 125)."""


class Stale(Exception):
    """exec: the generated files are missing or out of date."""


class StaleVersion(Stale):
    """exec: a generated file matches the manifest but not this agent_env.py. The message already
    names the way out, so exec adds no hint."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def info(msg):
    print("agent_env: %s" % msg, file=sys.stderr)


# ----- config ----------------------------------------------------------------

def text_value(cfg, section, key, required=True):
    v = (cfg.get(section) or {}).get(key) if isinstance(cfg.get(section), dict) else None
    if v is None and not required:
        return ""
    if not isinstance(v, str) or not v.strip():
        raise ToolError("%s.%s is missing or empty in the config" % (section, key))
    if any(ord(c) < 32 for c in v):
        raise ToolError("%s.%s contains a control character" % (section, key))
    return v


def load_config(path, out):
    """The values the tool uses from the config, validated. Never guesses."""
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except OSError as e:
        raise ToolError("cannot read config %s (%s)" % (path, e.strerror))
    except ValueError as e:
        raise ToolError("config %s is not valid JSON (%s)" % (path, e))
    if not isinstance(cfg, dict):
        raise ToolError("config %s is not a JSON object" % path)
    mode = cfg.get("githubMode")
    if mode not in MODES:
        raise ToolError("githubMode must be one of %s" % ", ".join(MODES))
    c = {
        "githubMode": mode,
        "authorName": text_value(cfg, "git", "authorName"),
        "authorEmail": text_value(cfg, "git", "authorEmail"),
        "root": os.path.abspath(text_value(cfg, "paths", "root")),
        "operator": os.path.abspath(text_value(cfg, "paths", "operator")),
        "secrets": text_value(cfg, "paths", "secrets", required=mode != "local"),
    }
    if c["secrets"]:
        c["secrets"] = os.path.abspath(c["secrets"])
    if mode == "agent" and not c["authorEmail"].endswith(NOREPLY):
        raise ToolError("in githubMode agent, git.authorEmail must end in %s (Charter 6.4.3 a)" % NOREPLY)
    c["out"] = os.path.abspath(out or os.path.join(c["operator"], "agent-env"))
    c["socket"] = os.path.join(c["operator"], "agent-ssh", "agent.sock")
    c["raw"] = cfg
    return c


def bad_path_chars(path):
    return any(ch in " %'\"" or ord(ch) < 32 or ord(ch) == 127 for ch in path)


def check_ssh_paths(c):
    """ssh splits -o values on whitespace and expands % tokens (spec 0.18 section 5.1, amendment).
    Names the path by its key, never its value."""
    if not signing(c):
        return
    for key, path in (("paths.operator", c["socket"]), ("<out>", c["out"])):
        if bad_path_chars(path):
            raise ToolError("path contains a space or %%, which ssh -o cannot take: %s "
                            "(also no quote or control character)" % key)


def inputs_digest(c):
    keys = ("githubMode", "authorName", "authorEmail", "root", "operator", "secrets", "out")
    return sha256(json.dumps({k: c[k] for k in keys}, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def signing(c):
    return c["githubMode"] != "local"


def agent_key(c, name):
    """A path under paths.secrets. Only init reads it, and only for the public files."""
    return os.path.join(c["secrets"], "agent", name)


def public_copy(c, name):
    return os.path.join(c["out"], name)


# ----- generated files ---------------------------------------------------------

def ini_value(v):
    if v == "":
        return ""
    if v != v.strip() or any(ch in v for ch in '"\\#;'):
        return '"%s"' % v.replace("\\", "\\\\").replace('"', '\\"')
    return v


def gitconfig(c):
    out = c["out"]
    sign = signing(c)
    rows = ["# " + GENERATED, "[user]", ("name", c["authorName"]), ("email", c["authorEmail"])]
    if sign:
        rows += [("signingKey", public_copy(c, "id_signing.pub")),
                 "[gpg]", ("format", "ssh"),
                 '[gpg "ssh"]', ("program", "ssh-keygen"), ("allowedSignersFile", os.path.join(out, "allowed_signers"))]
    rows += ["[commit]"]
    if sign:
        rows += [("gpgSign", "true")]
    rows += [("template", os.path.join(c["root"], "claude-library", ".gitmessage"))]
    if sign:
        rows += ["[tag]", ("gpgSign", "true")]
    rows += ["[credential]", ("helper", ""),
             "[core]", ("hooksPath", os.path.join(out, "hooks")), ("excludesFile", "/dev/null"),
             ("attributesFile", "/dev/null"),
             "[init]", ("defaultBranch", "main")]
    lines = []
    for r in rows:
        if isinstance(r, tuple):
            lines.append(("    %s = %s" % (r[0], ini_value(r[1]))).rstrip())
        else:
            lines.append(r)
    return "\n".join(lines) + "\n"


def public_files(c):
    """The only place init opens anything under paths.secrets: the three public files (spec 0.18
    section 5.1). Never a private key. Returns name -> bytes."""
    files = {}
    for name in PUBLIC_FILES:
        path = agent_key(c, name)
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise ToolError("cannot read the public file %s (%s)" % (path, e.strerror))
        try:
            text = data.decode("utf-8")
        except ValueError:
            raise ToolError("%s is not text" % path)
        if "PRIVATE KEY" in text:
            raise ToolError("%s holds a private key; nothing copied" % path)
        if name.endswith(".pub"):
            parts = text.split("\n", 1)[0].split()
            if len(parts) < 2 or not re.fullmatch(r"[A-Za-z0-9@.+-]+", parts[0]) \
                    or not re.fullmatch(r"[A-Za-z0-9+/=]+", parts[1]):
                raise ToolError("%s is not an OpenSSH public key" % path)
        files[name] = data
    return files


def tool_copy(name):
    """The bytes of a tool next to this file, which init copies to <out> for the operator to run
    (git_guard.py: spec 0.18 section 5.4.1 part 2; operator_hook.py and sync_agents.py: spec 0.31 4.2)."""
    try:
        with open(os.path.join(HERE, name), "rb") as f:
            return f.read()
    except OSError as e:
        raise ToolError("cannot read %s next to agent_env.py (%s)" % (name, e.strerror))


def guard_copy():
    return tool_copy(GUARD)


def allowed_signers(c, signing_pub):
    """From the public signing key (CEO decision 1)."""
    parts = signing_pub.decode("utf-8").split("\n", 1)[0].split()
    return '%s namespaces="git" %s %s\n' % (c["authorEmail"], parts[0], parts[1])


def static_files(c):
    """Relative path -> content for every generated file that does not come from the secrets folder."""
    hooks = os.path.join(c["out"], "hooks")
    files = {"gitconfig": gitconfig(c),
             "hooks/_chain": CHAIN % {"generated": GENERATED, "out": shlex.quote(c["out"])}}
    for name in HOOKS:
        files["hooks/" + name] = HOOK % {"generated": GENERATED, "name": name,
                                         "chain": shlex.quote(os.path.join(hooks, "_chain"))}
    return files


def expected_names(c):
    names = set(static_files(c))
    if signing(c):
        names.add("allowed_signers")
        names.update(PUBLIC_FILES)
    return names


def mode_of(rel):
    return 0o755 if rel.startswith("hooks/") else 0o644


def as_bytes(content):
    return content if isinstance(content, bytes) else content.encode("utf-8")


def manifest_text(c, files):
    data = {"schema": 1, "inputs": inputs_digest(c),
            "files": {rel: sha256(as_bytes(content)) for rel, content in sorted(files.items())},
            "modes": {rel: "%04o" % mode_of(rel) for rel in sorted(files)}}
    return json.dumps(data, indent=2, sort_keys=True) + "\n"


# ----- the agent environment -----------------------------------------------------

def pins(c):
    out, name, email = c["out"], c["authorName"], c["authorEmail"]
    p = [("user.name", name), ("user.email", email), ("author.name", name), ("author.email", email),
         ("committer.name", name), ("committer.email", email), ("credential.helper", ""),
         ("core.hooksPath", os.path.join(out, "hooks"))]
    if signing(c):
        p += [("gpg.format", "ssh"), ("gpg.ssh.program", "ssh-keygen"),
              ("user.signingKey", public_copy(c, "id_signing.pub")),
              ("gpg.ssh.allowedSignersFile", os.path.join(out, "allowed_signers")),
              ("commit.gpgSign", "true"), ("tag.gpgSign", "true")]
    return p


def local_proxy(base):
    """host:port of the sandbox's SOCKS5 proxy, when ALL_PROXY (or all_proxy) is a local socks5 URL.
    Any other value is ignored and never reaches a command line (spec 0.18 section 5.4)."""
    value = base.get("ALL_PROXY") or base.get("all_proxy") or ""
    m = LOCAL_PROXY.fullmatch(value)
    if not m or not 0 < int(m.group(2)) < 65536:
        return None
    return "%s:%s" % (m.group(1), m.group(2))


def ssh_command(c, base):
    if not signing(c):
        return "false"
    argv = ["ssh", "-F", "/dev/null", "-i", public_copy(c, "id_auth.pub"),
            "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=" + c["socket"],
            "-o", "UserKnownHostsFile=" + public_copy(c, "known_hosts"),
            "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes"]
    if (base.get(SRT_PROXY) or "").strip():
        argv += ["-o", SRT_PROXY_COMMAND]           # the variable by name; its value stays in the env
    else:
        proxy = local_proxy(base)
        if proxy:
            argv += ["-o", "ProxyCommand=/usr/bin/nc -X 5 -x %s %%h %%p" % proxy]
    return " ".join(shlex.quote(a) for a in argv)


def agent_environ(c, base, agent, card, gate=""):
    env = {k: v for k, v in base.items()
           if k not in REMOVED and not re.match(r"GIT_CONFIG_(KEY|VALUE)_", k)}
    p = pins(c)
    env["GIT_CONFIG_COUNT"] = str(len(p))
    for i, (k, v) in enumerate(p):
        env["GIT_CONFIG_KEY_%d" % i] = k
        env["GIT_CONFIG_VALUE_%d" % i] = v
    env.update({
        "GIT_CONFIG_GLOBAL": os.path.join(c["out"], "gitconfig"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_SSH_COMMAND": ssh_command(c, base),
        "GIT_TERMINAL_PROMPT": "0",
        "GH_CONFIG_DIR": os.path.join(c["out"], "gh"),
        "GH_PROMPT_DISABLED": "1",
        "GH_NO_UPDATE_NOTIFIER": "1",
        "GH_TOKEN": GH_SENTINEL,
        TEAMS: "0",
        "STARLIGHT_AGENT": agent,
        "STARLIGHT_CARD": card,
        "STARLIGHT_PUSH_GATE": gate,
    })
    if signing(c):
        env["SSH_AUTH_SOCK"] = c["socket"]       # the agent-only ssh-agent, never the operator's
    return env


def plain_git_environ():
    """For the tool's own git calls: no operator, repository-independent, or inherited configuration."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in REMOVED}
    env.update({"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})
    return env


def check_git_version():
    try:
        r = subprocess.run(["git", "--version"], env=plain_git_environ(), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True)
    except OSError as e:
        raise ToolError("cannot run git (%s); git %d.%d or newer is needed" % ((e.strerror,) + MIN_GIT))
    m = re.search(r"(\d+)\.(\d+)", r.stdout)
    if r.returncode != 0 or not m:
        raise ToolError("cannot read the git version; git %d.%d or newer is needed" % MIN_GIT)
    if (int(m.group(1)), int(m.group(2))) < MIN_GIT:
        raise ToolError("git %s is too old: git %d.%d or newer is needed (older git ignores GIT_CONFIG_GLOBAL)"
                        % ((m.group(0),) + MIN_GIT))


def inside_work_tree(path, env):
    probe = path
    while not os.path.isdir(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return False
        probe = parent
    try:
        r = subprocess.run(["git", "-C", probe, "rev-parse", "--is-inside-work-tree"], env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except OSError as e:
        raise ToolError("cannot run git (%s)" % e.strerror)
    return r.returncode == 0 and r.stdout.strip() == "true"


# ----- init --------------------------------------------------------------------

def write_atomic(path, data, mode):
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def file_matches(path, data, mode):
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    with open(path, "rb") as f:
        if f.read() != data:
            return False
    return (os.stat(path).st_mode & 0o7777) == mode


def cmd_init(args):
    c = load_config(args.config, args.out)
    check_ssh_paths(c)
    check_git_version()
    env = agent_environ(c, plain_git_environ(), "[init]", "none")
    env["GIT_CONFIG_GLOBAL"] = "/dev/null"       # the generated gitconfig may not exist yet
    if inside_work_tree(c["out"], env):
        raise ToolError("--out %s is inside a git work tree; choose a folder outside every repository" % c["out"])
    if os.path.lexists(c["out"]) and not os.path.isdir(c["out"]):
        raise ToolError("--out %s exists and is not a folder" % c["out"])
    for rel in ("", "hooks", "gh"):
        if os.path.islink(os.path.join(c["out"], rel).rstrip(os.sep)):
            raise ToolError("%s is a symlink; nothing written (remove it and run init again)"
                            % os.path.join(c["out"], rel).rstrip(os.sep))

    files = static_files(c)
    for name in COPIED:
        files[name] = tool_copy(name)
    if signing(c):
        files.update(public_files(c))
        files["allowed_signers"] = allowed_signers(c, files["id_signing.pub"])
    files["manifest.json"] = manifest_text(c, files)

    changes = []
    dirs = [("", 0o755), ("hooks", 0o755), ("gh", 0o700)]
    for rel, mode in dirs:
        path = os.path.join(c["out"], rel)
        if not os.path.isdir(path) or os.path.islink(path):
            changes.append(("mkdir", rel or ".", path, mode))
        elif (os.stat(path).st_mode & 0o7777) != mode:
            changes.append(("chmod", rel or ".", path, mode))
    for rel in sorted(files, key=lambda r: (r == "manifest.json", r)):
        path = os.path.join(c["out"], rel)
        data, mode = as_bytes(files[rel]), mode_of(rel)
        if not file_matches(path, data, mode):
            changes.append(("write", rel, path, (data, mode)))
    gh = os.path.join(c["out"], "gh")
    if os.path.isdir(gh) and os.listdir(gh):
        info("note: %s is not empty, so gh may be logged in for agents" % gh)

    if args.check:
        for kind, rel, _, _ in changes:
            print("would %s %s" % (kind, rel))
        print("agent_env init: %s" % ("%d change(s) needed" % len(changes) if changes else "up to date"))
        return 1 if changes else 0

    for kind, rel, path, arg in changes:
        if kind == "mkdir":
            os.makedirs(path, exist_ok=True)
            os.chmod(path, arg)
        elif kind == "chmod":
            os.chmod(path, arg)
        else:
            write_atomic(path, arg[0], arg[1])
        print("%s %s" % ({"mkdir": "created", "chmod": "fixed mode of", "write": "wrote"}[kind], rel))
    print("agent_env init: %s in %s" % ("updated" if changes else "up to date", c["out"]))
    return 0


# ----- exec --------------------------------------------------------------------

def check_role(c, agent):
    m = ROLE.fullmatch(agent)
    if not m:
        raise ToolError("--agent must look like [role], not %r" % agent)
    if not os.path.isfile(os.path.join(c["root"], "claude-library", "agents", m.group(1) + ".md")):
        raise ToolError("unknown role %s: no claude-library/agents/%s.md under paths.root" % (agent, m.group(1)))


def check_card(card):
    if card != "none" and not CARD.fullmatch(card):
        raise ToolError("--card must look like 0.13, T.1 or I.3, or be none; not %r" % card)


def check_fresh(c):
    """Compares the generated files with manifest.json. Opens nothing under paths.secrets."""
    try:
        with open(os.path.join(c["out"], "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError):
        raise Stale("manifest.json is missing or unreadable")
    if not isinstance(m, dict) or m.get("schema") != 1 or not isinstance(m.get("files"), dict):
        raise Stale("manifest.json has an unknown shape")
    if m.get("inputs") != inputs_digest(c):
        raise Stale("the config changed since init")
    # The copied tools are the operator's, not part of the agent environment: exec checks each against
    # the manifest when listed, and a manifest from before they existed is still accepted.
    if set(m["files"]) - set(COPIED) != expected_names(c) or not isinstance(m.get("modes"), dict) \
            or set(m["modes"]) != set(m["files"]):
        raise Stale("manifest.json does not list exactly the generated files")
    expected = static_files(c)
    for rel, digest in m["files"].items():
        try:
            with open(os.path.join(c["out"], rel), "rb") as f:
                actual = sha256(f.read())
        except OSError:
            raise Stale("%s is missing" % rel)
        if actual != digest:
            raise Stale("%s changed since init" % rel)
        mode = "%04o" % (os.stat(os.path.join(c["out"], rel)).st_mode & 0o7777)
        if mode != m["modes"][rel] or mode != "%04o" % mode_of(rel):
            raise Stale("the mode of %s changed since init" % rel)
        if rel in expected and actual != sha256(expected[rel].encode("utf-8")):
            raise StaleVersion(
                "%s does not match this agent_env.py: claude-library is checked out at a different version "
                "than init ran from (for example a stale main after a merge), or init was not rerun after a "
                "tools change; the operator runs agent_env.py init, or brings claude-library back to the "
                "version init ran from (git -C claude-library merge --ff-only origin/main when main is "
                "behind)" % rel)


def fingerprints(argv, env):
    """The SHA256 fingerprints that ssh-keygen -l or ssh-add -l prints; None when the call fails."""
    try:
        r = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return {f.split()[1] for f in r.stdout.splitlines() if len(f.split()) > 1}


def agent_alive(c):
    """True when the agent-only ssh-agent answers on its socket with both agent keys loaded. Reads
    only the .pub copies in <out>; init already checked them against the manifest."""
    env = plain_git_environ()
    want = set()
    for name in ("id_auth.pub", "id_signing.pub"):
        fp = fingerprints(["ssh-keygen", "-l", "-f", public_copy(c, name)], env)
        if not fp:
            return False
        want |= fp
    env["SSH_AUTH_SOCK"] = c["socket"]
    loaded = fingerprints(["ssh-add", "-l"], env)
    return loaded is not None and want <= loaded


class PushRefused(Exception):
    """exec: a push form the grammar (spec 0.29 section 6.2) does not accept."""


def local_branch_exists(repo, branch):
    cmd = ["git"] + (["-C", repo] if repo is not None else []) + \
          ["rev-parse", "--verify", "--quiet", "refs/heads/" + branch]
    try:
        r = subprocess.run(cmd, env=plain_git_environ(), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def push_plan(command, gate, card):
    """Spec 0.29 section 6.2. Returns the argv to run (a push rewritten to explicit full refspecs, any
    other command unchanged); raises PushRefused for everything else that pushes."""
    if gate is not None and gate not in PUSH_GATES:
        raise PushRefused("--push-gate must be main or delete, not %r" % gate)
    if os.path.basename(command[0]) != "git":
        if gate is not None:
            raise PushRefused("--push-gate only applies to a git push")
        if any("push" in a for a in command):
            raise PushRefused("a command that is not git has push in an argument; run git directly")
        return command
    args = command[1:]
    repo = None
    if args[:1] == ["-C"] and len(args) >= 2:
        repo, args = args[1], args[2:]
    # Any other global option (-c alias.x=push, --git-dir, ...) could hide a push or switch its hooks off.
    if args[:1] and args[0].startswith("-") and args[0] not in ("--version", "--help", "-h"):
        raise PushRefused("only -C <repo> may come before the git subcommand")
    if args[:1] in (["send-pack"], ["http-push"]):
        raise PushRefused("git %s is a push transport; use git push" % args[0])
    if args[:1] != ["push"]:
        if gate is not None:
            raise PushRefused("--push-gate only applies to a git push")
        return command
    head = command[:len(command) - len(args)]
    rest = args[1:]
    if len(rest) not in (2, 3) or rest[0] != "origin":
        raise PushRefused("use: push origin <card-branch>, push origin <card-branch>:main, "
                          "or push origin --delete <card-branch>")
    card_branch = re.compile(r"card/%s-[a-z0-9][a-z0-9-]*" % re.escape(card)) if card != "none" else None

    def branch(name):
        if card_branch is None or not card_branch.fullmatch(name):
            raise PushRefused("%r is not a branch of card %s (card/<card>-<slug>)" % (name, card))
        return name

    if len(rest) == 3:
        if rest[1] != "--delete":
            raise PushRefused("no option or second refspec is accepted: %s" % rest[1])
        b = branch(rest[2])
        if gate != "delete":
            raise PushRefused("deleting a branch needs --push-gate delete")
        return head + ["push", "origin", "--delete", "refs/heads/" + b]
    spec = rest[1]
    if spec.startswith("-"):
        raise PushRefused("no option is accepted: %s" % spec)
    if ":" in spec:
        src, dst = spec.split(":", 1)
        if dst != "main":
            raise PushRefused("the only refspec with a destination is <card-branch>:main")
        b = branch(src)
        if gate != "main":
            raise PushRefused("a push to main needs --push-gate main")
        refs = "refs/heads/%s:refs/heads/main" % b
    else:
        b = branch(spec)
        if gate is not None:
            raise PushRefused("--push-gate %s does not apply to a plain card-branch push" % gate)
        refs = "refs/heads/%s:refs/heads/%s" % (b, b)
    if not local_branch_exists(repo, b):
        raise PushRefused("the local branch %s does not exist" % b)
    return head + ["push", "origin", refs]


def switch_main_refused(command):
    """Spec 0.31 section 5.2. True for `git [-C <repo>] switch|checkout [-q|--quiet] main` while
    refs/heads/main is a strict ancestor of HEAD. A safety net, not a boundary."""
    if not command or os.path.basename(command[0]) != "git":
        return False
    args = command[1:]
    repo = None
    if args[:1] == ["-C"] and len(args) >= 2:
        repo, args = args[1], args[2:]
    if args[:1] not in (["switch"], ["checkout"]):
        return False
    rest = [a for a in args[1:] if a not in ("-q", "--quiet")]
    if rest != ["main"]:
        return False
    base = ["git"] + (["-C", repo] if repo is not None else [])
    env = plain_git_environ()

    def run(*extra):
        try:
            return subprocess.run(base + list(extra), env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None

    main = run("rev-parse", "--verify", "--quiet", "refs/heads/main")
    head = run("rev-parse", "--verify", "--quiet", "HEAD")
    if not main or not head or main.returncode != 0 or head.returncode != 0:
        return False
    if main.stdout.strip() == head.stdout.strip():
        return False
    anc = run("merge-base", "--is-ancestor", "refs/heads/main", "HEAD")
    return anc is not None and anc.returncode == 0


def cmd_exec(args, command):
    if not command:
        raise ToolError("exec needs a command after --")
    c = load_config(args.config, args.out)
    check_ssh_paths(c)
    check_role(c, args.agent)
    check_card(args.card)
    check_git_version()
    try:
        command = push_plan(command, args.push_gate, args.card)
    except PushRefused as e:
        info("push refused: %s" % e)
        return 125
    behind = switch_main_refused(command)
    if behind:
        info("switch refused: local main is behind this branch; if the card is merged, run "
             "fetch origin main:main first (PLAYBOOK 6); if not, stay on the branch or use "
             "switch -c <new> main")
        return 125
    try:
        check_fresh(c)
    except StaleVersion as e:
        info(str(e))
        return 125
    except Stale as e:
        info("%s; %s" % (e, INIT_HINT))
        return 125
    if signing(c) and not agent_alive(c):
        info("the agent ssh-agent at <operator>/agent-ssh/agent.sock is not running or lacks a key; %s"
             % AGENT_HINT)
        return 125
    env = agent_environ(c, os.environ, args.agent, args.card, args.push_gate or "")
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execvpe(command[0], command, env)     # no shell: the arguments reach the command as given
    except OSError as e:
        info("cannot run %s (%s)" % (command[0], e.strerror))
        return 127 if isinstance(e, FileNotFoundError) else 126     # as env(1)


# ----- claude-settings ---------------------------------------------------------

def read_json(path):
    with open(path, "rb") as f:
        raw = f.read()
    try:
        return raw, json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise ToolError("%s is not valid JSON (%s); left untouched" % (path, e))


def placeholder_values(c):
    """The values for the policy placeholders (spec 0.18 section 5.2), all absolute paths."""
    values = {"root": c["root"], "operator": c["operator"], "agentSocket": c["socket"],
              "testSockets": os.path.join(c["root"], ".cache", "sock")}
    for key in ("base", "home", "secrets", "secretsFile"):
        values[key] = os.path.abspath(text_value(c["raw"], "paths", key))
    return values


def inside(path, root):
    for p, r in ((os.path.abspath(path), os.path.abspath(root)), (os.path.realpath(path), os.path.realpath(root))):
        if p == r or p.startswith(r.rstrip(os.sep) + os.sep):
            return True
    return False


def load_policy(path):
    """sandbox_policy.json, checked. It never relaxes the sandbox while auto-allowing Bash."""
    try:
        with open(path, encoding="utf-8") as f:
            policy = json.load(f)
    except OSError as e:
        raise ToolError("cannot read the policy %s (%s)" % (path, e.strerror))
    except ValueError as e:
        raise ToolError("the policy %s is not valid JSON (%s)" % (path, e))
    if not isinstance(policy, dict) or not all(isinstance(policy.get(k), dict)
                                               for k in ("sandbox", "permissions", "env")):
        raise ToolError("the policy %s needs sandbox, permissions and env objects" % path)
    for k, v in policy["permissions"].items():
        if k in ("allow", "deny", "ask") and not (isinstance(v, list) and all(isinstance(r, str) for r in v)):
            raise ToolError("the policy's permissions.%s is not a list of rules" % k)
    if not all(isinstance(v, str) for v in policy["env"].values()):
        raise ToolError("the policy's env values must be strings")
    hooks = policy.get("hooks", {})
    if not isinstance(hooks, dict) or not all(
            isinstance(gs, list) and all(isinstance(g, dict) and isinstance(g.get("hooks"), list) and g["hooks"]
                                         and isinstance(g["hooks"][0], dict)
                                         and isinstance(g["hooks"][0].get("command"), str) for g in gs)
            for gs in hooks.values()):
        raise ToolError("the policy's hooks must map each event to groups whose first hook has a command")
    sb = policy["sandbox"]
    for k in GUARD_KEYS:
        if k in sb and not isinstance(sb[k], bool):
            raise ToolError("the policy's sandbox.%s must be true or false" % k)
    if "excludedCommands" in sb and not (isinstance(sb["excludedCommands"], list)
                                         and all(isinstance(x, str) for x in sb["excludedCommands"])):
        raise ToolError("the policy's sandbox.excludedCommands must be a list")
    if sb.get("autoAllowBashIfSandboxed") is True and (
            sb.get("allowUnsandboxedCommands") is not False or sb.get("failIfUnavailable") is not True
            or sb.get("excludedCommands", []) != []):
        raise ToolError("the policy auto-allows Bash but lets commands run outside the sandbox "
                        "(needs allowUnsandboxedCommands false, failIfUnavailable true, excludedCommands empty)")
    return policy


PLACEHOLDER = re.compile(r"(//)?\{([^{}]*)\}")


def render(value, values, repos=(), repo=None):
    """Replaces each {name} in every string value; //{name} becomes // and the path without its
    leading slash (a permission rule's absolute path). The {repo} entries of a list are repeated once
    per repository, all of them for the first repository, then for the next (spec 0.18 5.4.1 part 1),
    at the place of the first one. The repository name goes in last and is never parsed, so a folder
    named like a placeholder stays literal. Unknown or malformed placeholders: exit 2."""
    if isinstance(value, dict):
        return {k: render(v, values, repos) for k, v in value.items()}
    if isinstance(value, list):
        out, per_repo, at = [], [], None
        for v in value:
            if isinstance(v, str) and "{repo}" in v:
                if at is None:
                    at = len(out)
                per_repo.append(v)
            else:
                out.append(render(v, values, repos))
        if per_repo:
            out[at:at] = [render(v, values, repo=r) for r in repos for v in per_repo]
        return out
    if not isinstance(value, str):
        return value
    if "{" in PLACEHOLDER.sub("", value) or "}" in PLACEHOLDER.sub("", value):
        raise ToolError("the policy value %r has an unresolved placeholder" % value)

    def sub(m):
        if m.group(2) == "repo" and repo is not None:
            v = repo
        elif m.group(2) not in values:
            raise ToolError("unknown placeholder {%s} in the policy" % m.group(2))
        else:
            v = values[m.group(2)]
        return "//" + v.lstrip("/") if m.group(1) else v
    return PLACEHOLDER.sub(sub, value)


def root_entry(root):
    """The root entry test (spec 0.18 5.4.1 part 1, the same as git_guard.py's): None when <root> holds
    no .git or HEAD entry, or exactly the empty placeholder pair (an empty real .git folder and an empty
    regular HEAD file, both listed under exactly those names); otherwise a reason naming the entry, never
    a path. lstat finds any type, a dangling symlink included; the listing scan, after casefold, finds
    the names in another letter case on a case-sensitive volume."""
    try:
        names = os.listdir(root)
        found = {}
        for n in (".git", "HEAD"):
            try:
                found[n] = os.lstat(os.path.join(root, n))
            except FileNotFoundError:
                found[n] = None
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
    """Every direct subfolder of root whose .git is a real folder, sorted, as absolute paths. A .git
    that is a symlink or a file may be planted: exit 2 (spec 0.18 5.4.1 part 1)."""
    repos = []
    for name in sorted(os.listdir(root)):
        folder = os.path.join(root, name)
        try:
            if not stat.S_ISDIR(os.lstat(folder).st_mode):
                continue
            git = os.lstat(os.path.join(folder, ".git"))
        except FileNotFoundError:
            continue
        except OSError as e:
            raise ToolError("%s: cannot check .git (%s); nothing written" % (name, type(e).__name__))
        if not stat.S_ISDIR(git.st_mode):
            raise ToolError("%s: .git is not a folder; it may be planted; nothing written" % name)
        repos.append(folder)
    return repos


def check_claude_version():
    """Refuses Claude Code older than MIN_CLAUDE (the sandbox keys need it). Absent: warn only."""
    need = ".".join(str(n) for n in MIN_CLAUDE)
    claude = shutil.which("claude")
    if not claude:
        info("warning: claude is not on PATH, so its version is not checked (%s or newer is needed)" % need)
        return
    try:
        r = subprocess.run([claude, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        raise ToolError("cannot run claude --version; Claude Code %s or newer is needed" % need)
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", r.stdout)
    if r.returncode != 0 or not m:
        raise ToolError("cannot read the Claude Code version; %s or newer is needed" % need)
    if tuple(int(n) for n in m.groups()) < MIN_CLAUDE:
        raise ToolError("Claude Code %s is too old: %s or newer is needed for the sandbox settings"
                        % (m.group(0), need))


def same(a, b):
    """Equal as JSON (so 1 and true differ)."""
    return json.dumps(a) == json.dumps(b)


def merged(data, policy):
    """Returns (new data, changed). Raises ToolError on a conflict. `policy` is rendered."""
    if not isinstance(data, dict):
        raise ToolError("settings.json is not a JSON object; left untouched")
    changed = False
    att = data.get("attribution")
    if "attribution" not in data:
        data["attribution"] = dict(ATTRIBUTION)
        changed = True
    elif att is False:
        pass                                     # already off; kept as it is
    elif isinstance(att, dict):
        for k, v in ATTRIBUTION.items():
            if k not in att or att[k] != v or type(att[k]) is not type(v):
                att[k] = v
                changed = True
    else:
        raise ToolError("settings.json has an attribution value that is neither an object nor false; left untouched")
    env = data.get("env")
    if "env" not in data:
        data["env"] = {TEAMS: "0"}
        changed = True
    elif isinstance(env, dict):
        if env.get(TEAMS) != "0":
            env[TEAMS] = "0"
            changed = True
    else:
        raise ToolError("settings.json has an env value that is not an object; left untouched")

    # Card 0.18: the sandbox object is the tool's own (replaced); rules are added; env keys are set.
    if "sandbox" in data and not isinstance(data["sandbox"], dict):
        raise ToolError("settings.json has a sandbox value that is not an object; left untouched")
    perms = data.get("permissions")
    if "permissions" in data and not isinstance(perms, dict):
        raise ToolError("settings.json has a permissions value that is not an object; left untouched")
    for k in ("allow", "deny", "ask"):
        if isinstance(perms, dict) and k in perms and not isinstance(perms[k], list):
            raise ToolError("settings.json has a permissions.%s that is not a list; left untouched" % k)
    if not same(data.get("sandbox"), policy["sandbox"]):
        data["sandbox"] = policy["sandbox"]
        changed = True
    if perms is None:
        perms = data["permissions"] = {}
    for k, v in policy["permissions"].items():
        if isinstance(v, list):
            for rule in v:
                if rule not in perms.setdefault(k, []):
                    perms[k].append(rule)
                    changed = True
        elif k not in perms or not same(perms[k], v):
            perms[k] = v
            changed = True
    if RETIRED_ASK in perms.get("ask", []):      # spec 0.29 section 6.1: the one rule the tool removes
        perms["ask"] = [r for r in perms["ask"] if r != RETIRED_ASK]
        changed = True
    env = data["env"]
    for k, v in policy["env"].items():
        if not same(env.get(k), v):
            env[k] = v
            changed = True
    if policy.get("hooks") and merge_hooks(data, policy["hooks"]):
        changed = True
    return data, changed


def merge_hooks(data, managed):
    """Spec 0.31 section 4.4. For each managed group of the policy, the handler whose command equals the
    managed command is the managed entry: when exactly one exists and equals it (in a group with the same
    matcher), nothing changes; otherwise every handler with that command is removed (a group left empty
    goes too) and the managed group is added. Every other hook of the operator is kept. True on change."""
    if "hooks" in data and not isinstance(data["hooks"], dict):
        raise ToolError("settings.json has a hooks value that is not an object; left untouched")
    changed = False
    for event, groups in managed.items():
        have = data.get("hooks", {}).get(event, [])
        if not isinstance(have, list):
            raise ToolError("settings.json has hooks.%s that is not a list; left untouched" % event)
        for group in groups:
            command = group["hooks"][0]["command"]
            found = [(g, h) for g in have if isinstance(g, dict) and isinstance(g.get("hooks"), list)
                     for h in g["hooks"] if isinstance(h, dict) and h.get("command") == command]
            if len(found) == 1 and found[0][0].get("matcher") == group.get("matcher") \
                    and same(found[0][1], group["hooks"][0]):
                continue
            kept = []
            for g in have:
                if isinstance(g, dict) and isinstance(g.get("hooks"), list) \
                        and any(isinstance(h, dict) and h.get("command") == command for h in g["hooks"]):
                    rest = [h for h in g["hooks"] if not (isinstance(h, dict) and h.get("command") == command)]
                    if rest:
                        kept.append(dict(g, hooks=rest))
                else:
                    kept.append(g)
            have = kept + [group]
            data.setdefault("hooks", {})[event] = have
            changed = True
    return changed


def turned_on(value, kind):
    if kind == "teams":
        return str(value).strip().lower() not in ("0", "", "false", "no", "off")
    return value is True or (isinstance(value, str) and value != "")


def local_overrides(path):
    """What settings.local.json (project local beats shared project) turns back on (card 0.13)."""
    if not os.path.isfile(path):
        return []
    _, data = read_json(path)
    found = []
    if isinstance(data, dict):
        att = data.get("attribution")
        if att is True:
            found.append("attribution")
        elif isinstance(att, dict):
            found += ["attribution.%s" % k for k in ATTRIBUTION if k in att and turned_on(att[k], "attribution")]
        env = data.get("env")
        if isinstance(env, dict) and TEAMS in env and turned_on(env[TEAMS], "teams"):
            found.append("env.%s" % TEAMS)
    return found


FILE_RULE = re.compile(r"(Edit|Write|NotebookEdit|Read)(?:\((.*)\))?", re.S)


def file_rule_inside(spec, root):
    """True when an Edit, Write, NotebookEdit or Read rule's path stays inside root: a settings-relative
    /path or ./path, or a //absolute path under root. ~/ paths, .. and a bare rule are outside."""
    if spec is None or spec.strip() == "" or ".." in spec or spec.startswith("~"):
        return False
    if not spec.startswith("//"):
        return True                                   # relative to the project folder
    fixed = []
    for part in ("/" + spec[2:]).split("/"):
        if any(ch in part for ch in "*?[{"):
            break
        fixed.append(part)
    return inside("/".join(fixed) or "/", root)


def widening(data, name, root, policy, local):
    """Spec 0.18 section 5.3 (amendment): entries that reopen what the policy closes. Each item names
    the file and the key; env values are never included."""
    if not isinstance(data, dict):
        return []
    found = []
    perms = data.get("permissions")
    if isinstance(perms, dict):
        if perms.get("additionalDirectories") not in (None, []):
            found.append("permissions.additionalDirectories")
        if perms.get("defaultMode") == "bypassPermissions":
            found.append("permissions.defaultMode bypassPermissions")
        allow = perms.get("allow")
        for rule in allow if isinstance(allow, list) else []:
            if not isinstance(rule, str):
                continue
            r = rule.strip()
            m = FILE_RULE.fullmatch(r)
            if r.startswith(("Bash", "WebFetch(domain:")) or re.fullmatch(r"WebFetch(\(\s*\))?", r) \
                    or (m and not file_rule_inside(m.group(2), root)):
                found.append("permissions.allow %s" % r)
        if local:
            found += ["permissions.%s false" % k for k in ("blockReadsOutsideWorkingDirectories",
                                                           "blockWritesOutsideWorkingDirectories")
                      if k in perms and perms[k] is not True]
            if "disableBypassPermissionsMode" in perms:
                found.append("permissions.disableBypassPermissionsMode")
    if local:
        if "sandbox" in data and data["sandbox"] != {}:
            found.append("sandbox")
        env = data.get("env")
        if isinstance(env, dict):
            found += ["env.%s" % k for k in policy["env"] if k in env]
    return ["%s: %s" % (name, f) for f in found]


def tracked(path):
    folder, name = os.path.split(path)
    try:
        r = subprocess.run(["git", "-C", folder, "ls-files", "--error-unmatch", "--", name],
                           env=plain_git_environ(), stdin=subprocess.DEVNULL, capture_output=True)
    except OSError:
        return False
    return r.returncode == 0


def drop_long_test_sockets(policy, values):
    """Spec 0.31 section 3.1: a fixture socket under {testSockets} is len(folder) + 30 bytes. When that
    is more than macOS allows, the entry is left out and one line says so; the folder is never moved."""
    size = len(os.fsencode(values["testSockets"])) + FIXTURE_SOCKET_EXTRA
    if size <= MAX_SOCKET:
        return
    socks = policy["sandbox"].get("network", {}).get("allowUnixSockets")
    if isinstance(socks, list) and TEST_SOCKET_ENTRY in socks:
        policy["sandbox"]["network"]["allowUnixSockets"] = [s for s in socks if s != TEST_SOCKET_ENTRY]
        print("claude-settings: test socket folder path too long (%d bytes); socket tests will skip" % size)


def check_hook_copy(c):
    """Spec 0.31 section 4.4: the managed hook runs <out>/operator_hook.py on every Bash call, so
    claude-settings installs it only when that copy is a regular file that matches the manifest."""
    path = os.path.join(c["out"], HOOK_COPY)
    try:
        with open(os.path.join(c["out"], "manifest.json"), encoding="utf-8") as f:
            digest = json.load(f)["files"][HOOK_COPY]
        if os.path.islink(path):
            raise OSError
        with open(path, "rb") as f:
            actual = sha256(f.read())
    except (OSError, ValueError, KeyError, TypeError):
        actual = digest = None
    if actual is None or actual != digest:
        raise ToolError("<out>/%s is missing or does not match the manifest, so the hook would fail on every "
                        "Bash call; nothing written; %s first" % (HOOK_COPY, INIT_HINT))


def cmd_claude_settings(args):
    c = load_config(args.config, None)
    values = placeholder_values(c)
    for key in ("secrets", "home", "base"):
        if inside(values[key], c["root"]):
            raise ToolError("paths.%s is inside paths.root, where agents can write; nothing written" % key)
        if inside(c["root"], values[key]):
            raise ToolError("paths.root is inside (or equal to) paths.%s; nothing written" % key)
    reason = root_entry(c["root"])
    if reason:
        raise ToolError("the workshop root: %s; it may be planted, and the deny entry would hide it; nothing "
                        "written (spec 0.18 5.4.1)" % reason)
    repos = repositories(c["root"])
    if not repos:
        info("warning: no repository under paths.root; the {repo} deny entries are left out")
    raw_policy = load_policy(POLICY)
    drop_long_test_sockets(raw_policy, values)
    policy = render(raw_policy, values, repos)
    check_claude_version()
    target = args.target or c["root"]
    folder = os.path.join(os.path.abspath(target), ".claude")
    path = os.path.join(folder, "settings.json")
    local_path = os.path.join(folder, "settings.local.json")
    if os.path.islink(folder):
        raise ToolError("%s is a symlink; left untouched" % folder)
    if os.path.islink(path):
        raise ToolError("%s is a symlink; left untouched (edit the file it points to by hand)" % path)
    exists = os.path.isfile(path)
    data = read_json(path)[1] if exists else {}
    local = read_json(local_path)[1] if os.path.isfile(local_path) else {}
    wide = (widening(data, "settings.json", c["root"], policy, False)
            + widening(local, "settings.local.json", c["root"], policy, True))
    for w in wide:
        info("widening entry %s" % w)
    if wide:
        info("remove or move each widening entry, then run claude-settings again")
        if args.check:
            return 1
        raise ToolError("%d widening entr%s in .claude; nothing written"
                        % (len(wide), "y" if len(wide) == 1 else "ies"))
    if policy.get("hooks"):
        check_hook_copy(c)
    data, changed = merged(data, policy)
    overrides = local_overrides(local_path)
    for o in overrides:
        info("warning: .claude/settings.local.json sets %s, which turns it back on" % o)

    if args.check:
        print("agent_env claude-settings: %s" % (("would %s %s" % ("update" if exists else "create", path))
                                                  if changed else "up to date"))
        return 1 if changed or overrides else 0
    if not changed:
        print("agent_env claude-settings: up to date")
        return 0
    os.makedirs(folder, exist_ok=True)
    mode = 0o644
    if exists:
        mode = os.stat(path).st_mode & 0o7777
        bak = path + ".bak"
        if not tracked(path) and not os.path.lexists(bak):
            shutil.copy2(path, bak)
            print("backed up to %s" % bak)
    write_atomic(path, (json.dumps(data, indent=2) + "\n").encode("utf-8"), mode)
    print("agent_env claude-settings: %s %s" % ("updated" if exists else "created", path))
    return 0


# ----- ssh-agent (spec 0.18 section 5.1) ----------------------------------------

def agent_config(args):
    """The config for ssh-agent, with the socket path checked before anything is created."""
    c = load_config(args.config, args.out)
    if not signing(c):
        raise ToolError("githubMode local signs nothing and needs no agent")
    if bad_path_chars(c["socket"]):
        raise ToolError("path contains a space or %, which ssh -o cannot take: paths.operator "
                        "(also no quote or control character)")
    size = len(os.fsencode(c["socket"]))
    if size > MAX_SOCKET:
        raise ToolError("the agent socket path is %d bytes; macOS allows at most %d (shorten paths.operator)"
                        % (size, MAX_SOCKET))
    return c


def check_no_passphrase(c):
    """Both keys must load unattended. ssh-keygen reads each key; this tool never opens it."""
    env = plain_git_environ()
    for role in ("auth", "signing"):
        try:
            r = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", agent_key(c, "id_" + role)], env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=30)
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if not ok:
            raise ToolError("the agent %s key has a passphrase or cannot be read; the agent keys must load "
                            "at login without one (spec 0.18 section 5.1.1)" % role)


def login_script(c):
    """The LaunchAgent's script: system binaries only, nothing from the workshop is run."""
    q = shlex.quote
    sock, folder = c["socket"], os.path.dirname(c["socket"])
    return "\n".join([
        "umask 077",
        "S=%s; mkdir -p %s; rm -f \"$S\"" % (q(sock), q(folder)),
        "/usr/bin/ssh-agent -D -a \"$S\" & P=$!",
        "i=0; while [ ! -S \"$S\" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done",
        "SSH_AUTH_SOCK=\"$S\" /usr/bin/ssh-add -q %s %s </dev/null || { kill $P; exit 1; }"
        % (q(agent_key(c, "id_auth")), q(agent_key(c, "id_signing"))),
        "wait $P",
    ]) + "\n"


def plist_bytes(c):
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": ["/bin/sh", "-c", login_script(c)],
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": "/dev/null",
    })


def plist_path(args):
    return os.path.join(os.path.abspath(args.launch_agents_dir), LABEL + ".plist")


def launchctl(args, *argv):
    """Runs launchctl; True on exit 0. Output is discarded."""
    try:
        r = subprocess.run([args.launchctl] + list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def domain():
    return "gui/%d" % os.getuid()


def loaded(args):
    return launchctl(args, "print", "%s/%s" % (domain(), LABEL))


def pid_file(c):
    return os.path.join(os.path.dirname(c["socket"]), "agent.pid")


def recorded_pid(c):
    """(pid, command line) for the pid in agent-ssh/agent.pid; (None, None) when there is no live one.
    ps comes from PATH with -ww and no COLUMNS, so the command line is never cut."""
    try:
        with open(pid_file(c), encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None, None
    if pid <= 1:
        return None, None
    env = plain_git_environ()
    env.pop("COLUMNS", None)
    try:
        r = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        raise ToolError("cannot run ps to check the agent's pid; nothing stopped")
    command = r.stdout.strip()
    if r.returncode != 0 or not command:
        return None, None                             # no such process: a stale pid file
    return pid, command


def is_our_agent(c, command):
    argv = command.split()
    return bool(argv) and os.path.basename(argv[0]) == "ssh-agent" and "-a" in argv \
        and c["socket"] in argv[argv.index("-a") + 1:argv.index("-a") + 2]


def wait_until(condition, seconds):
    deadline = time.time() + seconds
    while not condition():
        if time.time() > deadline:
            return False
        time.sleep(0.1)
    return True


def remove_quietly(path):
    if os.path.lexists(path) and not os.path.isdir(path):
        os.remove(path)


def kill_agent(c):
    """Stops the agent named in agent.pid and removes the pid file and socket. Returns None when done,
    or the reason it stopped nothing (the pid file and socket are then kept)."""
    pid, command = recorded_pid(c)
    if pid is not None:
        if not is_our_agent(c, command):
            return "the pid in agent-ssh/agent.pid is a running process that is not this agent's ssh-agent"
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass

        def gone():
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            return recorded_pid(c)[0] is None         # a zombie is gone from ps
        if not wait_until(gone, 5):
            return "the agent's ssh-agent is still running after SIGTERM"
    remove_quietly(pid_file(c))
    remove_quietly(c["socket"])
    return None


def agent_start(args):
    c = agent_config(args)
    if not all(os.path.isfile(public_copy(c, n)) for n in ("id_auth.pub", "id_signing.pub")):
        raise ToolError("the .pub copies are missing; %s first" % INIT_HINT)
    check_no_passphrase(c)
    plist = plist_path(args)
    if os.path.islink(plist):
        raise ToolError("the LaunchAgent plist is a symlink; nothing done")
    if os.path.isfile(plist):
        if not loaded(args) and not launchctl(args, "bootstrap", domain(), plist):
            raise ToolError("launchctl bootstrap of the LaunchAgent failed")
        if wait_until(lambda: agent_alive(c), 5):
            print("agent_env ssh-agent: running with both keys (LaunchAgent)")
            return 0
        info("the LaunchAgent is loaded but the agent does not answer with both keys yet; "
             "check again with agent_env.py ssh-agent status")
        return 1

    if agent_alive(c):
        print("agent_env ssh-agent: already running with both keys")
        return 0
    folder = os.path.dirname(c["socket"])
    if os.path.islink(folder):
        raise ToolError("paths.operator/agent-ssh is a symlink; nothing done")
    os.makedirs(folder, exist_ok=True)
    os.chmod(folder, 0o700)
    reason = kill_agent(c)                            # a stale agent or socket from an earlier start
    if reason:
        raise ToolError("%s; nothing started" % reason)
    env = plain_git_environ()
    old = os.umask(0o077)
    try:
        proc = subprocess.Popen(["ssh-agent", "-D", "-a", c["socket"]], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        raise ToolError("cannot run ssh-agent (%s)" % e.strerror)
    finally:
        os.umask(old)
    write_atomic(os.path.join(folder, "agent.pid"), b"%d\n" % proc.pid, 0o600)
    if not wait_until(lambda: os.path.exists(c["socket"]) or proc.poll() is not None, 10) \
            or proc.poll() is not None:
        kill_agent(c)
        raise ToolError("ssh-agent did not create its socket")
    env["SSH_AUTH_SOCK"] = c["socket"]
    try:
        r = subprocess.run(["ssh-add", "-q", agent_key(c, "id_auth"), agent_key(c, "id_signing")], env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=60)
        added = r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        added = False
    if not added or not agent_alive(c):
        kill_agent(c)
        raise ToolError("ssh-add could not load both agent keys; the agent was stopped")
    print("agent_env ssh-agent: started with both keys, no lifetime")
    return 0


def agent_stop(args):
    c = agent_config(args)
    plist = plist_path(args)
    if os.path.isfile(plist) or os.path.islink(plist):
        launchctl(args, "bootout", "%s/%s" % (domain(), LABEL))     # not loaded: nothing to stop
    reason = kill_agent(c)
    if reason:
        info("%s; the pid file and socket are kept, and the agent may still hold the keys" % reason)
        return 1
    print("agent_env ssh-agent: stopped; the agent keys cannot be used until the next login or start")
    return 0


def agent_status(args):
    c = agent_config(args)
    if agent_alive(c):
        print("agent_env ssh-agent: running with both keys")
        return 0
    print("agent_env ssh-agent: not running or a key is missing (%s)" % AGENT_HINT)
    return 1


def agent_install(args):
    c = agent_config(args)
    check_no_passphrase(c)
    plist = plist_path(args)
    if os.path.islink(plist):
        raise ToolError("the LaunchAgent plist is a symlink; nothing written")
    data = plist_bytes(c)
    same_file = file_matches(plist, data, 0o644)
    is_loaded = loaded(args)
    if args.check:
        print("agent_env ssh-agent install: %s" % (
            "up to date" if same_file and is_loaded else
            "would %s the LaunchAgent" % ("load" if same_file else "write and load")))
        return 0 if same_file and is_loaded else 1
    if same_file and is_loaded:
        print("agent_env ssh-agent install: up to date")
        return 0
    if not same_file:
        os.makedirs(os.path.dirname(plist), exist_ok=True)
        write_atomic(plist, data, 0o644)
        print("wrote the LaunchAgent %s.plist" % LABEL)
    launchctl(args, "bootout", "%s/%s" % (domain(), LABEL))          # failure ignored: not loaded
    if not launchctl(args, "bootstrap", domain(), plist):
        raise ToolError("launchctl bootstrap of the LaunchAgent failed")
    print("agent_env ssh-agent install: loaded; it starts the agent at every login")
    return 0


def agent_uninstall(args):
    plist = plist_path(args)
    present = os.path.lexists(plist)
    if args.check:
        print("agent_env ssh-agent uninstall: %s"
              % ("would remove the LaunchAgent" if present else "not installed"))
        return 1 if present else 0
    if not present:
        print("agent_env ssh-agent uninstall: not installed")
        return 0
    launchctl(args, "bootout", "%s/%s" % (domain(), LABEL))
    os.remove(plist)
    print("agent_env ssh-agent uninstall: removed; the agent no longer starts at login")
    return 0


def cmd_ssh_agent(args):
    if args.check and args.action not in ("install", "uninstall"):
        raise ToolError("--check applies to install and uninstall only")
    return {"install": agent_install, "uninstall": agent_uninstall, "start": agent_start,
            "stop": agent_stop, "status": agent_status}[args.action](args)


# ----- command line ------------------------------------------------------------

class Parser(argparse.ArgumentParser):
    usage_code = 2

    def __init__(self, *args, **kwargs):
        # An abbreviated option (--push for --push-gate) would dodge the ask rule's text match.
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        self.print_usage(sys.stderr)
        print("%s: error: %s" % (self.prog, message), file=sys.stderr)
        sys.exit(Parser.usage_code)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    command = []
    if "--" in argv:
        i = argv.index("--")
        argv, command = argv[:i], argv[i + 1:]
    if argv[:1] == ["exec"]:
        Parser.usage_code = 125

    ap = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", parser_class=Parser)
    sub.required = True
    p = sub.add_parser("init", help="write the generated files")
    p.add_argument("--config", default=DEFAULT_CONFIG)
    p.add_argument("--out", help="default <paths.operator>/agent-env")
    p.add_argument("--check", action="store_true", help="report what would change, write nothing")
    p = sub.add_parser("claude-settings", help="sandbox, permissions, attribution and agent teams off")
    p.add_argument("--config", default=DEFAULT_CONFIG)
    p.add_argument("--target", help="default paths.root")
    p.add_argument("--check", action="store_true", help="report what would change, write nothing")
    p = sub.add_parser("exec", help="run a command with the agent environment")
    p.add_argument("--agent", required=True, help="the role, for example '[architect]'")
    p.add_argument("--card", required=True, help="the card id, for example 0.13, or none")
    p.add_argument("--push-gate", help="main: push a card branch to main; delete: delete a card branch "
                                       "(both ask the operator; spec 0.29)")
    p.add_argument("--config", default=DEFAULT_CONFIG)
    p.add_argument("--out", help="default <paths.operator>/agent-env")
    p = sub.add_parser("ssh-agent", help="the agent-only ssh-agent and its LaunchAgent")
    p.add_argument("action", choices=("install", "uninstall", "start", "stop", "status"))
    p.add_argument("--config", default=DEFAULT_CONFIG)
    p.add_argument("--out", help="default <paths.operator>/agent-env")
    p.add_argument("--check", action="store_true", help="install, uninstall: report, write nothing")
    p.add_argument("--launch-agents-dir", default=os.path.expanduser("~/Library/LaunchAgents"))
    p.add_argument("--launchctl", default="/bin/launchctl")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "init":
            return cmd_init(args)
        if args.cmd == "claude-settings":
            return cmd_claude_settings(args)
        if args.cmd == "ssh-agent":
            return cmd_ssh_agent(args)
        return cmd_exec(args, command)
    except ToolError as e:
        info("error: %s" % e)
    except OSError as e:
        info("error: %s%s" % (e.strerror or e, ": %s" % e.filename if e.filename else ""))
    return 125 if args.cmd == "exec" else 2


if __name__ == "__main__":
    sys.exit(main())
