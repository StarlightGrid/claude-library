"""Acceptance tests for tools/profile_lint.py (card 0.28, agent shell and reporting rules).

Run from the workspace root:

    python3 -m unittest discover -s claude-library/tests

Standard library only. The lint enforces three rules, so they do not live only
in these tests:

  (a) every profile in agents/ whose front matter `tools:` field lists Bash
      contains the exact pointer line POINTER. The lint reads the declared
      tools field; it never greps the body for "bash". Profiles without Bash
      need no pointer.
  (b) PLAYBOOK.md section 4 has a top-level numbered item whose text starts
      with **Shell rule** (bold), and that item itself contains the phrases
      "literal relative paths" and "session scratchpad". The phrases in any
      other item of section 4 do not count.
  (c) PLAYBOOK.md section 2 item 5 and agents/chief-of-staff.md each contain
      every status report marker in MARKERS.
  (d) PLAYBOOK.md section 2 item 5 and agents/chief-of-staff.md,
      agents/recruiter.md and agents/product-manager.md each contain the
      phrase INTERVIEW_PHRASE: every question to the operator is paired with
      a recommended answer.

The command line these tests pin (the GREEN stage builds it):

    python3 claude-library/tools/profile_lint.py [--library DIR]

DIR is a claude-library folder (default: the one the tool lives in). Exit 0
when every rule holds, 1 when any does not, and one line per problem on
standard output that names the file (agents/<name>.md or PLAYBOOK.md) and,
for a missing marker or phrase, the missing text itself. A profile with
missing or unclosed front matter is a problem line too (exit 1), never a
crash.

Locating text: a section is '## <n>.' up to the next '## ' heading; an item
is a top-level numbered line '<n>.' up to the next top-level numbered line.
Lines inside ``` fences never end a section or an item, so a template under
PLAYBOOK 2.5 may hold '## ' or 'N.' lines.

Fixture tests run the lint as a subprocess on a throwaway library built in a
new temporary folder. Live tests run it on the real claude-library and also
read the real files directly, so a RED run shows which document is missing
what. If the tool is missing, every lint test fails, so a missing tool can
never pass a test by accident.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

LIBRARY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOL = os.path.join(LIBRARY, "tools", "profile_lint.py")
TIMEOUT = 60

POINTER = "Shell commands follow the shell rule in PLAYBOOK section 4."
SHELL_PHRASES = ("literal relative paths", "session scratchpad")
MARKERS = (
    "########## - ",
    "Current Session",
    "Resets At",
    "Weekly Limits - All Models",
    "Recorded in START HERE",
    "Agents Dispatched",
    "Agent Cost",
    "Iteration Cost",
    "Card Cost",
    "Session Cost",
    "Next up",
    "Goal Summary",
)
INTERVIEW_PHRASE = "recommended answer"
INTERVIEW_PROFILES = ("chief-of-staff", "recruiter", "product-manager")
INTERVIEW_LINE = "Ask the operator one question at a time, each with a recommended answer."

# Card 0.29 (spec 0.29 criteria 8 to 11). Phrases are matched case-insensitively, outside code fences.
RELEASE_PHRASES = ("fast-forward", "never force-push", "merge commit", "only agent that moves `main`")
QA_FORBIDDEN = ("merges PRs", "Merge approved PRs")
QA_REQUIRED = "never moves main"
COS_PHRASES = ("`[release-operations]` for the merge", "never to the operator")
MERGING_HEADING = "### Merging into main"
AFTER_HEADING = "### After a card is merged"
MERGING_PHRASES = ("the operator never merges", "--push-gate main")
RELEASE_BODY = ("It is the only agent that moves `main`. Fast-forward only. It never makes a merge commit. "
                "Never force-push.")
QA_BODY = "Builds the release candidate on a throwaway integration branch; it never moves main."
COS_MERGE = ("When every gate has passed, route the card to `[release-operations]` for the merge, "
             "never to the operator.")
MERGING_BODY = ("The operator never merges. Run: python3 claude-library/tools/agent_env.py exec "
                "--push-gate main --agent '[release-operations]' --card <id> -- git -C <repo> push "
                "origin <branch>:main")


# ---------------------------------------------------------------- fixtures

def profile(name, tools, body):
    return (
        "---\n"
        "name: %s\n"
        "description: \"A fixture profile.\"\n"
        "tier: Fast\n"
        "tools: %s\n"
        "status: approved\n"
        "---\n"
        "\n"
        "# Fixture (`[%s]`)\n"
        "\n"
        "%s\n" % (name, tools, name, body)
    )


def status_block(markers=MARKERS):
    return "\n".join("- " + m + " here" for m in markers)


def item5_block(markers=MARKERS, interview=True):
    return status_block(markers) + ("\n- " + INTERVIEW_LINE if interview else "")


SHELL_ITEM = (
    "8. **Shell rule.** Use literal relative paths in every file-reading command. "
    "Put scratch files only in your session scratchpad."
)


def section6(merging=MERGING_BODY, order="merging-first"):
    merging_part = MERGING_HEADING + "\n\n" + merging + "\n"
    after_part = AFTER_HEADING + "\n\n1. Delete the branch.\n"
    if order == "merging-first":
        return "Only with approval.\n\n" + merging_part + "\n" + after_part
    if order == "after-first":
        return "Only with approval.\n\n" + after_part + "\n" + merging_part
    return "Only with approval.\n\n" + after_part   # no merging subsection


def playbook(section2_item5=None, section4_extra=None, section5_extra="", section6_text=None):
    item5 = item5_block() if section2_item5 is None else section2_item5
    extra4 = SHELL_ITEM if section4_extra is None else section4_extra
    return (
        "# Playbook\n"
        "\n"
        "## 1. Before you start\n"
        "\n"
        "1. Read the card.\n"
        "\n"
        "## 2. How a card moves\n"
        "\n"
        "1. Route the card.\n"
        "4. Nothing is pushed until the operator approves.\n"
        "5. **At every card boundary**, the orchestrator reports:\n"
        "\n"
        "%s\n"
        "\n"
        "6. **Prompts in a normal run.** None.\n"
        "\n"
        "## 3. Your stage\n"
        "\n"
        "1. Tests come first.\n"
        "\n"
        "## 4. Working in a repository\n"
        "\n"
        "1. One branch per card.\n"
        "\n"
        "%s\n"
        "\n"
        "## 5. Committing\n"
        "\n"
        "1. Scan first.\n"
        "%s\n"
        "\n"
        "## 6. Pushing\n"
        "\n"
        "%s" % (item5, extra4, section5_extra, section6() if section6_text is None else section6_text)
    )


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def run_lint(library):
    return subprocess.run(
        [sys.executable, TOOL, "--library", library],
        capture_output=True, text=True, timeout=TIMEOUT)


def front_tools(text):
    """The tools declared in a profile's front matter (test-side reader for the live checks)."""
    if not text.startswith("---\n"):
        return []
    end = text.find("\n---\n", 4)
    if end < 0:
        return []
    for line in text[4:end].splitlines():
        if line.startswith("tools:"):
            return [t.strip() for t in line.split(":", 1)[1].split(",") if t.strip()]
    return []


