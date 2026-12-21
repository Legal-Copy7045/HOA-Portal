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

# Words that belong in working notes, never in release notes.
INTERNAL = {
    "a quoted request": re.compile(
        r"\((?:the )?owner(?:[:,]|'s (?:ask|choice|request|report|decision)\b)|\bowner: \"", re.I
    ),
    "a person's name from the project": re.compile(r"\bSteve\b"),
    "a decision number": re.compile(r"\bD-[A-Z][A-Z0-9-]+\b|\bD\d{1,3}\b"),
    "a migration name": re.compile(
        r"\b(?:accounts|community|compliance|comms|core|documents|governance|ledger|operations|payments|audit)"
        r" 0\d{3}\b"
    ),
    "an issue or pull request number": re.compile(r"(?<![\w&])#\d{3,}\b|\bPR \d+\b"),
    "a review finding code": re.compile(r"\b(?:BUG|SEC|EXP|SIR|MAN|UNIT|SCN)-\d+\b"),
    "a review file": re.compile(r"regression/(?:reviews|waivers)"),
    "a build-process tool name": re.compile(r"\b(?:Aikido|CodeRabbit|Bruce)\b|\bcatch-up\b", re.I),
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
    heading = r"## (?:\d+\.\d+\.\d+(?: \u2014 \d{4}-\d{2}-\d{2})?|Unreleased)"
    assert re.fullmatch(heading, lines[0]), lines[0]
    body = [line for line in lines[1:] if line.strip()]
    assert body and not body[0].startswith(("#", "- ")), "a one-sentence summary comes first"
    groups, seen_group, in_list = [], False, False
    for line in body[1:]:
        if line.startswith("### "):
            groups.append(line[4:])
            seen_group, in_list = True, False
        elif line.startswith("- "):
            if not seen_group:
                assert line.startswith("- Action needed: "), f"before the groups: {line[:60]}"
            in_list = True
        else:
            raise AssertionError(f"plain text after the summary: {line[:60]}")
    assert in_list or not groups, "a group heading has its bullets"
    assert all(g in GROUPS for g in groups), groups
    assert groups == sorted(groups, key=GROUPS.index), "groups are in the fixed order, each once"
    assert len(groups) == len(set(groups))


def test_each_release_heading_summary_and_groups_follow_the_layout():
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
    for bad in [
        good.replace("### Fixed", "### Fixes"),
        good.replace("### Added\n\n- A.\n\n### Fixed\n\n- B.", swapped),
        good.replace("A summary.\n\n", ""),
        good.replace("- Action needed: After", "- Action needed (owner): after"),
        good.replace("- B.", "- B.\n  wrapped onto a second line"),
    ]:
        assert _layout_problem(bad), bad


def test_the_checks_catch_what_they_are_for():
    bad = [
        '(owner: "make it a feature")',
        "D-VOLUNTEER",
        "comms 0058",
        "queued in #332",
        "(owner, 2026-12-19)",
        "BUG-004",
        "see regression/reviews/release-0960.md",
        "Aikido on the release",
    ]
    for text in bad:
        assert any(p.search(text) for p in INTERNAL.values()), text
    good = [
        "Owner requests and threads, committees",
        "#10 window envelopes",
        "Insurance 5400",
        "an owner with no email asks the board",
        "Work order #3",
    ]
    for text in good:
        assert not any(p.search(text) for p in INTERNAL.values()), text
