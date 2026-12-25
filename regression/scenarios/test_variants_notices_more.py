"""Settings variants for the other owner notices: the meeting notice, the
proposed budget notice and a mailed announcement, each under the owner's own
delivery choice and D174's one-owner rule; and the levy in My account under
online payments x autopay (matrix.VARIANTS). Facts, not wording."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import variants

pytestmark = pytest.mark.django_db


def _sys(reason="persona variants"):
    from core.scoping import system_access

    return system_access(reason)


def _latest(kind=None):
    from comms.models import OwnerCommunication

    with _sys():
        rows = OwnerCommunication.objects.all()
        if kind:
            rows = rows.filter(kind=kind)
        return rows.latest("id")


def _meeting_notice(world, as_, approve_communication):
    from governance import services as governance

    meeting = governance.create_meeting(
        title="Annual meeting (persona variants)",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=40),
        agenda="1. Budget for next year",
        actor=world.user("secretary"),
    )
    response = as_("secretary").post(reverse("meeting_action", args=[meeting.pk, "notice"]))
    assert response.status_code == 302, response.status_code
    comm = _latest()
    approve_communication("president", comm)
    return comm


def _budget_notice(world, as_, approve_communication):
    from ledger import services as ledger
    from operations.models import ExpenseCategory

    with _sys():
        cat = ExpenseCategory.objects.create(code="5192", name="Mowing (persona variants)")
    b = ledger.create_budget(fiscal_year=timezone.localdate().year + 1, actor=world.user("manager"))
    ledger.add_line(
        b,
        kind="income",
        name="Assessments",
        annual_cents=12_000_00,
        income_source="assessments",
        actor=world.user("manager"),
    )
    ledger.add_line(
        b,
        kind="expense",
        name="Mowing",
        annual_cents=12_000_00,
        category=cat,
        actor=world.user("manager"),
    )
    comm = ledger.draft_budget_notice(b, stage="proposed", actor=world.user("treasurer"))
    approve_communication("secretary", comm)
    return comm


def _announcement(world, as_, approve_communication):
    response = as_("manager").post(
        reverse("announcements"),
        {
            "title": "Pool opens Saturday (persona variants)",
            "body": "The pool opens on Saturday.\n\nBring your pool tag.",
            "audience": "members",
            "also_mail": "on",
        },
    )
    assert response.status_code == 302
    comm = _latest("announcement")
    approve_communication("secretary", comm)
    return comm


SEND = {
    "notice.meeting": _meeting_notice,
    "budget.notice": _budget_notice,
    "announcement.mailed": _announcement,
}


def _got(effects, who, comm):
    return [m for m in effects.emailed(who) if comm.subject[:30] in m.subject]


def _delivery(world, as_, effects, approve_communication, variant, function):
    comm = SEND[function](world, as_, approve_communication)
    emails, letters = _got(effects, "sole_owner", comm), effects.letters_for("sole_owner")
    if variant["delivery"] == "email":
        assert len(emails) == 1 and not letters, f"{len(emails)} emails, {len(letters)} letters"
    else:
        assert not emails and len(letters) == 1, f"{len(emails)} emails, {len(letters)} letters"
    # Everyone else is unchanged by sole_owner's choice.
    assert _got(effects, "joint_a", comm) and effects.letters_for("paper_no_login")


def _one_owner(world, as_, effects, approve_communication, variant, function):
    comm = SEND[function](world, as_, approve_communication)
    assert _got(effects, "director", comm), "demo_join's emailed co-owner"
    covered = variant.on("rule:notices.one_owner_by_email_is_enough")
    assert bool(effects.letters_for("sole_no_login")) is (not covered), str(variant)
    assert effects.letters_for("paper_no_login"), "a home nobody takes by email keeps its letter"


@pytest.mark.scenario("notice.meeting", persona="sole_owner")
@variants.cases("notice.meeting", group=0)
def test_meeting_notice_by_the_owners_choice(world, as_, effects, approve_communication, variant):
    _delivery(world, as_, effects, approve_communication, variant, "notice.meeting")


@pytest.mark.scenario("notice.meeting", persona="sole_no_login")
@variants.cases("notice.meeting", group=1)
def test_meeting_notice_one_owner_rule(world, as_, effects, approve_communication, variant):
    _one_owner(world, as_, effects, approve_communication, variant, "notice.meeting")


@pytest.mark.scenario("budget.notice", persona="sole_owner")
@variants.cases("budget.notice", group=0)
def test_budget_notice_by_the_owners_choice(world, as_, effects, approve_communication, variant):
    _delivery(world, as_, effects, approve_communication, variant, "budget.notice")


@pytest.mark.scenario("budget.notice", persona="sole_no_login")
@variants.cases("budget.notice", group=1)
def test_budget_notice_one_owner_rule(world, as_, effects, approve_communication, variant):
    _one_owner(world, as_, effects, approve_communication, variant, "budget.notice")


@pytest.mark.scenario("announcement.mailed", persona="sole_owner")
@variants.cases("announcement.mailed", group=0)
def test_mailed_announcement_by_the_owners_choice(
    world, as_, effects, approve_communication, variant
):
    _delivery(world, as_, effects, approve_communication, variant, "announcement.mailed")


@pytest.mark.scenario("announcement.mailed", persona="sole_no_login")
@variants.cases("announcement.mailed", group=1)
def test_mailed_announcement_one_owner_rule(world, as_, effects, approve_communication, variant):
    _one_owner(world, as_, effects, approve_communication, variant, "announcement.mailed")


# --- The levy in My account ------------------------------------------------------------------


@pytest.mark.scenario("special_assessment.my_account", persona="autopay_owner")
@variants.cases("special_assessment.my_account")
def test_the_levy_says_whether_autopay_pays_it_only_while_autopay_is_usable(world, as_, variant):
    from ledger import special_assessments

    first = timezone.localdate() + datetime.timedelta(days=20)
    special_assessments.levy(
        title="Bridge repair (persona variants)",
        purpose="Repair the footbridge.",
        total_cents=19 * 2_000,
        due_dates=[first],
        resolution_ref="R-2026-14 (persona)",
        vote_ref="Owners' vote 2026-11 (persona)",
        actor=world.user("treasurer"),
    )
    text = as_("autopay_owner").get(reverse("my_account")).content.decode()
    assert "Bridge repair" in text
    usable = variant.on("feature:online_payments") and variant.on("feature:autopay")
    assert ('data-testid="upcoming-not-autopay"' in text) is usable, str(variant)
    assert ("autopay pays only the monthly charge" in text) is usable, str(variant)
    # Owner 2026-12-10: the notice says how: Pay now, or include it in autopay.
    assert ('data-testid="upcoming-pay-now"' in text) is usable, str(variant)
    assert ('data-testid="upcoming-include"' in text) is usable, str(variant)
    assert "pay this yourself" not in text
