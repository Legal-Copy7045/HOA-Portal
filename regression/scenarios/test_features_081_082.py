"""Scenarios for 0.81.0 and 0.82.0 (written ahead of their merge, B083;
reconciled with claude/integ-082, which this branch now includes).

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

pytestmark = pytest.mark.django_db


def _url(name, *args):
    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        pytest.fail(f"page {name!r} is missing (0.81.0/0.82.0)")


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
def test_our_community_shows_cards_by_role_and_no_directory_names(world, as_, effects, who):
    response = as_(who).get(_url("our_community"))
    text = response.content.decode()
    if who == "sysadmin":
        assert response.status_code in (403, 404)
        assert world.committees["landscaping"].name not in text
        assert effects.nothing_changed(), effects.changes()
        return
    assert response.status_code == 200, f"{who}: {response.status_code}"
    # The committees card lists the committees with their purpose (0.81.0).
    assert world.committees["landscaping"].name in text, f"{who}: no committees card"
    for other in ("joint_a", "mixed_sole", "paper_owner"):
        if other != who:
            assert world[other].person.display_name not in text, f"{who} sees {other}'s name"


@pytest.mark.scenario("community.our_community", persona="former_owner")
def test_a_former_owner_has_no_our_community_page(world, as_, effects):
    response = as_("former_owner").get(_url("our_community"))
    assert response.status_code in (302, 403, 404)
    assert world.committees["landscaping"].name not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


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
def test_tenants_and_former_owners_do_not_see_the_levy_in_an_account(
    world, as_, effects, levied, who
):
    effects.mark()
    response = as_(who).get(reverse("my_account"))
    assert response.status_code in (200, 302, 403, 404)
    assert "Bridge repair" not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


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
def test_only_the_events_committee_assigns_bring_items(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from comms import social
    from comms.models import BringItem
    from core.scoping import system_access

    assign = getattr(social, "assign_bring_item", None)
    assert assign, "0.82.0: comms.social has no assign_bring_item on this branch"
    ev = social.create_event(
        world.committees["social"],
        title="Chili cook-off (persona)",
        starts_at=timezone.now() + datetime.timedelta(days=8),
        location="Clubhouse",
        actor=world.user("other_committee"),
    )
    effects.mark()
    with pytest.raises((PermissionDenied, social.SocialError)):
        assign(
            ev,
            person_id=world["joint_a"].person.pk,
            lot_id=world.lots["joint"].pk,
            item="Cornbread",
            actor=world.user(who),
        )
    with system_access("persona bring list"):
        assert not BringItem.objects.filter(event=ev, item="Cornbread").exists()
    assert effects.nothing_changed(), effects.changes()


# --- 0.82.0 People: sign-in methods ----------------------------------------------------------


@pytest.mark.scenario("people.signin_methods")
@pytest.mark.parametrize("who", P.BOARD)
def test_people_shows_sign_in_methods_and_the_csv_lists_every_login_once(world, as_, effects, who):
    """mfa_debug handback scenarios 1-2: the column names the method types, never a
    phone number; the CSV has one row per login, none for people without one."""
    import csv
    import io

    client = as_(who)
    page = client.get(reverse("people")).content.decode()
    assert "Sign-in methods" in page
    assert reverse("people_signin_methods") in page
    assert P.PHONE_NUMBER not in page and "555-0199" not in page
    effects.mark()
    response = client.get(reverse("people_signin_methods"))
    assert response.status_code == 200
    assert 'filename="sign-in-methods-' in response["Content-Disposition"]
    rows = list(csv.DictReader(io.StringIO(response.content.decode())))
    names = [r["Name"] for r in rows]
    for key in ("sole_owner", "phone_only", "manager", "sysadmin"):
        assert names.count(world[key].person.display_name) == 1, key
    for key in ("paper_no_login", "household_no_login", "sole_no_login"):
        assert world[key].person.display_name not in names, key
    phone_row = next(r for r in rows if r["Name"] == world["phone_only"].person.display_name)
    assert "Text message" in phone_row["Sign-in methods"]
    assert P.PHONE_NUMBER not in response.content.decode()
    exported = effects.audit("people.signin_methods_exported")
    assert len(exported) == 1 and set(exported[0].metadata) == {"rows"}


@pytest.mark.scenario("people.signin_methods")
@pytest.mark.parametrize("who", ["sole_owner", "phone_only", "manager", "sysadmin", "auditor"])
def test_the_sign_in_methods_csv_is_the_boards_only(world, as_, effects, who):
    """Scenarios 3-5: homeowners, the manager and the sysadmin get 403, nothing
    audited; People itself is refused to them too."""
    client = as_(who)
    effects.mark()
    response = client.get(reverse("people_signin_methods"))
    assert response.status_code == 403
    assert world["paper_no_login"].person.display_name.encode() not in response.content
    people = client.get(reverse("people"))
    assert people.status_code in (403, 404), f"{who} opened People"
    assert world["paper_no_login"].person.display_name not in people.content.decode()
    assert not effects.audit("people.signin_methods_exported")
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("people.signin_methods", persona="anonymous")
def test_signed_out_the_csv_and_error_reports_send_you_to_sign_in(world, as_, effects):
    """Scenario 6."""
    client = as_("anonymous")
    for url in (reverse("people_signin_methods"), reverse("error_reports")):
        response = client.get(url)
        assert response.status_code == 302 and "login" in response["Location"], url
        assert b"persona.example.com" not in response.content
    response = client.post(reverse("error_reports_export"), {"format": "json"})
    assert response.status_code == 302 and "login" in response["Location"]
    assert not effects.audit("system.error_report_exported")
    assert effects.nothing_changed(), effects.changes()


# --- 0.82.0 sysadmin Error reports -----------------------------------------------------------


@pytest.mark.scenario("sysadmin.error_reports")
@pytest.mark.parametrize("who", ["sysadmin"])
def test_the_sysadmin_reads_and_exports_error_reports(world, as_, effects, who):
    """Scenarios 7 and 9: the page, then JSON and text downloads with no personal
    data, one audit event each."""
    client = as_(who)
    assert client.get(reverse("error_reports")).status_code == 200
    for kind, ext in (("json", ".json"), ("text", ".txt")):
        effects.mark()
        response = client.post(reverse("error_reports_export"), {"format": kind})
        assert response.status_code == 200, kind
        assert ext in response["Content-Disposition"], kind
        body = response.content.decode()
        if kind == "json":
            assert '"error_report"' in body and '"window_days": 7' in body
        else:
            assert body.startswith("Error report") and "the last 7 days" in body
        for private in (world["sole_owner"].email, P.PHONE_NUMBER, "@persona.example.com"):
            assert private not in body, (kind, private)
        events = effects.audit("system.error_report_exported")
        assert len(events) == 1 and events[0].metadata.get("kind") == kind


@pytest.mark.scenario("sysadmin.error_reports")
@pytest.mark.parametrize("who", ["president", "manager", "auditor", "sole_owner", "phone_only"])
def test_error_reports_are_the_sysadmins_only(world, as_, effects, who):
    """Scenario 10: 403 for the page and the export, nothing exported or audited."""
    client = as_(who)
    assert client.get(reverse("error_reports")).status_code == 403
    response = client.post(reverse("error_reports_export"), {"format": "json"})
    assert response.status_code == 403
    assert not effects.audit("system.error_report_exported")


def _asked(world, item="Cornbread"):
    from comms import social

    ev = social.create_event(
        world.committees["social"],
        title="Chili cook-off (persona)",
        starts_at=timezone.now() + datetime.timedelta(days=8),
        location="Clubhouse",
        actor=world.user("other_committee"),
    )
    return social.assign_bring_item(
        ev,
        person_id=world["joint_a"].person.pk,
        lot_id=world.lots["joint"].pk,
        item=item,
        actor=world.user("other_committee"),
    )


@pytest.mark.scenario("events.bring_assign")
@pytest.mark.parametrize("who", ["joint_a", "joint_b", "authorized"])
def test_anyone_in_the_asked_home_accepts(world, who):
    """The household (owners and authorized contacts) answers for the home."""
    from comms import social

    line = social.answer_assignment(_asked(world), accept=True, actor=world.user(who))
    assert line.assignment == "accepted"


@pytest.mark.scenario("events.bring_assign")
@pytest.mark.parametrize("who", ["joint_b"])
def test_a_decline_takes_the_line_off_and_tells_the_committee(world, effects, who):
    from comms import social

    line = _asked(world)
    effects.mark()
    line = social.answer_assignment(line, accept=False, actor=world.user(who))
    assert line.assignment == "declined" and line.removed
    assert effects.audit("event.bring_assignment_declined")
    assert effects.emailed("other_committee"), "the committee was not told"
    assert not effects.emailed("sole_owner")


@pytest.mark.scenario("events.bring_assign")
@pytest.mark.parametrize("who", ["sole_owner", "view_only", "tenant", "other_committee"])
def test_nobody_outside_the_home_answers_for_it(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from comms import social

    line = _asked(world)
    effects.mark()
    with pytest.raises((PermissionDenied, social.SocialError)):
        social.answer_assignment(line, accept=True, actor=world.user(who))
    line.refresh_from_db()
    assert line.assignment == "asked", f"{who} answered for another home"
    assert effects.nothing_changed(), effects.changes()