def section(text, number):
    """Body of '## <number>.' up to the next '## ' heading; fenced lines never end it."""
    lines = text.splitlines()
    out, inside, fence = [], False, False
    for line in lines:
        if line.strip().startswith("```"):
            fence = not fence
        elif not fence and line.startswith("## "):
            if inside:
                break
            inside = line.startswith("## %d." % number)
            continue
        if inside:
            out.append(line)
    return "\n".join(out)


def list_item(text, number):
    """Top-level numbered item '<number>.' in a section, up to the next top-level item."""
    return items(text).get(number, "")


def items(text):
    """{number: text} for every top-level numbered item; fenced lines never start one."""
    out, current, fence = {}, None, False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            fence = not fence
        elif not fence:
            head = line.split(" ", 1)[0]
            if head.endswith(".") and head[:-1].isdigit():
                current = int(head[:-1])
                out[current] = []
        if current is not None:
            out[current].append(line)
    return {n: "\n".join(v) for n, v in out.items()}


def shell_rule_items(text):
    """Top-level items of a section whose text starts with **Shell rule** (bold)."""
    found = []
    for body in items(text).values():
        first = body.split(" ", 1)[1] if " " in body else ""
        if first.startswith("**Shell rule"):
            found.append(body)
    return found


# ---------------------------------------------------------------- fixture tests

