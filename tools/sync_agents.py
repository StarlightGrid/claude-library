#!/usr/bin/env python3
"""Copy the agent profiles from claude-library into a .claude/agents folder that Claude Code reads.

claude-library is the source of truth (Charter 7.3.2a). The copies are generated, never edited by hand,
and never committed. Until the sync service exists (roadmap 3.50), run this after changing a profile:

    python3 claude-library/tools/sync_agents.py              # into <workspace>/.claude/agents
    python3 claude-library/tools/sync_agents.py --target DIR # into DIR/.claude/agents (a working repo)
    python3 claude-library/tools/sync_agents.py --check      # report what would change, write nothing

What it does to each profile:
  - turns the tier into the model Claude Code should use (Charter 3.1.1). The mapping comes from
    operator/starlight.config.json ("modelTiers"), or the defaults below;
  - leaves out every agent the CEO switched off ("agents": {"<tag>": {"enabled": false}}), because a
    manual off always wins (Charter 3.2.7 a);
  - keeps only the front matter keys Claude Code uses, and marks the file as generated;
  - adds one line pointing every agent to PLAYBOOK.md, so no profile can leave it out.
Standard library only. Python 3.9 or newer.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIBRARY = os.path.dirname(HERE)
WORKSPACE = os.path.dirname(LIBRARY)
DEFAULT_TIERS = {"Fast": "haiku", "Balanced": "sonnet", "Reasoning": "opus"}
KEEP = ("name", "description", "tools", "model")
PLAYBOOK_LINE = "**Before any work, read `claude-library/PLAYBOOK.md`:** how work is done here, step by step (branches, tests first, committing, pushing, deleting safely, and what to do when stuck)."
MARK = "<!-- Generated from claude-library/agents/%s by tools/sync_agents.py. Do not edit: change the source and sync again. -->"


def split(text):
    if not text.startswith("---\n"):
        raise ValueError("no front matter")
    end = text.index("\n---\n", 4)
    meta = {}
    for line in text[4:end].splitlines():
        if line.strip() and ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, text[end + 5:]


def operator_config():
    path = os.path.join(WORKSPACE, "operator", "starlight.config.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def read_folder(folder):
    """{file name: text} for every file in the folder, read as UTF-8 text (universal newlines)."""
    files = {}
    for fn in sorted(os.listdir(folder)):
        if fn.endswith(".md"):
            with open(os.path.join(folder, fn), encoding="utf-8") as f:
                files[fn] = f.read()
    return files


def build(cfg, files):
    """Render the profiles in `files` ({file name: text}); returns (out, skipped, problems)."""
    tiers = dict(DEFAULT_TIERS)
    tiers.update(cfg.get("modelTiers") or {})
    switched_off = {t for t, a in (cfg.get("agents") or {}).items() if isinstance(a, dict) and a.get("enabled") is False}
    out, skipped, problems = {}, [], []
    for fn in sorted(files):
        if not fn.endswith(".md"):
            continue
        text = files[fn]
        try:
            meta, body = split(text)
        except ValueError as e:
            problems.append("%s: %s" % (fn, e))
            continue
        name = meta.get("name", "")
        if name + ".md" != fn:
            problems.append("%s: name '%s' does not match the file name" % (fn, name))
            continue
        if name in switched_off:
            skipped.append(name)
            continue
        tier = meta.get("tier", "")
        if tier not in tiers:
            problems.append("%s: unknown tier '%s'" % (fn, tier))
            continue
        meta["model"] = tiers[tier]
        head = "\n".join("%s: %s" % (k, meta[k]) for k in KEEP if meta.get(k))
        out[fn] = "---\n%s\n---\n%s\n\n%s\n%s" % (head, MARK % fn, PLAYBOOK_LINE, body)
    return out, skipped, problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--target", default=WORKSPACE, help="folder that gets .claude/agents (default: the workspace)")
    ap.add_argument("--check", action="store_true", help="report what would change and write nothing")
    args = ap.parse_args()
    out, skipped, problems = build(operator_config(), read_folder(os.path.join(LIBRARY, "agents")))
    for p in problems:
        print("problem: " + p)
    dest = os.path.join(os.path.abspath(args.target), ".claude", "agents")
    existing = set(os.listdir(dest)) if os.path.isdir(dest) else set()
    changed = [fn for fn, text in out.items() if not os.path.exists(os.path.join(dest, fn)) or open(os.path.join(dest, fn), encoding="utf-8").read() != text]
    stale = sorted(fn for fn in existing if fn.endswith(".md") and fn not in out and _generated(os.path.join(dest, fn)))
    if args.check:
        print("%d to write, %d to remove, %d switched off by you: %s" % (len(changed), len(stale), len(skipped), ", ".join(skipped) or "none"))
        return 1 if (changed or stale or problems) else 0
    os.makedirs(dest, exist_ok=True)
    for fn in changed:
        with open(os.path.join(dest, fn), "w", encoding="utf-8") as f:
            f.write(out[fn])
    for fn in stale:  # only files this tool generated, never anything else in the folder
        os.remove(os.path.join(dest, fn))
    print("synced %d profiles into %s (%d written, %d removed). Switched off by you: %s" % (len(out), dest, len(changed), len(stale), ", ".join(skipped) or "none"))
    return 1 if problems else 0


def _generated(path):
    try:
        with open(path, encoding="utf-8") as f:
            return "by tools/sync_agents.py" in f.read(600)
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(main())
