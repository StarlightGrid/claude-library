#!/usr/bin/env python3
"""Check that the agent profiles and PLAYBOOK.md carry the shell and reporting rules (card 0.28).

    python3 claude-library/tools/profile_lint.py [--library DIR]

Rules:
  (a) every agents/*.md whose front matter `tools:` lists Bash has POINTER on a line of its own;
  (b) PLAYBOOK.md section 4 has exactly one top-level item starting with **Shell rule**,
      and that item holds every phrase in SHELL_PHRASES;
  (c) PLAYBOOK.md section 2 item 5 and agents/chief-of-staff.md hold every status marker;
  (d) PLAYBOOK.md section 2 item 5 and the INTERVIEW_PROFILES hold INTERVIEW_PHRASE.

A section is a column-0 '## <n>.' line up to the next '## ' heading; an item is a column-0
'<n>.' line up to the next one. Lines inside ``` fences never start or end either.
Exit 0 when clean, 1 with one stdout line per problem. Standard library only; reads, never writes.
"""

import argparse
import os
import sys

POINTER = "Shell commands follow the shell rule in PLAYBOOK section 4."
SHELL_PHRASES = ("literal relative paths", "session scratchpad")
MARKERS = (
    "########## - ", "Current Session", "Resets At", "Weekly Limits - All Models",
    "Recorded in START HERE", "Agents Dispatched", "Agent Cost", "Iteration Cost",
    "Card Cost", "Session Cost", "Next up", "Goal Summary",
)
INTERVIEW_PHRASE = "recommended answer"
INTERVIEW_PROFILES = ("chief-of-staff", "recruiter", "product-manager")


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def front_tools(text):
    """The tools listed in the front matter, or None when the front matter is missing or unclosed."""
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 3)
    if end < 0:
        return None
    for line in text[4:end].splitlines():
        if line.startswith("tools:"):
            return [t.strip() for t in line.split(":", 1)[1].split(",") if t.strip()]
    return []


def unfenced(text):
    """Yield (line, inside_fence) for each line; fence marker lines count as fenced."""
    fence = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            fence = not fence
            yield line, True
        else:
            yield line, fence


def section(text, number):
    out, inside = [], False
    for line, fenced in unfenced(text):
        if not fenced and line.startswith("## "):
            if inside:
                break
            inside = line.startswith("## %d." % number)
            continue
        if inside:
            out.append(line)
    return "\n".join(out)


def items(text):
    """{number: text} for every column-0 numbered item."""
    out, current = {}, None
    for line, fenced in unfenced(text):
        head = line.split(" ", 1)[0]
        if not fenced and head.endswith(".") and head[:-1].isdigit():
            current = int(head[:-1])
            out[current] = []
        if current is not None:
            out[current].append(line)
    return {n: "\n".join(v) for n, v in out.items()}


def lint_profiles(library):
    problems = []
    folder = os.path.join(library, "agents")
    try:
        names = sorted(fn for fn in os.listdir(folder) if fn.endswith(".md"))
    except OSError:
        return ["agents/: folder not found"]
    for fn in names:
        rel = "agents/" + fn
        text = read(os.path.join(folder, fn))
        if text is None:
            problems.append("%s: cannot read the file" % rel)
            continue
        tools = front_tools(text)
        if tools is None:
            problems.append("%s: missing or unclosed front matter" % rel)
        elif "Bash" in tools and POINTER not in [line.strip() for line in text.splitlines()]:
            problems.append("%s: lists Bash but lacks the line %r" % (rel, POINTER))
    cos = read(os.path.join(folder, "chief-of-staff.md")) or ""
    for marker in MARKERS:
        if marker not in cos:
            problems.append("agents/chief-of-staff.md: missing status marker %r" % marker)
    for name in INTERVIEW_PROFILES:
        if INTERVIEW_PHRASE not in (read(os.path.join(folder, name + ".md")) or ""):
            problems.append("agents/%s.md: missing %r" % (name, INTERVIEW_PHRASE))
    return problems


def lint_playbook(library):
    text = read(os.path.join(library, "PLAYBOOK.md"))
    if text is None:
        return ["PLAYBOOK.md: cannot read the file"]
    problems = []
    shell = [body for body in items(section(text, 4)).values()
             if body.split(" ", 1)[-1].startswith("**Shell rule")]
    if not shell:
        problems.append("PLAYBOOK.md: section 4 has no item starting with **Shell rule**")
    elif len(shell) > 1:
        problems.append("PLAYBOOK.md: section 4 has %d items starting with **Shell rule**; keep one"
                        % len(shell))
    else:
        for phrase in SHELL_PHRASES:
            if phrase not in shell[0]:
                problems.append("PLAYBOOK.md: the section 4 Shell rule item lacks %r" % phrase)
    item5 = items(section(text, 2)).get(5, "")
    for marker in MARKERS:
        if marker not in item5:
            problems.append("PLAYBOOK.md: section 2 item 5 lacks status marker %r" % marker)
    if INTERVIEW_PHRASE not in item5:
        problems.append("PLAYBOOK.md: section 2 item 5 lacks %r" % INTERVIEW_PHRASE)
    return problems


def main(argv=None):
    default = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--library", default=default, help="a claude-library folder (default: this one)")
    args = ap.parse_args(argv)
    problems = lint_profiles(args.library) + lint_playbook(args.library)
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