class FixtureLibrary(unittest.TestCase):
    """A good throwaway library; each test breaks one thing."""

    maxDiff = None

    def setUp(self):
        self.assertTrue(os.path.isfile(TOOL), "tools/profile_lint.py does not exist yet")
        self.lib = os.path.realpath(tempfile.mkdtemp(prefix="plint-"))
        self.addCleanup(shutil.rmtree, self.lib, True)
        self.profiles = {
            "chief-of-staff": profile("chief-of-staff", "Read, Grep, Glob, Bash",
                                      POINTER + "\n\n## Status report\n\n" + status_block()
                                      + "\n\n" + INTERVIEW_LINE + "\n\n" + COS_MERGE),
            "shell-user": profile("shell-user", "Read, Grep, Glob, Write, Edit, Bash", POINTER),
            "release-operations": profile("release-operations", "Read, Grep, Glob, Bash",
                                          POINTER + "\n\n" + RELEASE_BODY),
            "quality-assurance": profile("quality-assurance", "Read, Grep, Glob, Bash",
                                         POINTER + "\n\n" + QA_BODY),
            "no-shell": profile("no-shell", "Read, Grep, Glob, Write, Edit", "Writes prose only."),
            "recruiter": profile("recruiter", "Read, Grep, Glob, Write, Edit", INTERVIEW_LINE),
            "product-manager": profile("product-manager", "Read, Grep, Glob, Write, Edit", INTERVIEW_LINE),
        }
        self.playbook = playbook()

    def build(self):
        for name, text in self.profiles.items():
            write(os.path.join(self.lib, "agents", name + ".md"), text)
        write(os.path.join(self.lib, "PLAYBOOK.md"), self.playbook)

    def lint(self):
        self.build()
        return run_lint(self.lib)

    def assertClean(self, r):
        self.assertEqual(r.returncode, 0, "lint failed on a good library:\n" + r.stdout + r.stderr)

    def assertProblem(self, r, *needles):
        self.assertEqual(r.returncode, 1, "lint did not fail:\n" + r.stdout + r.stderr)
        for n in needles:
            self.assertIn(n, r.stdout, "problem output does not name %r:\n%s" % (n, r.stdout))

    # (a) pointer line, keyed on the declared tools field

    def test_a01_good_library_passes(self):
        self.assertClean(self.lint())

    def test_a02_bash_profile_without_pointer_fails(self):
        self.profiles["shell-user"] = profile("shell-user", "Read, Grep, Glob, Write, Edit, Bash", "No pointer here.")
        self.assertProblem(self.lint(), "agents/shell-user.md")

    def test_a03_bash_profile_pointer_must_be_exact(self):
        near = POINTER.replace("section 4.", "section 5.")
        self.profiles["shell-user"] = profile("shell-user", "Read, Grep, Glob, Write, Edit, Bash", near)
        self.assertProblem(self.lint(), "agents/shell-user.md")

    def test_a04_bash_profile_pointer_must_be_its_own_line(self):
        inline = "Remember: " + POINTER + " Also other text."
        self.profiles["shell-user"] = profile("shell-user", "Read, Grep, Glob, Write, Edit, Bash", inline)
        self.assertProblem(self.lint(), "agents/shell-user.md")

    def test_a05_profile_without_bash_needs_no_pointer(self):
        # no-shell has no pointer in the good library; it passes (a01). Its body may even talk about bash.
        self.profiles["no-shell"] = profile("no-shell", "Read, Grep, Glob, Write, Edit",
                                            "Never run Bash or bash commands; you have no shell.")
        self.assertClean(self.lint())

    def test_a06_lint_reads_tools_field_not_body(self):
        # Bash declared, body never mentions a shell: a grep for "bash" in the body would miss it.
        self.profiles["quiet-shell"] = profile("quiet-shell", "Read, Bash", "Reviews files.")
        self.assertProblem(self.lint(), "agents/quiet-shell.md")

    def test_a07_bash_mentioned_outside_tools_field_does_not_count(self):
        text = profile("no-shell", "Read, Grep", "Reads only.").replace(
            "status: approved\n", "status: approved\nnotes: \"Bash is not allowed here\"\n")
        self.profiles["no-shell"] = text
        self.assertClean(self.lint())

    def test_a08_every_missing_pointer_is_reported(self):
        self.profiles["shell-user"] = profile("shell-user", "Read, Bash", "No pointer.")
        self.profiles["quiet-shell"] = profile("quiet-shell", "Bash", "No pointer either.")
        self.assertProblem(self.lint(), "agents/shell-user.md", "agents/quiet-shell.md")

    # (b) PLAYBOOK section 4 shell rule

    def test_b01_missing_shell_rule_item_fails(self):
        self.playbook = playbook(section4_extra="2. Check git status.")
        self.assertProblem(self.lint(), "PLAYBOOK.md", "Shell rule")

    def test_b02_shell_rule_without_literal_relative_paths_fails(self):
        self.playbook = playbook(section4_extra=SHELL_ITEM.replace("literal relative paths", "plain paths"))
        self.assertProblem(self.lint(), "PLAYBOOK.md", "literal relative paths")

    def test_b03_shell_rule_without_session_scratchpad_fails(self):
        self.playbook = playbook(section4_extra=SHELL_ITEM.replace("session scratchpad", "temporary folder"))
        self.assertProblem(self.lint(), "PLAYBOOK.md", "session scratchpad")

    def test_b04_shell_rule_outside_section_4_does_not_count(self):
        self.playbook = playbook(section4_extra="2. Check git status.", section5_extra=SHELL_ITEM)
        self.assertProblem(self.lint(), "PLAYBOOK.md", "Shell rule")

    def test_b05_phrase_in_another_section_4_item_does_not_count(self):
        # The real section 4 item 7 already says "literal relative paths"; it must not satisfy the Shell rule item.
        self.playbook = playbook(section4_extra=(
            "7. **Use literal relative paths in every file-reading command.**\n"
            + SHELL_ITEM.replace("literal relative paths", "plain paths")))
        self.assertProblem(self.lint(), "PLAYBOOK.md", "literal relative paths")

    def test_b06_shell_rule_must_lead_a_numbered_item_in_bold(self):
        # "Shell rule" mid-sentence, or not bold, is not the Shell rule item.
        for text in ("2. Follow the **Shell rule**: literal relative paths, session scratchpad.",
                     "8. Shell rule. Use literal relative paths and your session scratchpad.",
                     "**Shell rule.** Use literal relative paths and your session scratchpad."):
            with self.subTest(text=text):
                self.playbook = playbook(section4_extra=text)
                self.assertProblem(self.lint(), "PLAYBOOK.md", "Shell rule")

    def test_b07_shell_rule_item_with_continuation_lines_passes(self):
        # The item may run over several lines and hold a sub-list; the phrases may sit in any of them.
        self.playbook = playbook(section4_extra=(
            "8. **Shell rule.** For every file-reading command:\n"
            "   - use literal relative paths;\n"
            "   - keep scratch files in your session scratchpad."))
        self.assertClean(self.lint())

    def test_b08_two_shell_rule_items_fail(self):
        # Exactly one Shell rule item: a second one, even a complete one, is a problem.
        self.playbook = playbook(section4_extra=SHELL_ITEM + "\n" + SHELL_ITEM.replace("8. ", "9. ", 1))
        self.assertProblem(self.lint(), "PLAYBOOK.md")

    # (e) malformed profiles are reported, never a crash

    def test_e01_profile_without_front_matter_is_a_problem(self):
        self.profiles["broken"] = "# Broken\n\nNo front matter at all.\n"
        r = self.lint()
        self.assertProblem(r, "agents/broken.md")
        self.assertNotIn("Traceback", r.stderr)

    def test_e02_profile_with_unclosed_front_matter_is_a_problem(self):
        self.profiles["broken"] = "---\nname: broken\ntools: Read, Bash\n\n# Broken\n\n" + POINTER + "\n"
        r = self.lint()
        self.assertProblem(r, "agents/broken.md")
        self.assertNotIn("Traceback", r.stderr)

    # (f) fenced templates do not cut a section or an item short

    def test_f01_fenced_template_in_playbook_2_5_passes(self):
        template = (
            "```\n"
            "## Status\n"
            "1. first line of the template\n"
            "6. a numbered line that is not item 6\n"
            "```\n")
        self.playbook = playbook(section2_item5=template + item5_block())
        self.assertClean(self.lint())

    # (c) status report markers

    def test_c01_each_marker_missing_from_playbook_2_5_fails(self):
        for marker in MARKERS:
            with self.subTest(marker=marker):
                block = item5_block([m for m in MARKERS if m != marker])
                self.playbook = playbook(section2_item5=block)
                self.assertProblem(self.lint(), "PLAYBOOK.md", marker)

    def test_c02_markers_elsewhere_in_playbook_do_not_count(self):
        # Markers moved out of section 2 item 5 into section 5: still a problem.
        self.playbook = playbook(section2_item5="- " + INTERVIEW_LINE, section5_extra=status_block())
        self.assertProblem(self.lint(), "PLAYBOOK.md", "Goal Summary")

    def test_c03_each_marker_missing_from_chief_of_staff_fails(self):
        for marker in MARKERS:
            with self.subTest(marker=marker):
                block = status_block([m for m in MARKERS if m != marker])
                self.profiles["chief-of-staff"] = profile(
                    "chief-of-staff", "Read, Grep, Glob, Bash", POINTER + "\n\n" + block + "\n\n" + INTERVIEW_LINE)
                self.assertProblem(self.lint(), "agents/chief-of-staff.md", marker)

    # (d) interview style: every question to the operator carries a recommended answer

    def test_d01_playbook_2_5_without_recommended_answer_fails(self):
        self.playbook = playbook(section2_item5=item5_block(interview=False))
        self.assertProblem(self.lint(), "PLAYBOOK.md", INTERVIEW_PHRASE)

    def test_d02_recommended_answer_elsewhere_in_playbook_does_not_count(self):
        # The real PLAYBOOK already says it in section 9; that must not satisfy 2.5.
        self.playbook = playbook(section2_item5=item5_block(interview=False),
                                 section5_extra="2. " + INTERVIEW_LINE)
        self.assertProblem(self.lint(), "PLAYBOOK.md", INTERVIEW_PHRASE)

    def test_d03_each_interview_profile_without_recommended_answer_fails(self):
        for name in INTERVIEW_PROFILES:
            with self.subTest(profile=name):
                saved = self.profiles[name]
                self.profiles[name] = saved.replace(INTERVIEW_LINE, "Ask the operator when unsure.")
                self.assertNotIn(INTERVIEW_PHRASE, self.profiles[name])
                self.assertProblem(self.lint(), "agents/%s.md" % name, INTERVIEW_PHRASE)
                self.profiles[name] = saved

    def test_d04_other_profiles_need_no_recommended_answer(self):
        # shell-user and no-shell carry no interview line in the good library.
        self.assertNotIn(INTERVIEW_PHRASE, self.profiles["shell-user"] + self.profiles["no-shell"])
        self.assertClean(self.lint())


    # (e) card 0.29: agents own merges (spec 0.29 criteria 8 to 11)

    def test_g01_release_operations_missing_each_phrase_fails(self):
        for phrase in RELEASE_PHRASES:
            with self.subTest(phrase):
                body = RELEASE_BODY.replace(phrase, "xxxx").replace(phrase.capitalize(), "Xxxx")
                body = body.replace("Fast-forward", "Xxxx") if phrase == "fast-forward" else body
                body = body.replace("Never force-push", "Xxxx") if phrase == "never force-push" else body
                body = body.replace("only agent that moves `main`", "xxxx") if phrase.startswith("only") else body
                self.assertNotIn(phrase, body.lower())
                self.profiles["release-operations"] = profile("release-operations", "Read, Grep, Glob, Bash",
                                                              POINTER + "\n\n" + body)
                self.assertProblem(self.lint(), "agents/release-operations.md", phrase)

    def test_g02_release_operations_phrases_are_case_insensitive(self):
        body = RELEASE_BODY.upper()
        self.profiles["release-operations"] = profile("release-operations", "Read, Grep, Glob, Bash",
                                                      POINTER + "\n\n" + body)
        self.assertClean(self.lint())

    def test_g03_release_operations_phrases_inside_a_code_fence_do_not_count(self):
        fenced = "```\n" + RELEASE_BODY + "\n```"
        self.profiles["release-operations"] = profile("release-operations", "Read, Grep, Glob, Bash",
                                                      POINTER + "\n\n" + fenced)
        r = self.lint()
        self.assertProblem(r, "agents/release-operations.md")
        for phrase in RELEASE_PHRASES:
            self.assertIn(phrase, r.stdout)

    def test_g04_missing_release_operations_profile_is_a_problem(self):
        del self.profiles["release-operations"]
        self.assertProblem(self.lint(), "agents/release-operations.md")

    def test_g05_quality_assurance_forbidden_wording_fails(self):
        for phrase in QA_FORBIDDEN:
            with self.subTest(phrase):
                self.profiles["quality-assurance"] = profile("quality-assurance", "Read, Grep, Glob, Bash",
                                                             POINTER + "\n\n" + QA_BODY + " It " + phrase + ".")
                self.assertProblem(self.lint(), "agents/quality-assurance.md", phrase)

    def test_g06_quality_assurance_forbidden_wording_is_case_insensitive(self):
        self.profiles["quality-assurance"] = profile("quality-assurance", "Read, Grep, Glob, Bash",
                                                     POINTER + "\n\n" + QA_BODY + " It MERGES PRS.")
        self.assertProblem(self.lint(), "agents/quality-assurance.md", "merges PRs")

    def test_g07_quality_assurance_without_never_moves_main_fails(self):
        self.profiles["quality-assurance"] = profile("quality-assurance", "Read, Grep, Glob, Bash",
                                                     POINTER + "\n\nBuilds the release candidate.")
        self.assertProblem(self.lint(), "agents/quality-assurance.md", QA_REQUIRED)

    def test_g08_missing_quality_assurance_profile_is_a_problem(self):
        del self.profiles["quality-assurance"]
        self.assertProblem(self.lint(), "agents/quality-assurance.md")

    def test_g09_chief_of_staff_missing_each_merge_phrase_fails(self):
        for phrase in COS_PHRASES:
            with self.subTest(phrase):
                cos = self.profiles["chief-of-staff"]
                self.profiles["chief-of-staff"] = cos.replace(phrase, "xxxx")
                self.assertNotIn(phrase, self.profiles["chief-of-staff"])
                self.assertProblem(self.lint(), "agents/chief-of-staff.md", phrase)
                self.profiles["chief-of-staff"] = cos

    def test_h01_playbook_without_merging_heading_fails(self):
        self.playbook = playbook(section6_text=section6(order="none"))
        self.assertProblem(self.lint(), "PLAYBOOK.md", "Merging into main")

    def test_h02_merging_heading_after_the_after_merged_heading_fails(self):
        self.playbook = playbook(section6_text=section6(order="after-first"))
        self.assertProblem(self.lint(), "PLAYBOOK.md", "Merging into main")

    def test_h03_merging_subsection_missing_each_phrase_fails(self):
        for phrase in MERGING_PHRASES:
            with self.subTest(phrase):
                self.playbook = playbook(section6_text=section6(merging=MERGING_BODY.replace(
                    phrase, "xxxx").replace(phrase.capitalize(), "Xxxx")))
                self.assertProblem(self.lint(), "PLAYBOOK.md", phrase)

    def test_h04_phrases_in_another_subsection_do_not_count(self):
        text = section6(merging="Nothing to see here.") + "\n" + MERGING_BODY + "\n"
        self.playbook = playbook(section6_text=text)
        r = self.lint()
        self.assertProblem(r, "PLAYBOOK.md")
        for phrase in MERGING_PHRASES:
            self.assertIn(phrase, r.stdout)

    def test_h05_merging_phrases_may_start_a_sentence(self):
        self.playbook = playbook(section6_text=section6())     # "The operator never merges." is capitalised
        self.assertClean(self.lint())

    def test_h06_merging_heading_in_a_code_fence_does_not_count(self):
        text = "Only with approval.\n\n```\n" + MERGING_HEADING + "\n" + MERGING_BODY + "\n```\n\n" \
            + AFTER_HEADING + "\n\n1. Delete the branch.\n"
        self.playbook = playbook(section6_text=text)
        self.assertProblem(self.lint(), "PLAYBOOK.md", "Merging into main")


