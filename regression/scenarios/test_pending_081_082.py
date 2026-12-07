"""PENDING-FEATURE group (B083, coordinator 2026-12-07): scenarios for 0.81.0
and 0.82.0, written against the documented behavior before those branches
merged. Page and service names of pages not yet on main are best guesses
(marked GUESS); the coordinator reconciles them when merging. Until then
these fail; they are never skipped (HANDBACK_persona_suite.md lists them).

0.81.0: the ARC permit rule "Sometimes needed" is advice only and never
blocks an approval; the "Our community" page and its home button show cards
by role and feature, never directory names.
0.82.0: a levied special assessment shows in My account (with the home's
automatic payment state) and in the credit/due projection; there is no
Cancel button on the calendar card; committees assign bring items to a home
and the home is told; People shows each login's sign-in methods (and in its
CSV); the sysadmin's Error reports purge after 7 days and export.
(The 0.82.0 paper mailing and household fixes are in test_found_bugs_*.)
"""

import datetime

import pytest
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = [pytest.mark.django_db, pytest.mark.pending_feature("0.81.0/0.82.0")]


def _url(name, *args):
    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        pytest.fail(f"page {name!r} is not on this branch yet (0.81.0/0.82.0, GUESS of its name)")


# --- 0.81.0 ARC permit rule "Sometimes needed" ------------------------------------------------


@pytest.mark.scenario("arc.permit_advice")
@pytest.mark.parametrize("who", ["arc_reviewer", "president"])
def test_a_sometimes_needed_permit_is_advice_and_never_blocks_approval(world, who):
    """arc.permits.SOMETIMES (0.81.0): the summary gives the owner the advice
    ("Check with the township for your specific project.") and needs nothing,
    so nothing holds a full approval back."""
    from arc import permits
    from arc.models import ArcProjectType

    sometimes = getattr(permits, "SOMETIMES", None)
    assert sometimes, "0.81.0: arc.permits has no SOMETIMES rule on this branch"
    from core.scoping import system_access

    with system_access("persona permit rule"):
        kind = ArcProjectType.objects.create(name="Shed (persona)", permit_rule=sometimes)
    summary = permits.summarize(["Shed (persona)"], {}, {"Shed (persona)": kind})
    assert [f.name for f in getattr(summary, "check", [])] == ["Shed (persona)"]
    assert permits.CHECK_SENTENCE in summary.advice_text
    assert summary.needed == [] and summary.maybe == [], "advice only: nothing is required"


# --- 0.81.0 Our community ----------------------------------------------------------------------


@pytest.mark.scenario("community.our_community")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in ("unenrolled", "former_owner")])
def test_our_community_shows_cards_by_role_and_no_directory_names(world, as_, who):
    response = as_(who).get(_url("our_community"))  # GUESS
    if who == "sysadmin":
        assert response.status_code in (403, 404)
        return
    assert response.status_code == 200, f"{who}: {response.status_code}"
    text = response.content.decode()
    for other in ("joint_a", "mixed_sole", "paper_owner"):
        if other != who:
            assert world[other].person.display_name not in text, f"{who} sees {other}'s name"


@pytest.mark.scenario("community.our_community", persona="former_owner")
def test_a_former_owner_has_no_our_community_page(world, as_):
    assert as_("former_owner").get(_url("our_community")).status_code in (302, 403, 404)


# --- 0.82.0 special assessment in My account --------------------------------------------------


@pytest.fixture
def levied(world):
    from ledger import special_assessments

    first = timezone.localdate() + datetime.timedelta(days=20)
    return special_assessments.levy(
        title="Bridge repair (persona)",
        purpose="Repair the footbridge.",
        total_cents=19 * 2_000,
        due_dates=[first, first + datetime.timedelta(days=31)],
        resolution_ref="R-2026-14 (persona)",
        vote_ref="Owners' vote 2026-11 (persona)",
        actor=world.user("treasurer"),
    )


@pytest.mark.scenario("special_assessment.my_account")
@pytest.mark.parametrize(
    "who",
    [
        "sole_owner",
        "joint_a",
        "two_lots",
        "autopay_owner",
        "credit_owner",
        "arrears_owner",
        "authorized",
        "view_only",
    ],
)
def test_a_levied_special_assessment_shows_in_my_account(world, as_, levied, who):
    text = as_(who).get(reverse("my_account")).content.decode()
    assert "Bridge repair" in text, f"{who}: the special assessment is not in My account"
    if who == "autopay_owner":
        assert "automatic" in text.lower(), "the autopay state is not stated beside it"


@pytest.mark.scenario("special_assessment.my_account")
@pytest.mark.parametrize("who", ["tenant", "former_owner"])
def test_tenants_and_former_owners_do_not_see_the_levy_in_an_account(world, as_, levied, who):
    response = as_(who).get(reverse("my_account"))
    assert (
        response.status_code in (302, 403, 404) or "Bridge repair" not in response.content.decode()
    )


