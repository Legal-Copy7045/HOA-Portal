"""Pages never tell the reader to check with a lawyer in passing (D-NO-COUNSEL-ASIDE, owner
2026-12-23: "Can we remove the 'check with counsel' comments actually on the pages?"). The law
reference and the rule stay; the reminder goes. A step a lawyer really takes part in is listed
in REAL_STEPS. All data is fictional."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.template import Context, Template

from community import pa_law

LAWYER = r"\b(?:counsel|attorney|lawyer)(?:'s)?\b"
CHECK = (
    r"\b(?:check(?:ed)? (?:\w+ )?with|confirm\w*|consult\w*|ask|asks|review\w*|verif\w+|approves"
    r"|advises|advised|question for|clear it)\b"
)
ASIDE = re.compile(rf"{CHECK}[^.]{{0,90}}{LAWYER}|{LAWYER}[^.]{{0,60}}{CHECK}", re.I)

# Sentences about a step a lawyer really takes part in: (file, words in the sentence).
REAL_STEPS = {
    ("community/pa_law.py", " check with counsel"),  # the pattern that takes it off
    ("community/setup.py", "Have the association's attorney and insurer review the terms"),
    ("core/incident_views.py", "ask counsel before deciding a breach is not notifiable"),
    ("core/models.py", "notices sent as counsel advised"),
    ("governance/amendment_views.py", "ask the association's attorney before answering No"),
    ("governance/amendments.py", "Take it off the ballot and ask the association's attorney"),
    ("ledger/legal.py", "ask counsel to record the satisfaction or release"),
    ("templates/ledger/_legal_panel.html", "ask counsel to record the satisfaction or release"),
    (
        "templates/operations/volunteering/terms_adopt.html",
        "Have the association's attorney and insurer review a new version",
    ),
    ("docs/manual/operations.md", "the board contact consults counsel"),
    ("docs/manual/sysadmin-setup.md", "Counsel approves the disclosure wording"),
    ("docs/manual/sysadmin-setup.md", "365 by default) confirmed with counsel"),
}
SKIP = {"tests", "migrations", "regression", "node_modules", "docs", "scripts"}


def _python_strings(path: Path):
    """Every string in the code except docstrings; an f-string as one text."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            skip.add(id(node.value))
        elif isinstance(node, ast.JoinedStr):
            skip.update(id(v) for v in node.values)
            yield "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield node.value


def _texts():
    base = Path(settings.BASE_DIR)
    for path in sorted(base.rglob("*.py")):
        rel = path.relative_to(base)
        if SKIP & set(rel.parts) or any(p.startswith(".") for p in rel.parts):
            continue
        if re.search(LAWYER, path.read_text(encoding="utf-8"), re.I):
            for text in _python_strings(path):
                yield rel.as_posix(), text
    for path in sorted((base / "templates").rglob("*.*")):
        text = re.sub(r"\{#.*?#\}", "", path.read_text(encoding="utf-8"))
        # Words in a tag count too: a placeholder, a title, a question asked before sending.
        for words in re.findall(r"=\"([^\"]*)\"", text):
            yield path.relative_to(base).as_posix(), re.sub(r"\{%.*?%\}", " ", words)
        text = re.sub(r"\{%.*?%\}|<[^>]+>", " ", text)
        for line in text.splitlines():
            yield path.relative_to(base).as_posix(), line
    for path in sorted((base / "docs" / "manual").rglob("*.md")):
        for line in path.read_text(encoding="utf-8").splitlines():
            yield path.relative_to(base).as_posix(), line


def test_no_page_says_check_with_counsel():
    found, used = [], set()
    for where, text in _texts():
        text = re.sub(r"\s+", " ", text)
        for step in REAL_STEPS:
            if step[0] == where and step[1] in text:
                used.add(step)
                text = text.replace(step[1], "")
        found += [f"{where}: …{m.group(0)}…" for m in ASIDE.finditer(text)]
    assert not found, (
        "Leave out the reminder to ask a lawyer and keep the law reference "
        "(D-NO-COUNSEL-ASIDE):\n" + "\n".join(found)
    )
    assert used == REAL_STEPS, f"No longer on a page, drop from the list: {REAL_STEPS - used}"


@pytest.mark.parametrize(
    "text",
    [
        "15 Pa.C.S. § 5727 (unanimous; check with counsel)",
        "Have counsel confirm the amount.",
        "The association's attorney should confirm every step.",
        "Question for counsel: does it apply?",
    ],
    ids=["check", "have-confirm", "attorney-confirms", "question"],
)
def test_the_guard_sees_the_old_wording(text):
    assert ASIDE.search(text)


OLD = "15 Pa.C.S. § 5727 (unanimous unless the Bylaws provide otherwise; check with counsel)"
NEW = "15 Pa.C.S. § 5727, unanimous unless the Bylaws provide otherwise"


def test_the_written_consent_rule_keeps_its_section_and_words():
    assert pa_law.guide("board.action_without_meeting").fallback_citation == NEW


@pytest.mark.parametrize(
    ("recorded", "shown"),
    [
        (OLD, NEW),
        (
            f"Unanimous written consent of the board ({OLD})",
            f"Unanimous written consent of the board ({NEW})",
        ),
        # Cut at the field's length, inside the reminder.
        (OLD[:-8], NEW),
        (OLD[: OLD.index(" check with")], NEW),
        (OLD[:-1], NEW),
        # A clause the board wrote there itself is not the reminder.
        (OLD.replace("check with counsel)", "unanimous)"),) * 2,
        (OLD.replace("check with counsel)", "check with counsel for the bank)"),) * 2,
        (NEW, NEW),
        ("Bylaws §3.9 (action without a meeting)", "Bylaws §3.9 (action without a meeting)"),
        ("", ""),
        (None, ""),
    ],
    ids=[
        "old",
        "in-a-resolution",
        "cut-short",
        "cut-at-the-semicolon",
        "cut-at-the-bracket",
        "the-boards-own-clause",
        "a-longer-clause",
        "new",
        "bylaws",
        "empty",
        "none",
    ],
)
def test_a_citation_recorded_earlier_reads_without_the_reminder(recorded, shown):
    assert pa_law.plain_citation(recorded) == shown
    page = Template("{% load portal %}{{ c|plain_citation }}").render(Context({"c": recorded}))
    assert page == shown
