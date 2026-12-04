"""Warn the board about a formal vote's unfinished rules (WD-BOARD-020, owner
2026-12-03: WARN ONLY).

A formal (binding) vote counts with two governing rules, ``vote.quorum_percent``
and ``vote.pass_percent``. When either lacks a value or a real citation (no
citation, or the demo data's placeholder), the board sees one clear warning
on the vote's page and at its Open voting step, each problem with a "Fix this
rule" link to that rule in Community settings. The vote can still open: this
module only reads, it never refuses anything and changes no governance rule.
(A rule with no value at all was already refused at opening by
``services.open_vote``, which cannot count a vote without one; unchanged.)

Presentation only, for whoever may manage votes (``vote.manage``, the board):
owners never see it.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.urls import reverse

from core import policy

RULES = (
    ("vote.quorum_percent", "Quorum", "Quorum"),
    ("vote.pass_percent", "Pass rule", "pass"),
)


@dataclass(frozen=True)
class RuleProblem:
    key: str
    label: str
    problem: str
    fix_url: str


def _fix_url(key: str) -> str:
    return f"{reverse('community_settings')}#rule-{key}"


def _citation_problem(citation: str) -> str:
    from community.rule_input import is_demo_citation

    citation = (citation or "").strip()
    if not citation or citation.lower() == "no citation":
        return "has no citation"
    if is_demo_citation(citation):
        return "cites demo data, not a real document"
    return ""


def _frozen_citations(vote) -> dict[str, str]:
    """The citations frozen at opening: "Quorum: X; pass: Y"."""
    found = {}
    for part in (vote.rules_citation or "").split(";"):
        label, _sep, cite = part.strip().partition(": ")
        found[label.strip().lower()] = cite
    return found


def problems(vote) -> list[RuleProblem]:
    """Each of a formal vote's two rules that lacks a value or a real
    citation. A draft reads the rules as they are now (what opening will
    freeze); an opened vote reads what it froze."""
    from community.rules import rule_with_citation
    from governance.models import VoteKind, VoteStatus

    if vote.kind != VoteKind.FORMAL:
        return []
    found = []
    frozen = _frozen_citations(vote) if vote.status != VoteStatus.DRAFT else None
    for key, label, frozen_label in RULES:
        if frozen is None:
            value, citation = rule_with_citation(key)
            if value is None:
                found.append(
                    RuleProblem(key, label, "has no value, so voting cannot open", _fix_url(key))
                )
                continue
        else:
            citation = frozen.get(frozen_label.lower(), "")
        why = _citation_problem(citation)
        if why:
            found.append(RuleProblem(key, label, why, _fix_url(key)))
    return found


def page_context(vote, user) -> dict:
    """The warning's context for the vote page: nothing for anyone who may
    not manage votes."""
    if not policy.can(user, "vote.manage"):
        return {"rule_problems": []}
    from governance.models import VoteStatus

    return {
        "rule_problems": problems(vote),
        "rule_problems_frozen": vote.status != VoteStatus.DRAFT,
    }