# --- 0.82.0 calendar card: no Cancel ---------------------------------------------------------


@pytest.mark.scenario("events.calendar_card")
@pytest.mark.parametrize("who", ["president", "manager", "sole_owner", "tenant"])
def test_the_calendar_card_never_offers_cancel_this_event(world, as_, who):
    """0.82.0 (owner 2026-12-07): "Cancel this event" lives on the event's own
    page only (for those allowed), never on the Calendar card; RSVP and Add to
    calendar stay on the card."""
    from comms import rsvp
    from comms import services as comms

    ev = comms.create_event(
        title="Bake sale (persona)",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=world.user("president"),
    )
    rsvp.save_settings(ev, enabled=True, actor=world.user("president"))
    client = as_(who)
    page = client.get(reverse("calendar")).content.decode()
    assert 'data-testid="calendar-rows"' in page, "0.82.0 calendar rows marker missing"
    rows = page.split('data-testid="calendar-rows"')[1].split("</ul>")[0]
    assert "Bake sale" in rows
    assert 'data-testid="cancel-event"' not in rows and "Cancel this event" not in rows
    event_page = client.get(reverse("event_detail", args=[ev.pk])).content.decode()
    can_cancel = who in ("president", "manager")
    assert ('data-testid="cancel-event"' in event_page) == can_cancel, who


# --- 0.82.0 committees assign bring items to a home -------------------------------------------


@pytest.mark.scenario("events.bring_assign")
@pytest.mark.parametrize("who", ["other_committee"])
def test_the_social_committee_assigns_a_bring_item_and_the_home_is_told(world, effects, who):
    from comms import social

    assign = getattr(social, "assign_bring_item", None)  # 0.82.0 (claude/b082-events)
    assert assign, "0.82.0: comms.social has no assign_bring_item on this branch"
    ev = social.create_event(
        world.committees["social"],
        title="Chili cook-off (persona)",
        starts_at=timezone.now() + datetime.timedelta(days=8),
        location="Clubhouse",
        actor=world.user(who),
    )
    line = assign(
        ev,
        person_id=world["joint_a"].person.pk,
        lot_id=world.lots["joint"].pk,
        item="Cornbread",
        actor=world.user(who),
    )
    assert line.assigned_lot_id == world.lots["joint"].pk
    # The person named is emailed; nobody outside the home is.
    told = [m for m in effects.emailed("joint_a") if "Asked to bring" in m.subject]
    assert told and "Cornbread" in told[-1].body, "joint_a was not told of the bring item"
    assert not [m for m in effects.emailed("sole_owner") if "Asked to bring" in m.subject]


@pytest.mark.scenario("events.bring_assign")
@pytest.mark.parametrize("who", ["committee_member", "sole_owner", "tenant"])
def test_only_the_events_committee_assigns_bring_items(world, who):
    from comms import social

    assign = getattr(social, "assign_bring_item", None)
    assert assign, "0.82.0: comms.social has no assign_bring_item on this branch"
    ev = social.create_event(
        world.committees["social"],
        title="Chili cook-off (persona)",
        starts_at=timezone.now() + datetime.timedelta(days=8),
        location="Clubhouse",
        actor=world.user("other_committee"),
    )
    with pytest.raises(Exception):  # noqa: B017
        assign(
            ev,
            person_id=world["joint_a"].person.pk,
            lot_id=world.lots["joint"].pk,
            item="Cornbread",
            actor=world.user(who),
        )


# --- 0.82.0 People: sign-in methods ----------------------------------------------------------


@pytest.mark.scenario("people.signin_methods")
@pytest.mark.parametrize("who", P.BOARD)
def test_people_shows_each_logins_sign_in_methods_and_the_csv_has_them(world, as_, who):
    client = as_(who)
    text = client.get(reverse("people")).content.decode()
    assert "Sign-in" in text or "sign-in" in text
    assert "Authenticator" in text or "authenticator" in text
    csv = client.get(reverse("people"), {"format": "csv"})
    assert csv.status_code == 200
    assert b"sign-in" in csv.content.lower()


@pytest.mark.scenario("people.signin_methods")
@pytest.mark.parametrize("who", ["manager", "sysadmin", "sole_owner"])
def test_people_is_the_boards(world, as_, who):
    assert as_(who).get(reverse("people")).status_code in (403, 404)


# --- 0.82.0 sysadmin Error reports -----------------------------------------------------------


@pytest.mark.scenario("sysadmin.error_reports")
@pytest.mark.parametrize("who", ["sysadmin"])
def test_the_sysadmin_reads_and_exports_error_reports(world, as_, who):
    client = as_(who)
    assert client.get(_url("error_reports")).status_code == 200  # GUESS
    assert client.get(_url("error_reports"), {"format": "csv"}).status_code == 200


@pytest.mark.scenario("sysadmin.error_reports")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "sole_owner"])
def test_error_reports_are_the_sysadmins_only(world, as_, who):
    assert as_(who).get(_url("error_reports")).status_code in (403, 404)
