"""Types of formal vote and their thresholds (G-02, owner 2026-12-12: "the
ability to set different voting thresholds per type of vote - set the
defaults to match").

A general vote passes on ``vote.pass_percent`` of the ballots cast, as
before. Each other type has its own share (``vote.<type>_percent``) and what
that share is measured against (``vote.<type>_basis``): the ballots cast, or
all homes that can vote (homes with no owner are not counted, D175), so a
home that does not vote counts against. Both are frozen on the vote when it
opens, with their citations, like the quorum (the database refuses a change
once a vote is open).
"""

from __future__ import annotations

GENERAL = "general"
CAST, ALL = "cast", "all"
BASES = {CAST: "the ballots cast", ALL: "all homes that can vote"}

# (key, label shown when creating a vote)
TYPES: tuple[tuple[str, str], ...] = (
    (GENERAL, "General vote (the community's pass rule)"),
    ("declaration_amendment", "Amend the Declaration"),
    ("bylaws_amendment", "Amend the Bylaws"),
    ("capital_improvement", "Capital improvement over the Declaration's limit"),
    ("termination", "End (terminate) the planned community"),
    ("director_removal", "Remove a director"),
    ("budget_rejection", "Reject the adopted budget"),
)
LABELS = dict(TYPES)
BYLAWS = "bylaws_amendment"


def rule_keys(vote_type: str) -> tuple[str, str | None]:
    """The rule keys for the share and the basis of this type."""
    if vote_type == GENERAL:
        return "vote.pass_percent", None
    return f"vote.{vote_type}_percent", f"vote.{vote_type}_basis"


def threshold(vote_type: str) -> tuple[int | None, str, str]:
    """(share, basis, citation) in force now for this type of vote."""
    from community.rules import rule_with_citation

    percent_key, basis_key = rule_keys(vote_type)
    percent, p_cite = rule_with_citation(percent_key)
    basis, b_cite = (CAST, "") if basis_key is None else rule_with_citation(basis_key)
    basis = basis if basis in BASES else CAST
    cite = p_cite if not b_cite or b_cite == p_cite else f"{p_cite}; {b_cite}"
    return (None if percent is None else int(percent)), basis, cite


def needed(percent: int, base: int) -> int:
    """The smallest whole number of votes that is at least ``percent`` of ``base``."""
    return -(-percent * base // 100)
