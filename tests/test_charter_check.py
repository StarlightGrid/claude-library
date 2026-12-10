"""Acceptance tests for tools/charter_check.py (specs/0.25-governance-split.md, card 0.25).

Run from claude-library/:

    python3 -m unittest discover -s tests

or from the workspace root:

    python3 -m unittest discover -s claude-library/tests

Standard library only. The tool runs as a subprocess through its documented
command line (spec section 7), always with --root pointing at a throwaway
workspace built in a new temporary folder: a few `git init` repositories, a
small fake governance/charter/ and governance/roadmap/, the two pointer files,
and the governance README. No test reads the real workspace or the real
governance files, and none needs the network.

Test names start with the acceptance criterion they check (ac01 to ac11,
spec section 9). Criteria 12 to 17 are live checks recorded in the handoff
notes of later stages and have no test here. Tests named s73_ pin rules of
spec section 7.3 that the criteria rely on.

This file itself is scanned by the live check (criterion 12), so it holds no
literal rule reference and no ignore marker: both are assembled at run time
from WORD and IGNORE below.

If the tool is missing, every test fails in setUp, so a missing tool can
never pass a test by accident.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL_REL = "tools/charter_check.py"
TOOL = os.path.join(LIBRARY, TOOL_REL)
TIMEOUT = 60

# Assembled so this source holds no reference or marker the live check would read.
WORD = "Char" + "ter"
IGNORE = "charter-check" + ": ignore"

NOTES = "claude-library/notes.md"
NOTES_HEAD = "# Notes\n\nSome prose first.\n"  # the reference goes on line 4

FINDING = re.compile(
    r"^(?P<path>[^:\s][^:]*):(?P<line>\d+): " + WORD
    + r" (?P<ref>.+?): (?P<reason>no such clause|no item \((?P<item>[a-z])\) directly under (?P<under>\S+))$")
LINK = re.compile(r"^(?P<path>[^:\s][^:]*):(?P<line>\d+): link (?P<target>\S+): (?P<reason>.+)$")
SUMMARY = re.compile(
    r"^charter_check: (?P<refs>\d+) references, (?P<unresolved>\d+) unresolved, "
    r"(?P<ignored>\d+) ignored lines, (?P<links>\d+) link problems$")
REF_PARTS = re.compile(r"^(?P<id>\d+(?:\.\d+)*[a-z]?)(?:\s*\(?(?P<item>[a-z])\)?)?$")


# The fake Charter. Clause ids and items each test relies on, one file per section
# as in spec section 3. Headings the index anchors to are never removed by a test.
CHARTER = {
    "01-ceo-interaction.md": (
        "## 1. CEO Interaction\n"
        "\n"
        "### 1.1 The Two-Gate Rule\n"
        "\n"
        "1.1.1 **Gate one.** The CEO approves the plan.\n"
    ),
    "02-invariants.md": (
        "## 2. Invariants\n"
        "\n"
        "2.11 **Git.** Rules for repositories.\n"
        "\n"
        "  - 2.11.7 **Commit messages.** Three parts:\n"
        "    - (a) type\n"
        "    - (b) scope\n"
        "    - (c) summary\n"
        "\n"
        "2.13 **Configuration.**\n"
        "\n"
        "  - 2.13.7 **Paths.** None are hard-coded.\n"
    ),
    "03.2-relay-order.md": (
        "## 3. Roster\n"
        "\n"
        "### 3.2 Relay Order\n"
        "\n"
        "3.2.4 **One at a time.**\n"
        "3.2.5 **Review after each stage.**\n"
    ),
    "05-sources.md": (
        "## 5. Clause Sources\n"
        "\n"
        "- **5.2.1** A bolded id.\n"
        "5.3.1. An id followed by a full stop.\n"
    ),
    "06-control-room.md": (
        "## 6. Control Room\n"
        "\n"
        "6.4 **Inputs.**\n"
        "\n"
        "  - 6.4.3 **Untrusted.** One kind:\n"
        "    - (a) issues\n"
    ),
    "07-quota-pacing.md": (
        "## 7. Quota\n"
        "\n"
        "7.3 **Library.**\n"
        "\n"
        "  - 7.3.2 **Source of truth.**\n"
        "  - 7.3.2a **Profiles.** A glued letter.\n"
    ),
    "08-dotnet-standards.md": (
        "## 8. .NET Clean Architecture, Functional C# and Code Standards\n"
        "\n"
        "8.1 **Layers.**\n"
    ),
    "09.3-shared-packages.md": (
        "## 9. Architecture\n"
        "\n"
        "### 9.3 Shared Packages\n"
        "\n"
        "9.3.1 **Core.**\n"
    ),
    "09.4-delivery-phases.md": (
        "### 9.4 Delivery Phases\n"
        "\n"
        "9.4.2 **Phases.**\n"
        "\n"
        "  - (a) first phase\n"
        "\n"
        "9.4.4 **Order.**\n"
        "\n"
        "  - (a) first order\n"
    ),
    "09.7-hosting.md": (
        "### 9.7 Environments, Hosting and Deployment Topology\n"
        "\n"
        "9.7.7 **Hosts.**\n"
        "\n"
        "  - (h) the eighth item, under 9.7.7 only\n"
        "\n"
        "#### Notes\n"
        "\n"
        "One.\n"
        "\n"
        "#### Notes\n"
        "\n"
        "Two.\n"
    ),
    "10-definition-of-done.md": (
        "## 10. Definition of Done\n"
        "\n"
        "10.13 **Checks.**\n"
        "\n"
        "10.13.2 **First.**\n"
        "10.13.3 **Second.**\n"
        "10.13.4 **Third.**\n"
    ),
}

# The index. Its own clause-like lines define nothing (spec 7.2).
CHARTER_INDEX = (
    "# Starlight Fixture Rules\n"
    "\n"
    "## How to read the rules\n"
    "\n"
    "Read this index, then only the files your card cites.\n"
    "\n"
    "98.1 **Index only.** A clause line here defines nothing.\n"
    "\n"
    "## 99. Not a section\n"
    "\n"
    "## Table of Contents\n"
    "\n"
    "- [1. CEO Interaction](01-ceo-interaction.md)\n"
    "  - [1.1 The Two-Gate Rule](01-ceo-interaction.md#11-the-two-gate-rule)\n"
    "- [2. Invariants](02-invariants.md)\n"
    "- [3.2 Relay Order](03.2-relay-order.md)\n"
    "- [5. Clause Sources](05-sources.md)\n"
    "- [6. Control Room](06-control-room.md)\n"
    "- [7. Quota](07-quota-pacing.md)\n"
    "- [8. .NET](08-dotnet-standards.md#8-net-clean-architecture-functional-c-and-code-standards)\n"
    "- [9.3 Shared Packages](09.3-shared-packages.md)\n"
    "- [9.4 Delivery Phases](09.4-delivery-phases.md)\n"
    "- [9.7 Hosting](09.7-hosting.md#97-environments-hosting-and-deployment-topology)\n"
    "  - [Notes, again](09.7-hosting.md#notes-1)\n"
    "- [10. Definition of Done](10-definition-of-done.md#10-definition-of-done)\n"
    "\n"
    "## Related\n"
    "\n"
    "- [Roadmap](../roadmap/README.md)\n"
    "- [Policy](../PUBLICATION_POLICY.md)\n"
    "- [Elsewhere](https://example.invalid/not-checked)\n"
)

ROADMAP = {
    "phase-0-bootstrap.md": "## Phase 0 — Bootstrap Tooling\n\nWork.\n",
    "phase-1-core.md": "## Phase 1 — Core Foundation\n\nMore work.\n",
}

ROADMAP_INDEX = (
    "# Fixture Roadmap\n"
    "\n"
    "> Companion to [the rules](../charter/README.md).\n"
    "\n"
    "## Table of Contents\n"
    "\n"
    "- [Phase 0](phase-0-bootstrap.md#phase-0--bootstrap-tooling)\n"
    "- [Phase 1](phase-1-core.md)\n"
)

GOVERNANCE_README = (
    "# Governance\n"
    "\n"
    "| File | What |\n"
    "| :- | :- |\n"
    "| [rules](charter/README.md) | the rules |\n"
    "| [roadmap](roadmap/README.md) | the plan |\n"
    "| [policy](PUBLICATION_POLICY.md) | publication |\n"
    "\n"
    "The old names are pointers: [spec](STARLIGHT_MASTER_SPEC.md), [roadmap](STARLIGHT_ROADMAP.md).\n"
    "See also [upstream](https://example.invalid/x).\n"
)

SPEC_POINTER = (
    "# Starlight Master Spec (moved)\n"
    "\n"
    "Split into one file per section. Section numbers are unchanged. This file holds no rules.\n"
    "\n"
    "| Section | File |\n"
    "| :- | :- |\n"
    "| Index | [README.md](charter/README.md) |\n"
    "| 1 | [01-ceo-interaction.md](charter/01-ceo-interaction.md#1-ceo-interaction) |\n"
    "| 2 | [02-invariants.md](charter/02-invariants.md) |\n"
)

ROADMAP_POINTER = (
    "# Starlight Roadmap (moved)\n"
    "\n"
    "Split into one file per phase. This file holds no rules.\n"
    "\n"
    "| Phase | File |\n"
    "| :- | :- |\n"
    "| Index | [README.md](roadmap/README.md) |\n"
    "| 0 | [phase-0-bootstrap.md](roadmap/phase-0-bootstrap.md#phase-0--bootstrap-tooling) |\n"
)

GOV_DOCS = {
    "charter/README.md": CHARTER_INDEX,
    "roadmap/README.md": ROADMAP_INDEX,
    "README.md": GOVERNANCE_README,
    "STARLIGHT_MASTER_SPEC.md": SPEC_POINTER,
    "STARLIGHT_ROADMAP.md": ROADMAP_POINTER,
    "PUBLICATION_POLICY.md": "# Publication Policy\n\nNothing personal.\n",
}


def require_tool():
    if not os.path.isfile(TOOL):
        raise AssertionError("charter_check.py not found at %s (spec 0.25 section 7)" % TOOL_REL)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def line_of(text, line):
    """1-based number of the line equal to `line`; fails loudly if absent or repeated."""
    lines = text.split("\n")
    hits = [i + 1 for i, l in enumerate(lines) if l == line]
    if len(hits) != 1:
        raise AssertionError("fixture line %r found %d times" % (line, len(hits)))
    return hits[0]


def without(text, line):
    line_of(text, line)  # guards against a typo making a test vacuous
    return "\n".join(l for l in text.split("\n") if l != line)


def hash_files(top):
    """Relative path -> SHA-256 of every file under top, outside .git folders."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for n in filenames:
            p = os.path.join(dirpath, n)
            with open(p, "rb") as f:
                out[os.path.relpath(p, top)] = hashlib.sha256(f.read()).hexdigest()
    return out


