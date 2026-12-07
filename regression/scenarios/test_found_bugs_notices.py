"""FOUND-BUG group (B083): scenarios that walk an official notice end to end
and check every owner is reached, by email or by a queued Paper mail letter.

The owner found (2026-12-07) that levying a special assessment emailed the
owners who agreed to electronic notice but queued no paper mailing for the
rest: the notice run only counted them. These scenarios stay failing until
the product queues the letters; they are never skipped or marked expected
to fail (HANDBACK_persona_suite.md lists them).

Rule (CLAUDE.md, D44, D55): an owner who has not agreed to notices by email
gets the notice by post; tenants, contacts and former owners get neither.
"""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = [pytest.mark.django_db, pytest.mark.found_bug("paper notices")]

EMAIL_OWNERS = [
    k for k in P.OWNERS if k not in ("paper_owner",)
]  # every owner with a login said "by email"
PAPER_OWNERS = ["paper_owner", "paper_no_login"]
NEVER = ["tenant", "authorized", "view_only", "household_no_login", "former_owner", "manager"]


def _levy(as_, world):
    """The president levies a $4,400 special assessment from the page."""
    client = as_("president")
    first = timezone.localdate() + datetime.timedelta(days=30)
    response = client.post(
        reverse("special_assessment_new"),
        {
            "title": "Pond dredging (persona)",
            "purpose": "Dredge the stormwater pond.",
            "total_cents": "4400.00",
            "fund": "reserve",
            "installments": "1",
            "first_due": first.isoformat(),
            "every_months": "1",
            "resolution_ref": "R-2026-12 (persona)",
            "vote_ref": "Owners' vote 2026-11 (persona)",
        },
    )
    assert response.status_code == 302, response.content[:2000]
    from ledger.models_finance_gaps import SpecialAssessment

    return SpecialAssessment.objects.latest("id")


def _send_notice(as_, sa, background_worker):
    with background_worker():
        response = as_("president").post(
            reverse("special_assessment_action", args=[sa.pk, "notice"])
        )
    assert response.status_code == 302


@pytest.mark.scenario("notice.special_assessment")
@pytest.mark.parametrize("who", EMAIL_OWNERS)
def test_special_assessment_notice_emails_each_owner_who_chose_email(
    world, as_, effects, background_worker, who
):
    sa = _levy(as_, world)
    effects.mark()
    _send_notice(as_, sa, background_worker)
    got = effects.emailed(who)
    assert len(got) == 1, f"{who}: {len(got)} notice emails"
    assert "Special assessment: Pond dredging" in got[0].subject
    assert not effects.letters_for(who), f"{who} chose email but a letter was queued too"


@pytest.mark.scenario("notice.special_assessment")
@pytest.mark.parametrize("who", PAPER_OWNERS)
def test_special_assessment_notice_queues_a_paper_letter_for_each_paper_owner(
    world, as_, effects, background_worker, who
):
    """The owner's report: the emails went out, the paper mailing did not."""
    sa = _levy(as_, world)
    effects.mark()
    _send_notice(as_, sa, background_worker)
    assert not effects.emailed(who), f"{who} gets paper, not email"
    run = effects.runs("ledger.special_assessment_notice")
    assert run and run[-1].state == "done", run and run[-1].state
    assert effects.letters_for(who), (
        f"no Paper mail letter queued for {who} after the special assessment notice "
        f"(mailings queued: {len(effects.mailings)}; the run said: "
        f"{run[-1].message if run else ''})"
    )


@pytest.mark.scenario("notice.special_assessment")
@pytest.mark.parametrize("who", NEVER)
def test_special_assessment_notice_never_reaches_people_not_on_a_deed(
    world, as_, effects, background_worker, who
):
    sa = _levy(as_, world)
    effects.mark()
    _send_notice(as_, sa, background_worker)
    assert not effects.emailed(who)
    if world[who].person is not None:
        assert not effects.letters_for(who)
