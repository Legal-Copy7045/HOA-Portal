"""CHANGELOG.md follows one formal layout (docs/claude/development.md, Release notes).

Each release section: a `## X.Y.Z — YYYY-MM-DD` heading, a one-sentence summary,
any `Action needed:` bullets, then `###` groups from a fixed list in a fixed
order. The notes are read by the people who install the portal, so they carry no
internal working notes: no conversation quotes, decision numbers, migration
names, issue or pull request numbers, review finding codes or tool names from
the build process.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GROUPS = ["Added", "Changed", "Removed", "Fixed", "Security", "Maintenance"]
# The first three milestones were numbered after the fact and carry no date.
UNDATED = {"0.1.0", "0.2.0", "0.3.0"}

# Words that belong in working notes, never in release notes.
INTERNAL = {
    "a quoted request": re.compile(
        r"\((?:the )?owner(?: \d{4}-|:|, \d{4}|'s (?:ask|choice|request|report|decision)\b)"
        r"|\bowner: \"",
        re.I,
    ),
    "a person's name from the project": re.compile(r"\bSteve\b"),
    "a decision number": re.compile(r"\bD-[A-Z]{2,}[A-Z0-9-]*\b|[(;,] ?D\d{1,3}[a-z]?\b"),
    "a migration name": re.compile(
        r"\b(?:accounts|analytics|arc|audit|community|compliance|comms|core|documents|governance"
        r"|ledger|operations|payments|reports) 0\d{3}\b"
    ),
    "an issue or pull request number": re.compile(
        r"[(,;] ?#\d+\b(?! (?:window )?envelope)|\b(?:in|issue|issues) #\d+\b"
        r"|\bPR \d+\b|\bpull request \d+\b",
        re.I,
    ),
    "a review finding code": re.compile(r"\b(?:BUG|SEC|EXP|SIR|MAN|UNIT|SCN)-\d+\b"),
    "a review file": re.compile(r"regression/(?:reviews|waivers)"),
    "a build-process tool name": re.compile(
        r"\b(?:Aikido|CodeRabbit|Bruce)\b|\bcatch-up (?:release|issue|builder|item)", re.I
    ),
}


def _sections():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    parts = re.split(r"(?m)^(?=## )", text)
    return parts[0], parts[1:]


def _id(section):
    return section.split("\n", 1)[0][3:].split(" ")[0]


SECTIONS = _sections()[1]


def test_the_preamble_names_the_groups_in_order():
    preamble, _ = _sections()
    assert ", ".join(GROUPS) in preamble


def _layout_problem(section):
    """None when a release section follows the layout, else what is wrong."""
    try:
        _check_layout(section)
    except AssertionError as e:
        return f"{_id(section)}: {e}"
    return None


def _check_layout(section):
    lines = section.rstrip("\n").split("\n")
    heading = re.fullmatch(
        r"## (?:(\d+\.\d+\.\d+)(?: \u2014 \d{4}-\d{2}-\d{2})?|Unreleased)", lines[0]
    )
    assert heading, lines[0]
    if heading.group(1) and heading.group(1) not in UNDATED:
        assert "\u2014" in lines[0], f"the heading carries its date: {lines[0]}"
    body = [line for line in lines[1:] if line.strip()]
    assert body and not body[0].startswith(("#", "- ")), "a short summary comes first"
    assert not body[0].lower().startswith("action needed"), (
        "the summary is not an Action needed line"
    )
    groups, bullets = [], {}
    for line in body[1:]:
        if line.startswith("### "):
            groups.append(line[4:])
            bullets[line[4:]] = 0
        elif line.startswith("- "):
            if groups:
                assert not line.lower().startswith("- action needed"), (
                    f"Action needed in a group: {line[:60]}"
                )
                bullets[groups[-1]] += 1
            else:
                assert line.startswith("- Action needed: "), f"before the groups: {line[:60]}"
        else:
            raise AssertionError(f"plain text after the summary: {line[:60]}")
    assert all(bullets.values()), f"a group heading without bullets: {bullets}"
    assert all(g in GROUPS for g in groups), groups
    assert groups == sorted(groups, key=GROUPS.index), "groups are in the fixed order, each once"
    assert len(groups) == len(set(groups))


def test_each_release_heading_summary_and_groups_follow_the_layout():
    assert len(SECTIONS) > 100, "the changelog's release sections were found"
    problems = [p for p in map(_layout_problem, SECTIONS) if p]
    assert not problems, problems


def test_release_notes_carry_no_internal_working_notes():
    problems = []
    for section in SECTIONS:
        found = [what for what, pattern in INTERNAL.items() if pattern.search(section)]
        if found:
            problems.append(f"{_id(section)} has {', '.join(found)}")
    assert not problems, problems


def test_a_section_out_of_layout_is_caught():
    good = (
        "## 1.2.3 \u2014 2026-12-21\n\nA summary.\n\n- Action needed: After installing, do X.\n\n"
        "### Added\n\n- A.\n\n### Fixed\n\n- B.\n"
    )
    swapped = "### Fixed\n\n- B.\n\n### Added\n\n- A."
    assert _layout_problem(good) is None
    assert _layout_problem("## Unreleased\n\nA summary.\n\n### Fixed\n\n- B.\n") is None
    for bad in [
        good.replace("### Fixed", "### Fixes"),
        good.replace("### Added\n\n- A.\n\n### Fixed\n\n- B.", swapped),
        good.replace("A summary.\n\n", ""),
        good.replace("- Action needed: After", "- Action needed (owner): after"),
        good.replace("- B.", "- B.\n  wrapped onto a second line"),
        good.replace("### Added\n\n- A.\n\n", "### Added\n\n"),
        good.replace(" \u2014 2026-12-21", ""),
        good.replace("- B.", "- Action needed: After installing, do Y."),
        good.replace("A summary.", "Action needed: do X."),
    ]:
        assert _layout_problem(bad), bad


def test_the_checks_catch_what_they_are_for():
    bad = [
        '(owner: "make it a feature")',
        "D-VOLUNTEER",
        "comms 0058",
        "queued in #332",
        "(owner, 2026-12-19)",
        "(owner 2026-12-19)",
        "(D-PAY-CODE, arc 0025)",
        "fixed (#45)",
        "pull request 235",
        "queued for the catch-up release",
        "BUG-004",
        "see regression/reviews/release-0960.md",
        "Aikido on the release",
    ]
    for text in bad:
        assert any(p.search(text) for p in INTERNAL.values()), text
    good = [
        "Owner requests and threads, committees",
        "#10 window envelopes",
        "(single window), #10 envelopes",
        "Insurance 5400",
        "an owner with no email asks the board",
        "Work order #3",
        "Check #1042",
        "a catch-up payment plan",
        "(owner, board, manager)",
        "Rule D12",
        "Paper size D1",
    ]
    for text in good:
        assert not any(p.search(text) for p in INTERNAL.values()), text
