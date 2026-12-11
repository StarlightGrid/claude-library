#!/usr/bin/env python3
"""Check that the agent profiles and PLAYBOOK.md carry the shell and reporting rules (card 0.28).

    python3 claude-library/tools/profile_lint.py [--library DIR]

Rules:
  (a) every agents/*.md whose front matter `tools:` lists Bash has POINTER on a line of its own;
  (b) PLAYBOOK.md section 4 has exactly one top-level item starting with **Shell rule**,
      and that item holds every phrase in SHELL_PHRASES;
  (c) PLAYBOOK.md section 2 item 5 and agents/chief-of-staff.md hold every status marker;
  (d) PLAYBOOK.md section 2 item 5 and the INTERVIEW_PROFILES hold INTERVIEW_PHRASE;
  (e) merges (card 0.29, spec 0.29 criteria 8 to 11): agents/release-operations.md holds RELEASE_PHRASES,
      agents/quality-assurance.md holds QA_REQUIRED and none of QA_FORBIDDEN, agents/chief-of-staff.md
      holds COS_PHRASES (all case-insensitive, outside code fences), and PLAYBOOK.md section 6 has a
      '### Merging into main' subsection before '### After a card is merged' that holds MERGING_PHRASES.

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
RELEASE_PHRASES = ("fast-forward", "never force-push", "merge commit", "only agent that moves `main`")
QA_FORBIDDEN = ("merges PRs", "Merge approved PRs")
QA_REQUIRED = "never moves main"
COS_PHRASES = ("`[release-operations]` for the merge", "never to the operator")
MERGING_HEADING = "### Merging into main"
AFTER_HEADING = "### After a card is merged"
MERGING_PHRASES = ("the operator never merges", "--push-gate main")


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, ValueError):       # ValueError: not valid UTF-8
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


def prose(text):
    """The lower-cased text outside ``` fences."""
    return "\n".join(line for line, fenced in unfenced(text) if not fenced).lower()


def lint_merges(library):
    problems = []
    folder = os.path.join(library, "agents")
    for name, required, forbidden in (("release-operations", RELEASE_PHRASES, ()),
                                      ("quality-assurance", (QA_REQUIRED,), QA_FORBIDDEN),
                                      ("chief-of-staff", COS_PHRASES, ())):
        rel = "agents/%s.md" % name
        text = read(os.path.join(folder, name + ".md"))
        if text is None:
            problems.append("%s: cannot read the file" % rel)
            continue
        body = prose(text)
        for phrase in required:
            if phrase.lower() not in body:
                problems.append("%s: missing %r" % (rel, phrase))
        for phrase in forbidden:
            if phrase.lower() in body:
                problems.append("%s: still says %r" % (rel, phrase))
    return problems


def lint_merging_section(text):
    """Problems with the '### Merging into main' subsection of PLAYBOOK section 6."""
    lines = [(line.strip(), fenced) for line, fenced in unfenced(section(text, 6))]
    heads = {}
    for i, (line, fenced) in enumerate(lines):
        if not fenced and line.startswith("### "):
            heads.setdefault(line, i)
    start, after = heads.get(MERGING_HEADING), heads.get(AFTER_HEADING)
    if start is None:
        return ["PLAYBOOK.md: section 6 has no %r subsection" % MERGING_HEADING]
    if after is not None and after < start:
        return ["PLAYBOOK.md: section 6 has %r after %r; it goes before" % (MERGING_HEADING, AFTER_HEADING)]
    body = []
    for line, fenced in lines[start + 1:]:
        if not fenced and (line.startswith("### ") or line.startswith("## ")):
            break
        body.append(line)
    body = "\n".join(body).lower()
    return ["PLAYBOOK.md: the %r subsection lacks %r" % (MERGING_HEADING, phrase)
            for phrase in MERGING_PHRASES if phrase not in body]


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
    return problems + lint_merging_section(text)


def main(argv=None):
    default = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--library", default=default, help="a claude-library folder (default: this one)")
    args = ap.parse_args(argv)
    problems = lint_profiles(args.library) + lint_merges(args.library) + lint_playbook(args.library)
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