def hermetic_env(home):
    """The real environment minus git and Claude settings, with an empty HOME."""
    drop = ("GIT_", "GH_", "GITHUB_", "SSH_", "CLAUDE", "STARLIGHT_", "XDG_")
    env = {k: v for k, v in os.environ.items() if not k.startswith(drop)}
    env["HOME"] = home
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    return env


class CharterCheckTest(unittest.TestCase):
    """Builds the throwaway workspace. Every test gets its own."""

    maxDiff = None

    def setUp(self):
        require_tool()
        self.tmp = tempfile.mkdtemp(prefix="charter-check-test-")
        self.world = os.path.realpath(self.tmp)
        self.addCleanup(shutil.rmtree, self.world, True)
        self.home = os.path.join(self.world, "home")
        os.makedirs(self.home)
        self.env = hermetic_env(self.home)
        self.root = os.path.join(self.world, "root")
        self.gov = os.path.join(self.root, "governance")

        probe = subprocess.run(["git", "-C", self.world, "rev-parse", "--is-inside-work-tree"],
                               env=self.env, capture_output=True, text=True)
        self.assertNotEqual(probe.stdout.strip(), "true", "temporary folder is inside a git work tree")

        for repo in ("governance", "claude-library"):
            self.git("init", "-q", "-b", "main", os.path.join(self.root, repo))
        self.write_governance()
        self.write_notes()
        self.git("-C", self.gov, "add", "-A")
        self.git("-C", os.path.join(self.root, "claude-library"), "add", "-A")

    # ----- fixture helpers -----

    def git(self, *args):
        r = subprocess.run(["git"] + list(args), env=self.env, capture_output=True, text=True,
                           timeout=TIMEOUT)
        if r.returncode != 0:
            raise AssertionError("fixture git %s failed: %s" % (args, r.stderr))
        return r

    def write_governance(self, charter=None, docs=None, extra=None):
        """(Re)write the fake governance files; `charter` and `docs` replace texts by name."""
        texts = dict(CHARTER)
        texts.update(charter or {})
        for name, text in texts.items():
            write(os.path.join(self.gov, "charter", name), text)
        for name, text in ROADMAP.items():
            write(os.path.join(self.gov, "roadmap", name), text)
        all_docs = dict(GOV_DOCS)
        all_docs.update(docs or {})
        for name, text in all_docs.items():
            write(os.path.join(self.gov, name), text)
        for name, text in (extra or {}).items():
            write(os.path.join(self.gov, name), text)

    def write_notes(self, *lines, path=NOTES):
        """A scanned file in claude-library: the fixed head, then one line each."""
        text = NOTES_HEAD + "".join(l + "\n" for l in lines)
        write(os.path.join(self.root, path), text)
        return text

    def ref_line(self, body):
        return "See %s %s for details." % (WORD, body)

    def run_tool(self, *args, cwd=None, root=True):
        cmd = [sys.executable, TOOL] + list(args)
        if root:
            cmd += ["--root", self.root]
        r = subprocess.run(cmd, cwd=cwd or self.world, env=self.env, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=TIMEOUT)
        self.assertNotIn("Traceback", r.stdout + r.stderr, "tool raised: %s" % r.stderr)
        return r

    def scan(self, *args, cwd=None):
        """Run a scan; return (result, findings, links, summary)."""
        r = self.run_tool(*args, cwd=cwd)
        lines = [l for l in (r.stdout + "\n" + r.stderr).splitlines() if l.strip()]
        findings = [m.groupdict() for m in map(FINDING.match, lines) if m]
        links = [m.groupdict() for m in map(LINK.match, lines) if m]
        out = [l for l in r.stdout.splitlines() if l.strip()]
        self.assertTrue(out, "no output; stderr: %s" % r.stderr)
        m = SUMMARY.match(out[-1])
        self.assertIsNotNone(m, "last output line is not the summary: %r\n%s" % (out[-1], r.stdout))
        summary = {k: int(v) for k, v in m.groupdict().items()}
        return r, findings, links, summary

    def assert_clean(self, *args):
        r, findings, links, summary = self.scan(*args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((findings, links), ([], []))
        self.assertEqual(summary["unresolved"], 0)
        self.assertEqual(summary["links"], 0)
        return summary

    def assert_one_finding(self, line, ref_id, item=None, reason=None, path=NOTES, args=()):
        r, findings, links, summary = self.scan(*args)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(len(findings), 1, r.stdout + r.stderr)
        self.assertEqual(links, [], r.stdout)
        self.assertEqual(summary["unresolved"], 1)
        f = findings[0]
        self.assertEqual((f["path"], int(f["line"])), (path, line), r.stdout)
        parts = REF_PARTS.match(f["ref"].strip())
        self.assertIsNotNone(parts, "unexpected ref text %r" % f["ref"])
        self.assertEqual((parts.group("id"), parts.group("item")), (ref_id, item), r.stdout)
        if reason is None:
            reason = "no such clause" if item is None else "no item (%s) directly under %s" % (item, ref_id)
        self.assertEqual(f["reason"], reason, r.stdout)
        return r


class TestCharterCheck(CharterCheckTest):

    # ----- criterion 1 -----

    # (form after the word, id, item, charter file, line removed to break it)
    FORMS = [
        ("2", "2", None, "02-invariants.md", "## 2. Invariants"),
        ("2.11", "2.11", None, "02-invariants.md", "2.11 **Git.** Rules for repositories."),
        ("2.11.7", "2.11.7", None, "02-invariants.md", "  - 2.11.7 **Commit messages.** Three parts:"),
        ("7.3.2a", "7.3.2a", None, "07-quota-pacing.md", "  - 7.3.2a **Profiles.** A glued letter."),
        ("2.11.7 c)", "2.11.7", "c", "02-invariants.md", "    - (c) summary"),
        ("2.11.7 (c)", "2.11.7", "c", "02-invariants.md", "    - (c) summary"),
        ("2.11.7(c)", "2.11.7", "c", "02-invariants.md", "    - (c) summary"),
        ("6.4.3 a: untrusted", "6.4.3", "a", "06-control-room.md", "    - (a) issues"),
        ("9.4.4 a, then", "9.4.4", "a", "09.4-delivery-phases.md", "  - (a) first order"),
        ("9.4.2 a lists", "9.4.2", "a", "09.4-delivery-phases.md", "  - (a) first phase"),
    ]

    def test_ac01_every_accepted_form_resolves_and_fails_when_removed(self):
        for body, ref_id, item, name, line in self.FORMS:
            with self.subTest(form=body):
                self.write_governance()
                self.write_notes(self.ref_line(body))
                summary = self.assert_clean()
                self.assertEqual(summary["refs"], 1)

                self.write_governance(charter={name: without(CHARTER[name], line)})
                self.assert_one_finding(4, ref_id, item)

    def test_ac01_removing_the_clause_of_an_item_reference_reports_no_such_clause(self):
        self.write_notes(self.ref_line("2.13.7 (a)"))
        self.write_governance(charter={"02-invariants.md": CHARTER["02-invariants.md"].replace(
            "  - 2.13.7 **Paths.** None are hard-coded.\n", "  - 2.13.7 **Paths.**\n    - (a) none\n")})
        self.assert_clean()
        self.write_governance(charter={"02-invariants.md": without(
            CHARTER["02-invariants.md"], "  - 2.13.7 **Paths.** None are hard-coded.")})
        r, findings, _, _ = self.scan()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(len(findings), 1, r.stdout)
        self.assertTrue(findings[0]["ref"].startswith("2.13.7"), r.stdout)
        self.assertEqual(findings[0]["reason"], "no such clause", r.stdout)

    # ----- criterion 2 -----

    LISTS = [
        ("3.2.4, 3.2.5", "3.2.5", "03.2-relay-order.md", "3.2.5 **Review after each stage.**"),
        ("3.2.4,3.2.5", "3.2.5", "03.2-relay-order.md", "3.2.5 **Review after each stage.**"),
        ("2.11 and 2.13.7", "2.13.7", "02-invariants.md", "  - 2.13.7 **Paths.** None are hard-coded."),
        ("10.13.2 to 10.13.4", "10.13.4", "10-definition-of-done.md", "10.13.4 **Third.**"),
        ("10.13.2–10.13.4", "10.13.4", "10-definition-of-done.md", "10.13.4 **Third.**"),
        ("10.13.2 – 10.13.4", "10.13.4", "10-definition-of-done.md", "10.13.4 **Third.**"),
    ]

    def test_ac02_lists_and_ranges_report_a_missing_second_item_on_its_own(self):
        for body, missing, name, line in self.LISTS:
            with self.subTest(form=body):
                self.write_governance()
                self.write_notes(self.ref_line(body))
                self.assert_clean()
                self.write_governance(charter={name: without(CHARTER[name], line)})
                self.assert_one_finding(4, missing)

    def test_ac02_range_checks_the_first_end_too(self):
        self.write_notes(self.ref_line("10.13.2 to 10.13.4"))
        self.write_governance(charter={"10-definition-of-done.md": without(
            CHARTER["10-definition-of-done.md"], "10.13.2 **First.**")})
        self.assert_one_finding(4, "10.13.2")

    # ----- criterion 3 -----

    def test_ac03_item_under_a_deeper_clause_does_not_satisfy_the_parent(self):
        self.write_notes(self.ref_line("9.7.7 (h)"))
        self.assert_clean()
        self.write_notes(self.ref_line("9.7 (h)"))
        self.assert_one_finding(4, "9.7", "h")

    # ----- criterion 4 -----

    def test_ac04_non_references_produce_no_finding(self):
        self.write_notes(
            "the %s 2.99 is lowercase" % WORD.lower(),
            "the %s's 2.99 rule" % WORD,
            "the %s (Section 2.99)" % WORD,
            "%s section 2.99 says" % WORD,
        )
        summary = self.assert_clean()
        self.assertEqual(summary["refs"], 0)

    def test_ac04_a_letter_followed_by_letters_is_a_word(self):
        self.write_notes("%s 9.3 responsibility" % WORD)
        summary = self.assert_clean()
        self.assertEqual(summary["refs"], 1)
        self.write_governance(charter={"09.3-shared-packages.md": without(
            CHARTER["09.3-shared-packages.md"], "### 9.3 Shared Packages")})
        self.assert_one_finding(4, "9.3")

    def test_s73_a_single_letter_word_is_read_as_an_item_and_fails_loudly(self):
        self.write_notes("%s 9.3 a review" % WORD)
        self.assert_one_finding(4, "9.3", "a")

    # ----- criterion 5 -----

    SOURCES = [
        ("heading, top level", "2", "02-invariants.md", "## 2. Invariants"),
        ("heading, subsection", "3.2", "03.2-relay-order.md", "### 3.2 Relay Order"),
        ("top-level clause line", "1.1.1", "01-ceo-interaction.md",
         "1.1.1 **Gate one.** The CEO approves the plan."),
        ("indented list clause line", "2.11.7", "02-invariants.md",
         "  - 2.11.7 **Commit messages.** Three parts:"),
        ("bolded id", "5.2.1", "05-sources.md", "- **5.2.1** A bolded id."),
        ("id and full stop", "5.3.1", "05-sources.md", "5.3.1. An id followed by a full stop."),
        ("glued letter", "7.3.2a", "07-quota-pacing.md", "  - 7.3.2a **Profiles.** A glued letter."),
    ]

    def test_ac05_each_clause_source_defines_its_id(self):
        for label, ref_id, name, line in self.SOURCES:
            with self.subTest(source=label):
                self.write_governance()
                self.write_notes(self.ref_line(ref_id))
                self.assert_clean()
                self.write_governance(charter={name: without(CHARTER[name], line)})
                self.assert_one_finding(4, ref_id)

    def test_ac05_glued_letter_id_is_not_its_parent(self):
        self.write_notes(self.ref_line("7.3.2a"))
        self.write_governance(charter={"07-quota-pacing.md": without(
            CHARTER["07-quota-pacing.md"], "  - 7.3.2 **Source of truth.**")})
        self.assert_clean()

    def test_ac05_the_index_defines_nothing(self):
        self.write_notes(self.ref_line("98.1"), self.ref_line("99"))
        r, findings, _, summary = self.scan()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(sorted((f["ref"].strip(), int(f["line"]), f["reason"]) for f in findings),
                         [("98.1", 4, "no such clause"), ("99", 5, "no such clause")])
        self.assertEqual(summary["unresolved"], 2)

    def test_ac05_a_duplicate_id_exits_1(self):
        self.write_notes(self.ref_line("2.11"))
        self.write_governance(charter={"10-definition-of-done.md":
                                       CHARTER["10-definition-of-done.md"] + "  - 2.11.7 **Again.**\n"})
        r = self.run_tool()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("2.11.7", r.stdout + r.stderr)

    # ----- criterion 6 -----

    def scope_fixture(self):
        lib = os.path.join(self.root, "claude-library")
        write(os.path.join(lib, ".gitignore"), "ignored.md\n")
        write(os.path.join(lib, "ignored.md"), "%s 2.91 ignored by git\n" % WORD)
        write(os.path.join(lib, "untracked.md"), "line one\n%s 2.92 untracked\n" % WORD)
        write(os.path.join(lib, "docs", "deep.md"), "%s 2.93 nested\n" % WORD)
        write_bytes(os.path.join(lib, "latin1.md"), ("caf\xe9 %s 2.94\n" % WORD).encode("latin-1"))
        write_bytes(os.path.join(lib, "nul.md"), ("%s 2.95\x00\n" % WORD).encode("ascii"))
        write(os.path.join(lib, "gone.md"), "%s 2.96 deleted\n" % WORD)
        self.git("-C", lib, "add", "gone.md", "docs/deep.md", ".gitignore")
        os.remove(os.path.join(lib, "gone.md"))
        operator = os.path.join(self.root, "operator")
        self.git("init", "-q", "-b", "main", operator)
        write(os.path.join(operator, "notes.md"), "%s 2.97 operator\n" % WORD)
        self.git("-C", operator, "add", "-A")
        write(os.path.join(self.root, "plain", "notes.md"), "%s 2.98 not a repository\n" % WORD)
        write(os.path.join(self.root, "loose.md"), "%s 2.99 at the root\n" % WORD)

    def test_ac06_scan_scope(self):
        self.scope_fixture()
        r, findings, links, summary = self.scan()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(links, [])
        self.assertEqual(sorted((f["path"], int(f["line"]), f["ref"].strip()) for f in findings),
                         [("claude-library/docs/deep.md", 1, "2.93"),
                          ("claude-library/untracked.md", 2, "2.92")], r.stdout)
        self.assertEqual(summary["unresolved"], 2)

    def test_ac06_file_arguments_limit_the_scan(self):
        self.scope_fixture()
        good = os.path.join("claude-library", "good.md")
        write(os.path.join(self.root, good), "%s 2.11 holds\n" % WORD)
        r, findings, links, summary = self.scan(good, cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((findings, summary["refs"]), ([], 1))

        r, findings, _, _ = self.scan("claude-library/docs/deep.md", cwd=self.root)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual([(f["path"], f["line"]) for f in findings], [("claude-library/docs/deep.md", "1")])

        r, findings, _, _ = self.scan("plain/notes.md", good, cwd=self.root)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual([(f["path"], f["ref"].strip()) for f in findings], [("plain/notes.md", "2.98")])

    # ----- criterion 7 -----

    def test_ac07_ignore_marker_skips_its_line_and_is_counted(self):
        self.write_notes(self.ref_line("2.11"), "%s 2.99 quoted broken %s" % (WORD, IGNORE))
        summary = self.assert_clean()
        self.assertEqual((summary["refs"], summary["ignored"]), (1, 1))

        self.write_notes(self.ref_line("2.11"), "%s 2.99 quoted broken %s" % (WORD, IGNORE),
                         self.ref_line("2.98"))
        self.assert_one_finding(6, "2.98")
        _, _, _, summary = self.scan()
        self.assertEqual(summary["ignored"], 1)

    # ----- criterion 8 -----

    def assert_one_link_problem(self, path, line, target_part):
        r, findings, links, summary = self.scan()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(findings, [], r.stdout)
        self.assertEqual(summary["links"], 1, r.stdout)
        self.assertEqual(len(links), 1, r.stdout)
        self.assertEqual((links[0]["path"], int(links[0]["line"])), (path, line), r.stdout)
        self.assertIn(target_part, links[0]["target"], r.stdout)

    # (governance doc, old text, new text, target part expected in the finding). Links to
    # section files stay intact, so each case is exactly one problem (not also "not linked").
    BROKEN_LINKS = [
        ("charter/README.md", "(../PUBLICATION_POLICY.md)", "(../GONE.md)", "GONE.md"),
        ("charter/README.md", "#11-the-two-gate-rule", "#11-no-such-rule", "#11-no-such-rule"),
        ("charter/README.md", "(../roadmap/README.md)", "(../roadmap/INDEX.md)", "INDEX.md"),
        ("roadmap/README.md", "(../charter/README.md)", "(../charter/NONE.md)", "NONE.md"),
        ("README.md", "(PUBLICATION_POLICY.md)", "(POLICY.md)", "POLICY.md"),
        ("STARLIGHT_MASTER_SPEC.md", "#1-ceo-interaction", "#1-ceo", "#1-ceo"),
        ("STARLIGHT_ROADMAP.md", "(roadmap/README.md)", "(roadmap/MISSING.md)", "MISSING.md"),
        # Slug rules (spec 7.5): near misses of the right slug fail.
        ("roadmap/README.md", "#phase-0--bootstrap-tooling", "#phase-0-bootstrap-tooling",
         "#phase-0-bootstrap-tooling"),
        ("charter/README.md", "#8-net-clean-architecture-functional-c-and-code-standards",
         "#8-.net-clean-architecture-functional-c-and-code-standards", "#8-.net"),
        ("charter/README.md", "#notes-1", "#notes-2", "#notes-2"),
    ]

    def test_ac08_link_problems_exit_1(self):
        for doc, old, new, target in self.BROKEN_LINKS:
            with self.subTest(doc=doc, link=new):
                self.write_governance()
                self.assert_clean()
                text = GOV_DOCS[doc]
                self.assertEqual(text.count(old), 1, "fixture text %r" % old)
                broken = text.replace(old, new)
                line = [i + 1 for i, l in enumerate(broken.split("\n")) if new in l][0]
                self.write_governance(docs={doc: broken})
                self.assert_one_link_problem("governance/" + doc, line, target)

    def test_ac08_slug_examples_resolve(self):
        # The base fixture links "8. .NET Clean Architecture, Functional C# and Code Standards",
        # "Phase 0 — Bootstrap Tooling", and the second of two "Notes" headings (notes-1).
        for doc, needle in (("charter/README.md", "#8-net-clean-architecture-functional-c-and-code-standards"),
                            ("roadmap/README.md", "#phase-0--bootstrap-tooling"),
                            ("charter/README.md", "#notes-1")):
            self.assertIn(needle, GOV_DOCS[doc])
        self.assert_clean()

    def test_ac08_section_file_not_linked_from_its_index(self):
        for folder, name, text in (("charter", "11-extra.md", "## 11. Extra\n\n11.1 **More.**\n"),
                                   ("roadmap", "phase-2-extra.md", "## Phase 2 — Extra\n")):
            with self.subTest(folder=folder):
                self.write_governance()
                path = os.path.join(self.gov, folder, name)
                write(path, text)
                r, findings, links, summary = self.scan()
                os.remove(path)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(findings, [], r.stdout)
                self.assertEqual(summary["links"], 1, r.stdout)
                self.assertEqual(len(links), 1, r.stdout)
                self.assertIn(name, links[0]["path"] + " " + links[0]["target"], r.stdout)

    def test_ac08_links_elsewhere_are_not_checked(self):
        self.write_notes("[gone](no-such-file.md) and [bad](../governance/README.md#nope)")
        self.assert_clean()

    # ----- criterion 9 -----

    def assert_exit_2(self, r):
        out = [l for l in (r.stdout + r.stderr).splitlines() if l.strip()]
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(len(out), 1, "expected one line, got: %r" % out)

    def test_ac09_errors_exit_2_with_one_line(self):
        empty = os.path.join(self.world, "empty-charter")
        write(os.path.join(empty, "README.md"), "## 2. In the index only\n\n2.1 **Index.**\n")
        write(os.path.join(empty, "01-prose.md"), "Prose with no clause.\n")
        cases = [
            ("missing root", ["--root", os.path.join(self.world, "no-such-root")]),
            ("missing charter", ["--root", self.root, "--charter", os.path.join(self.world, "no-such")]),
            ("no clause", ["--root", self.root, "--charter", empty]),
            ("where, missing root", ["--where", "2.11", "--root", os.path.join(self.world, "no-such-root")]),
            ("where, no clause", ["--where", "2.11", "--root", self.root, "--charter", empty]),
        ]
        for label, args in cases:
            with self.subTest(case=label):
                self.assert_exit_2(self.run_tool(*args, root=False))

    def test_ac09_git_failure_exits_2_with_one_line(self):
        broken = os.path.join(self.root, "broken")
        write(os.path.join(broken, ".git"), "gitdir: %s\n" % os.path.join(self.world, "no-such-gitdir"))
        self.assert_exit_2(self.run_tool())

    def test_ac09_usage_error_exits_2_without_traceback(self):
        r = self.run_tool("--no-such-option")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    # ----- criterion 10 -----

    def where(self, ref):
        r = self.run_tool("--where", ref)
        return r.returncode, r.stdout.strip()

    def test_ac10_where_prints_path_and_line(self):
        inv = CHARTER["02-invariants.md"]
        cases = [
            ("2.11.7", "02-invariants.md", line_of(inv, "  - 2.11.7 **Commit messages.** Three parts:")),
            ("2.11.7 c", "02-invariants.md", line_of(inv, "    - (c) summary")),
            ("2", "02-invariants.md", 1),
            ("3.2", "03.2-relay-order.md", 3),
            ("7.3.2a", "07-quota-pacing.md", 6),
            ("9.7.7 h", "09.7-hosting.md", 5),
        ]
        for ref, name, line in cases:
            with self.subTest(ref=ref):
                self.assertEqual(self.where(ref), (0, "governance/charter/%s:%d" % (name, line)))

    def test_ac10_where_unknown_exits_1(self):
        for ref in ("2.99", "2.11.7 z", "9.7 h", "98.1"):
            with self.subTest(ref=ref):
                code, _ = self.where(ref)
                self.assertEqual(code, 1)

    def test_ac10_check_changes_nothing_in_the_result(self):
        for label, lines in (("clean", [self.ref_line("2.11")]),
                             ("failing", [self.ref_line("2.11"), self.ref_line("2.99")])):
            with self.subTest(case=label):
                self.write_notes(*lines)
                plain = self.run_tool()
                checked = self.run_tool("--check")
                self.assertEqual((checked.returncode, checked.stdout), (plain.returncode, plain.stdout))
                self.assertEqual(plain.returncode, 0 if label == "clean" else 1)

    # ----- criterion 11 -----

    def test_ac11_read_only_and_private(self):
        self.scope_fixture()
        self.write_notes(self.ref_line("2.11"), self.ref_line("2.99"))
        self.write_governance(docs={"README.md": GOVERNANCE_README.replace(
            "(PUBLICATION_POLICY.md)", "(MISSING.md)")})
        before = hash_files(self.world)
        runs = [
            self.run_tool(),
            self.run_tool("--check"),
            self.run_tool("--where", "2.11.7"),
            self.run_tool("--where", "2.99"),
            self.run_tool(os.path.join(self.root, NOTES)),
            self.run_tool(NOTES, cwd=self.root),
        ]
        self.assertEqual(hash_files(self.world), before)
        self.assertEqual(runs[0].returncode, 1, runs[0].stdout)
        self.assertIn("MISSING.md", runs[0].stdout + runs[0].stderr)
        leaks = {self.world, self.tmp, self.root, os.path.realpath(self.root)}
        for r in runs[:4] + runs[5:]:
            for line in (r.stdout + r.stderr).splitlines():
                for leak in leaks:
                    self.assertNotIn(leak, line, "absolute path in output: %r" % line)


if __name__ == "__main__":
    unittest.main()