# ---------------------------------------------------------------- helper self-tests

class Helpers(unittest.TestCase):
    """The test-side readers the live tests use. These need no lint and pass on their own."""

    def test_e03_test_helper_tolerates_malformed_front_matter(self):
        # Test-side reader, so the live checks cannot crash on a broken profile either.
        self.assertEqual(front_tools("# no front matter\n"), [])
        self.assertEqual(front_tools("---\ntools: Bash\nno close\n"), [])

    def test_f02_test_helpers_skip_fenced_lines(self):
        text = ("## 2. Moves\n\n5. Item five:\n```\n## Not a heading\n6. not an item\n```\n"
                "- tail of five\n6. Item six.\n\n## 3. Next\n")
        five = list_item(section(text, 2), 5)
        self.assertIn("tail of five", five)
        self.assertNotIn("Item six", five)


# ---------------------------------------------------------------- live tests

class LiveLibrary(unittest.TestCase):
    """The real claude-library meets the rules. Read-only."""

    maxDiff = None

    def read(self, rel):
        with open(os.path.join(LIBRARY, rel), encoding="utf-8") as f:
            return f.read()

    def test_live01_lint_passes_on_real_library(self):
        self.assertTrue(os.path.isfile(TOOL), "tools/profile_lint.py does not exist yet")
        r = run_lint(LIBRARY)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_live02_every_bash_profile_has_pointer(self):
        folder = os.path.join(LIBRARY, "agents")
        missing, bash_profiles = [], 0
        for fn in sorted(os.listdir(folder)):
            if not fn.endswith(".md"):
                continue
            text = self.read(os.path.join("agents", fn))
            if "Bash" not in front_tools(text):
                continue
            bash_profiles += 1
            if POINTER not in [line.strip() for line in text.splitlines()]:
                missing.append(fn)
        self.assertGreater(bash_profiles, 0)
        self.assertEqual(missing, [], "Bash profiles without the shell rule pointer")

    def test_live03_playbook_section_4_shell_rule(self):
        hits = shell_rule_items(section(self.read("PLAYBOOK.md"), 4))
        self.assertEqual(len(hits), 1, "PLAYBOOK section 4 needs exactly one item starting with **Shell rule**")
        for phrase in SHELL_PHRASES:
            self.assertIn(phrase, hits[0], "the Shell rule item lacks %r" % phrase)

    def test_live04_playbook_2_5_status_markers(self):
        item = list_item(section(self.read("PLAYBOOK.md"), 2), 5)
        self.assertTrue(item.strip(), "PLAYBOOK section 2 has no item 5")
        missing = [m for m in MARKERS if m not in item]
        self.assertEqual(missing, [], "PLAYBOOK 2.5 lacks status markers")

    def test_live06_playbook_2_5_recommended_answer(self):
        item = list_item(section(self.read("PLAYBOOK.md"), 2), 5)
        self.assertIn(INTERVIEW_PHRASE, item, "PLAYBOOK 2.5 lacks the interview-style rule")

    def test_live07_interview_profiles_recommended_answer(self):
        missing = [n for n in INTERVIEW_PROFILES
                   if INTERVIEW_PHRASE not in self.read(os.path.join("agents", n + ".md"))]
        self.assertEqual(missing, [], "profiles without the interview-style rule")

    def test_live05_chief_of_staff_status_markers(self):
        text = self.read(os.path.join("agents", "chief-of-staff.md"))
        missing = [m for m in MARKERS if m not in text]
        self.assertEqual(missing, [], "chief-of-staff.md lacks status markers")

    # card 0.29: the real files carry the merge rules (spec 0.29 criteria 8 to 11)

    @staticmethod
    def prose(text):
        out, fence = [], False
        for line in text.splitlines():
            if line.strip().startswith("```"):
                fence = not fence
            elif not fence:
                out.append(line)
        return "\n".join(out).lower()

    def test_live08_release_operations_owns_the_merge(self):
        text = self.prose(self.read(os.path.join("agents", "release-operations.md")))
        missing = [x for x in RELEASE_PHRASES if x.lower() not in text]
        self.assertEqual(missing, [], "release-operations.md lacks the merge rules")

    def test_live09_quality_assurance_no_longer_merges(self):
        text = self.prose(self.read(os.path.join("agents", "quality-assurance.md")))
        self.assertEqual([x for x in QA_FORBIDDEN if x.lower() in text], [], "quality-assurance.md still merges")
        self.assertIn(QA_REQUIRED, text)

    def test_live10_chief_of_staff_routes_the_merge_to_release_operations(self):
        text = self.prose(self.read(os.path.join("agents", "chief-of-staff.md")))
        self.assertEqual([x for x in COS_PHRASES if x.lower() not in text], [])

    def test_live11_playbook_has_the_merging_subsection(self):
        text = self.read("PLAYBOOK.md")
        sec = section(text, 6)
        self.assertIn(MERGING_HEADING, sec, "PLAYBOOK section 6 has no '### Merging into main'")
        self.assertIn(AFTER_HEADING, sec)
        self.assertLess(sec.index(MERGING_HEADING), sec.index(AFTER_HEADING))
        body = sec[sec.index(MERGING_HEADING) + len(MERGING_HEADING):sec.index(AFTER_HEADING)].lower()
        for phrase in MERGING_PHRASES:
            self.assertIn(phrase, body)

    # card 0.31: the merge order of spec 0.31 section 5.1 (criterion 22). Backticks are dropped before matching,
    # so `switch main` and switch main are the same; the commands may sit in code fences, so fences count.
    MERGE_PHRASES = ("fetch origin main:main", "never switch main while", "request sync-agents",
                     "request prune-branch-sections", "git_guard.py check", "sync_agents.py --check")
    OLD_MERGE_STEP = "merge --ff-only origin/main"
    MERGE_ORDER = ("fetch origin main:main", "rev-parse main origin/main head", "request prune-branch-sections",
                   "request sync-agents")

    @staticmethod
    def plain(text):
        return text.replace("`", "").lower()

    # Card 0.31 review fixup: `merge --ff-only origin/main` may stay in an explicit recovery or stop-rule sentence
    # (spec 5.3 itself names it as the operator's way out), but not as a merge step. A merge step is a numbered or
    # bulleted line, a fenced command line, or the old PLAYBOOK paragraph "fast-forward local main with ...". A line
    # that holds one of RECOVERY_MARKERS is a recovery or stop-rule sentence. The order is read from the step
    # list (numbered lines and fenced lines), so an earlier mention of `request sync-agents` in a stop rule
    # cannot move a step.
    RECOVERY_MARKERS = ("stop", "never", "recover", "if ", "when ", "behind", "stale")
    LIST_ITEM = re.compile(r"^\s*(\d+[.)]|[-*])\s")
    OLD_STEP_PROSE = re.compile(r"fast-forward local main with .*merge --ff-only origin/main")

    def step_lines(self, text, numbered_only=False):
        """(lines that are steps, in order). Fenced lines count as steps."""
        out, fence = [], False
        for line in text.splitlines():
            if line.strip().startswith("```"):
                fence = not fence
                continue
            plain = self.plain(line)
            if fence:
                out.append(plain)
            elif re.match(r"^\s*\d+[.)]\s", line) or (not numbered_only and self.LIST_ITEM.match(line)):
                out.append(plain)
        return out

    def merge_step_uses_the_old_form(self, text):
        fence, found = False, []
        for line in text.splitlines():
            if line.strip().startswith("```"):
                fence = not fence
                continue
            plain = self.plain(line)
            if self.OLD_MERGE_STEP not in plain:
                continue
            recovery = any(m in plain for m in self.RECOVERY_MARKERS)
            if fence or self.OLD_STEP_PROSE.search(plain) and not recovery or \
                    self.LIST_ITEM.match(line) and not recovery:
                found.append(plain.strip())
        return found

    def assert_merge_order(self, text, where):
        whole = self.plain(text)
        missing = [x for x in self.MERGE_PHRASES if x not in whole]
        self.assertEqual(missing, [], "%s lacks the 0.31 merge steps" % where)
        self.assertEqual(self.merge_step_uses_the_old_form(text), [],
                         "%s still has merge --ff-only origin/main as a merge step" % where)
        steps = "\n".join(self.step_lines(text))
        missing = [x for x in self.MERGE_ORDER if x not in steps]
        self.assertEqual(missing, [], "%s: these are not in the step list (numbered, bulleted or fenced lines): %s"
                         % (where, missing))
        at = [steps.index(x) for x in self.MERGE_ORDER]
        self.assertEqual(at, sorted(at), "%s: the steps are out of order (fetch, rev-parse, prune, sync)" % where)
        self.assertGreater(steps.rindex("git_guard.py check"), at[-1],
                           "%s: the guard check does not come after the sync request" % where)

    def test_live12a_the_old_form_is_forbidden_only_as_a_merge_step(self):
        step = "5. After the push, fast-forward local `main` with `git -C <repo> merge --ff-only origin/main`.\n"
        prose = ("Old way: fast-forward local `main` with `git -C <repo> merge --ff-only origin/main`, then clean up.\n")
        fenced = "```sh\ngit -C <repo> merge --ff-only origin/main\n```\n"
        ok = ("- If `main` is behind and the merge is done, the operator may run `git -C <repo> merge --ff-only "
              "origin/main`.\nStop rule: never run request sync-agents before the push.\n")
        for label, text, bad in (("a numbered step", step, True), ("old prose", prose, True), ("a fence", fenced, True),
                                 ("a recovery bullet", ok, False)):
            with self.subTest(label):
                self.assertEqual(bool(self.merge_step_uses_the_old_form(text)), bad)

    def test_live12b_an_earlier_stop_rule_mention_does_not_move_a_step(self):
        steps = ("Stop rules: if request sync-agents says refused, stop.\n\n1. fetch origin main:main\n"
                 "2. rev-parse main origin/main HEAD\n3. request prune-branch-sections <repo>\n"
                 "4. request sync-agents, then sync_agents.py --check\n5. git_guard.py check <repo>\n"
                 "Never switch main while main is behind.\n")
        self.assert_merge_order(steps, "a fixture")
        swapped = steps.replace("3. request prune-branch-sections <repo>\n4. request sync-agents, then sync_agents.py --check",
                                "3. request sync-agents, then sync_agents.py --check\n4. request prune-branch-sections <repo>")
        with self.assertRaises(AssertionError):
            self.assert_merge_order(swapped, "a fixture")

    def test_live12_release_operations_has_the_0_31_merge_order(self):
        self.assert_merge_order(self.read(os.path.join("agents", "release-operations.md")), "release-operations.md")

    def test_live13_playbook_section_6_has_the_same_order(self):
        self.assert_merge_order(section(self.read("PLAYBOOK.md"), 6), "PLAYBOOK section 6")


if __name__ == "__main__":
    unittest.main()
