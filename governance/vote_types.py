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

import re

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
DECLARATION = "declaration_amendment"
REMOVAL = "director_removal"
AMENDMENTS = (DECLARATION, BYLAWS)
# Voted only at a noticed owners' meeting: Declaration § 13.1 ("at a meeting
# of all Lot Owners after written notice"), 68 Pa.C.S. § 5306(a)(6)(ii) and
# § 5303(f) ("at any meeting of the unit owners at which a quorum is present").
AT_MEETING = (DECLARATION, BYLAWS, REMOVAL)
# The share is "two-thirds" in the source (68 Pa.C.S. § 5303(f); Declaration
# § 8.6). A rule holds whole percents, so for these types 67 means exactly 2/3.
TWO_THIRDS = ("capital_improvement", REMOVAL)
TWO_THIRDS_PERCENT = 67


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


def is_two_thirds(vote_type: str, percent: int | None) -> bool:
    """Whether this type's share, stored as a whole percent, means two-thirds."""
    return vote_type in TWO_THIRDS and percent == TWO_THIRDS_PERCENT


def needed(percent: int, base: int, *, two_thirds: bool = False) -> int:
    """The smallest whole number of votes that is at least ``percent`` (or
    exactly two-thirds) of ``base``."""
    return -(-2 * base // 3) if two_thirds else -(-percent * base // 100)


# 0.103 review BUG-005 (owner 2026-12-12, 0.104.0): a formal vote whose
# wording names one of the typed matters cannot be filed as General, so its
# own threshold always applies; 0.105.0 (EXP-004, owner 2026-12-13): nor
# under any other type than the one(s) it names. The portal cannot know a vote's subject for
# certain; these catch the plain wordings ("Amend the Declaration's section
# 4.2", "Remove director Smith", "Reject the 2027 budget"). Both words must be
# near each other, so "the special assessment vote under the Declaration" or
# "amend the pool rules" stay General.
# "not under", "no longer within", "isn't below" the limit: over it (#457 BUG-006).
_LIMIT_WORDS = (
    r"\s+(?:the\s+|our\s+)?"
    r"(?:(?:(?:declaration|association|board)(?:['\u2019]s)?|annual|yearly|spending"
    r"|approx\.?|\$[\d,]+(?:\.\d{2})?)\s+)*"
    r"(?:limit|threshold|cap)\b"
)
_LIMIT = r"\b(?:under|below|within)" + _LIMIT_WORDS
_NOT = r"\b(?:not|never|cannot|no\s+longer|\w+n['\u2019]t)\s+"
# Verbs and small words between the "not" and the limit (#499: "cannot remain within").
_NOT_UNDER = (
    _NOT + r"(?:(?:quite|even|yet|be|been|is|kept|keep|stay|staying|remain|remaining|fit|fitting"
    r"|come|coming|go|get|land|hold|held|end|finish|fall|falling|in|up|at|all)\s+){0,3}" + _LIMIT
)
# Said to be over one limit: that names the type, whatever other limit it is under (#499).
_OVER = r"\b(?:over|above|beyond|past|exceed(?:s|ed|ing)?|more\s+than|higher\s+than)" + _LIMIT_WORDS
# "not to exceed", "no more than", "without going over" (the "no" and "without" only here).
_SMALL = (
    r"(?:(?:to|quite|even|ever|yet|be|been|is|go|goes|going|gone|get|gets|come|comes|run|runs|rise|rises"
    r"|end|ends|up|\w+ly)\s+){0,3}"
)
# "no part of it over the cap", "none of the work is over" (#574).
_NO_PART = (
    r"\b(?:none|no\s+(?:single\s+)?(?:part|portion|share|phase|piece|amount|cost|year))"
    r"(?:\s+of\s+(?:it|this|them|(?:the|this)\s+\w+))?\s+" + _SMALL + _OVER
)
_NOT_OVER = (
    r"(?:\b(?:not|never|cannot|no(?:\s+longer)?|without|\w+n['\u2019]t)\s+"
    + _SMALL
    + _OVER
    + "|"
    + _NO_PART
    # "not over the annual cap or above the spending limit": the "not" covers both ("}+":
    # and is never tried again as if it covered the first only).
    + r")(?:,?\s+(?:or|nor)\s+"
    + _OVER
    + "){0,3}+"
)
# A bracket about the rule for others, "(projects over the limit need an owner vote)", says
# nothing about this one (#574). "(this project is over the limit)" does.
_OTHERS = re.compile(
    r"\(\s*(?:(?:any|all|other|larger|bigger|only)\s+)*"
    r"(?:projects|improvements|items|costs|amounts|anything|those|ones)\s+(?:that\s+(?:are|go)\s+)?(?:"
    + _OVER
    + "|"
    + _NOT_UNDER
    + r")\s+(?:would\s+|must\s+|will\s+|always\s+)?(?:need|require|go\s+to|have\s+to)s?\b"
    # Then the vote they need and nothing more: a bracket that goes on may speak of this one
    # ("..., as the pool does").
    # Possessive ("*+", "++"): a word is never tried a second way, so a long title that never
    # closes its bracket costs no more than reading it once.
    r"\s+(?:to\s+)?(?:(?:a|an|the|have|get|be|go)\s+)*+(?:(?:separate|full|owners?['\u2019]?|members?['\u2019]?|majority"
    r"|community|association|own|voted?|approval|approved|consent|put|on|of|by|to|the|all|their)\b['\u2019]?\s*)++[.]?\s*\)",
    re.I,
)
# "cannot be done without going over the limit": over it.
# Not across a joining word: "not urgent and done without exceeding the limit" is under it.
_NOT_WITHOUT = _NOT + r"(?:(?!(?:and|but|or|yet|so)\b)\w+\s+){0,5}without\s+" + _SMALL + _OVER
# A full stop ends the sentence, but not in "$4,500.00" or "approx.".
_IN_SENTENCE = r"(?:[^.;]|\.(?=\d)|(?<=\bapprox)\.)"
_WORDS = r"(?:[\w.'§-]+\s+){0,3}?"  # at most three words between
WORDING: tuple[tuple[str, re.Pattern], ...] = (
    (
        "declaration_amendment",
        re.compile(
            rf"\bamend\w*\s+{_WORDS}(?:the\s+)?declaration\b|\bdeclaration\s+amendments?\b",
            re.I,
        ),
    ),
    (
        "bylaws_amendment",
        re.compile(rf"\bamend\w*\s+{_WORDS}(?:the\s+)?by-?laws\b|\bby-?laws\s+amendments?\b", re.I),
    ),
    (
        "termination",
        re.compile(
            r"\bterminat\w*\s+(?:of\s+)?(?:the\s+)?(?:planned\s+community|community)\b"
            r"|\bend\s+(?:the\s+)?planned\s+community\b",
            re.I,
        ),
    ),
    (
        "director_removal",
        re.compile(
            r"\bremov\w*\s+(?:of\s+)?(?:a\s+|the\s+)?(?:directors?|board\s+members?)\b",
            re.I,
        ),
    ),
    (
        "budget_rejection",
        re.compile(
            r"\breject\w*\s+(?:of\s+)?(?:the\s+)?(?:\d{4}\s+)?(?:adopted\s+)?budget\b", re.I
        ),
    ),
    (
        "capital_improvement",
        # Not one said to be under the limit ("(under the Declaration limit)",
        # "below the spending limit"); "over the limit under section 7" still
        # names one (CodeRabbit sweep: any later "under" let it through).
        re.compile(
            r"\bcapital\s+improvements?\b"
            rf"(?:(?={_IN_SENTENCE}*?{_NOT_WITHOUT})"
            # A phase said not to be over is passed by whole; what follows it still counts.
            rf"|(?=(?:{_NOT_OVER}|(?!{_NOT_OVER}){_IN_SENTENCE})*?{_OVER})"
            # "each phase is under the limit but the total is not under the limit": over it (#622).
            rf"|(?={_IN_SENTENCE}*?{_NOT_UNDER})"
            rf"|(?!(?:(?!{_NOT_UNDER}){_IN_SENTENCE})*{_LIMIT}))",
            re.I,
        ),
    ),
)


def named_types(*texts: str) -> list[str]:
    """Every typed matter a vote's wording names, in WORDING's order."""
    text = _OTHERS.sub(" ", "\n".join(t or "" for t in texts))
    return [key for key, pattern in WORDING if pattern.search(text)]


def named_type(*texts: str) -> str | None:
    """The typed matter a vote's wording names, or None (BUG-005)."""
    found = named_types(*texts)
    return found[0] if found else None


def required_type(*texts: str) -> str | None:
    """The one type a vote with this wording must be filed under, or None
    (no typed matter, or several: see :func:`wording_refusal`)."""
    named = named_types(*texts)
    return named[0] if len(named) == 1 else None


def wording_refusal(vote_type: str, *texts: str) -> str:
    """Why a vote filed under ``vote_type`` is refused, or "" (BUG-005,
    0.104.0; 0.105.0 EXP-004, owner 2026-12-13). A vote whose wording names a
    typed matter is filed under that matter's type, whatever type was chosen:
    General or another specific type (a removal filed as "Reject the adopted
    budget" would otherwise pass on the lower share). Wording that names
    several typed matters is refused under every type (0.105.0 review
    BUG-001: one extra phrase must never unlock a weaker share, and which of
    two thresholds is stricter depends on turnout): a separate vote for
    each, or wording that names only the matter decided."""
    named = named_types(*texts)
    if not named:
        return ""
    if len(named) > 1:
        words = " and ".join(f'"{LABELS[k]}"' for k in named)
        return (
            f"This vote's wording is about more than one matter with its own threshold ({words}): "
            "hold a separate vote for each, or word it so it names only the one it decides."
        )
    if vote_type == named[0]:
        return ""
    return (
        "This vote's wording is about a matter with its own threshold: choose the type "
        f'"{LABELS[named[0]]}" so its share to pass applies.'
    )
