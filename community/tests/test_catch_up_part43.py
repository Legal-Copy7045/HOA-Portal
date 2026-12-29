"""Catch-up part 43, the notes on Pennsylvania law against docs/reference (#686)."""

import re
from pathlib import Path

import pytest

from community import pa_law
from governance import vote_types

REF = Path(__file__).resolve().parents[2] / "docs/reference"


def ref(name):
    return " ".join((REF / name).read_text().split())


def test_removal_share_is_the_acts_not_the_bylaws():
    assert (
        "Notwithstanding any provision of the declaration or bylaws to the contrary, the unit "
        "owners, by a two-thirds vote" in ref("pa-68-5303.txt")
    )
    law = pa_law.GUIDES["vote.director_removal_percent"].law
    assert "the Bylaws set the share" not in law


def test_capital_spending_note_names_the_owners_notice_and_rejection():
    text = ref("pa-68-5303.txt")
    assert "notice of any capital expenditure approved by the executive board promptly" in text
    assert "may reject any budget or capital expenditure" in text
    assert "5303(b)" in pa_law.GROUP_NOTES["Capital projects"]


def test_budget_rejection_larger_share_only_from_the_declaration():
    assert "any larger vote specified in the declaration, may reject" in ref("pa-68-5303.txt")
    g = pa_law.GUIDES["vote.budget_rejection_percent"]
    assert g.source == pa_law.DECLARATION, g.source


def test_bylaws_amendment_names_the_51_percent_floor():
    assert "fifty-one percent of votes in the association" in ref("pa-68-5306.txt")
    assert "51" in pa_law.GUIDES["vote.bylaws_amendment_percent"].law


def test_records_deadline_names_the_30_days_for_statements():
    assert "within 30 days after submitting a written request" in ref("pa-68-5316.txt")
    assert "30 days" in pa_law.GUIDES["records.response_days"].law


def test_5316_is_not_said_to_list_records_kept_permanently():
    assert "permanent" not in ref("pa-68-5316.txt").lower()
    assert "some permanently" not in pa_law.GUIDES["records.keep_forever"].law


def test_5316_is_not_cited_for_minutes_and_ballots():
    assert not re.search("minutes|ballot", ref("pa-68-5316.txt"))
    assert "minutes, ballots, 68 Pa.C.S. § 5316" not in pa_law.GROUP_NOTES["Privacy"]


def test_resale_cancellation_ends_at_conveyance():
    assert "or until conveyance, whichever first occurs" in ref("pa-68-5407.txt")
    assert "conveyance" in pa_law.GROUP_NOTES["Resale"]


def test_the_act_is_not_called_chapter_54():
    assert "68 Pa.C.S. Chapter 53" in ref("pa-68-5308.txt")
    assert "Chapter 54)" not in pa_law.DISCLAIMER


def test_statements_that_match():
    n = pa_law.GROUP_NOTES
    assert "10 nor more than 60 days" in n["Meetings"]
    assert "within 180 days" in n["Operational calendar"] and "30 days" in n["Operational calendar"]
    assert "20%" in n["Voting"]
    assert (
        "80% of the actual cash value"
        in pa_law.GUIDES["insurance.common_facilities_value_cents"].law
    )
    assert "at least six months" in pa_law.GUIDES["meeting.recordings_allowed"].law


@pytest.mark.parametrize(
    "share,base,need", [(75, 44, 33), (67, 44, 30), (51, 44, 23), (80, 44, 36)]
)
def test_whole_community_shares(share, base, need):
    assert vote_types.needed(share, base) == need


@pytest.mark.django_db
def test_the_privacy_policy_lists_how_long_email_is_kept():
    from community import privacy_policy

    kept = dict(privacy_policy.periods())
    assert kept["The list of email the portal sent"].startswith(
        "Subjects and shortened addresses for 2 years."
    )
    assert "The original for 24 months." in kept["Email you send to the association"]
    assert "who owned each home" in kept["The email address of a former owner"]
