"""People and setup, walked as the personas (B084, area "people and setup").

Covers the home picker, fresh second-factor checks, the homes' town line,
merging duplicate people, shortening an account recovery, the register
import's conflicts, the owners' roll-out, community settings (time zone,
logo, keeping every record, the settings page), the Setup guide (who may use
it, progress, order and review), View as a person, the welcome letter and the
board offices.

How the walk is built (owner, 2026-12-08: "robust ... no quick and dirty"):

* ``matrix.DECISIONS`` decides every persona for every function this file
  adds: allowed, refused, or not applicable with a written reason. The
  scenarios are parametrized from it, and test_catalogue_guard.py checks it.
* Allowed scenarios assert the outcome: the records with their fields, the
  audit row (event, actor, no personal data), and the emails (recipients by
  persona and the facts, not tone wording, which the 0.85.0 wording pass may
  change) and PDFs the feature produces.
* Refusals assert the exact answer and that nothing happened. A signed-in
  persona without the permission gets 403. Anonymous visitors, and the
  invited login with no second factor yet, are sent to sign in. "Nothing
  happened" means no record, no email and no state change.
* ``VARIANTS`` names the settings that change a function's behavior
  (initial setup mode, the security level, the Setup guide's step states,
  phone sign-in codes, first-month proration). ``@covers`` records which
  scenario walks which state, and a guard test requires each declared state
  to be walked. This is a local stand-in for the persona suite's variants
  mechanism, to be switched over when it lands.
* Entry points are the real pages, through the test client, as a persona
  signed in with the password and the authenticator code. A service is
  called directly only to set up a scenario or where no page exists, and a
  comment says so.
* Fresh second-factor checks come from the session the persona signed in
  with. A stale check is made by ageing that session's entry, and passing
  the re-check by dating it now (as the re-check page records it). The check
  itself is never switched off. The register's virus scan is replaced at the
  module's test seam (``register_import.scan``), as the unit tests do.
* Dates are relative to today, or a fixed day of next month: no scenario
  depends on the time of day or on another scenario's data.

Fictional data only.
"""

from __future__ import annotations

import calendar
import datetime
import re
import time

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

BOARD = list(P.BOARD)
NOT_ON_A_DEED = ["tenant", "authorized", "view_only", "sysadmin"]


# =============================================================================================
# Every persona decided for every function: matrix.DECISIONS (guarded by
# test_catalogue_guard.py); the scenarios below are parametrized from it.
# =============================================================================================


def refused_personas(function: str) -> list[str]:
    from regression.scenarios import matrix

    return list(matrix.DECISIONS[function].refused)


def allowed_personas(function: str) -> list[str]:
    from regression.scenarios import matrix

    refused = set(matrix.DECISIONS[function].refused)
    return [k for k in matrix.BY_KEY[function].who if k not in refused]


# The settings that change what a function does, and the states each must be walked in.
VARIANTS = {
    "fresh_check.sensitive": {"security_level": ("high", "medium", "low")},
    "person.merge": {
        "setup_mode": ("on", "off"),
        "security_level": ("high", "medium", "low"),
        # Its approval rule (D181; the owner's starting value is "one").
        "approval:community.person_merge.approvers": ("one", "other"),
    },
    "recovery.shorten": {
        "setup_mode": ("on", "off"),
        "security_level": ("high", "medium", "low"),
        # Its approval rule (D181; the owner's starting value is "one").
        "approval:accounts.recovery_shorten.approvers": ("one", "other"),
    },
    "settings.page": {"security_level": ("high", "medium", "low")},
    "setup.wizard": {
        "step_state": ("to_do", "completed", "skipped", "switched_off"),
        "phone_signin": ("on", "off"),
    },
    "setup.progress": {"setup_mode": ("on", "off")},
    "register.conflicts": {"prorate_first_month": ("on", "off")},
    "welcome.letter": {"welcome_after_sale": ("on", "off")},
    "preview.view_as_person": {"test_system": ("on", "off")},
}
_COVERED: set[tuple[str, str, str]] = set()


def covers(function: str, setting: str, *states: str):
    """Record that the decorated scenario walks ``function`` with ``setting``
    in each of ``states`` (checked against VARIANTS by a guard test)."""

    def mark(fn):
        for state in states:
            _COVERED.add((function, setting, state))
        return fn

    return mark


# =============================================================================================
# Helpers
# =============================================================================================


def _assert_refused(response, who: str) -> None:
    """The exact refusal: a signed-in persona without the permission gets 403;
    anonymous visitors are sent to sign in. The invited login with no second
    factor yet is signed out by the first page it opens (its setup window
    closes: "setup expired") and every later page sends it to sign in."""
    if who == "anonymous":
        assert response.status_code == 302, f"{who}: {response.status_code}"
        assert response["Location"].startswith(reverse("account_login")), response["Location"]
    elif who == "unenrolled":
        assert response.status_code == 302, f"{who}: {response.status_code}"
        where = response["Location"]
        assert where.startswith(reverse("account_setup_expired")) or where.startswith(
            reverse("account_login")
        ), where
    else:
        assert response.status_code == 403, f"{who}: {response.status_code}"


def _messages(response) -> list[str]:
    from django.contrib.messages import get_messages

    return [str(m) for m in get_messages(response.wsgi_request)]


def _days_ago(n: int) -> datetime.date:
    return timezone.localdate() - datetime.timedelta(days=n)


def _next_month() -> tuple[int, int]:
    first = timezone.localdate().replace(day=1)
    nxt = (first + datetime.timedelta(days=32)).replace(day=1)
    return nxt.year, nxt.month


def _stale(client, seconds: int = 3600) -> None:
    """Age the session's second-factor entries by ``seconds`` (an hour by
    default: past any window, which is at most 30 minutes)."""
    from core import fresh_mfa

    session = client.session
    entries = session.get(fresh_mfa.SESSION_KEY) or []
    session[fresh_mfa.SESSION_KEY] = [{**e, "at": float(e.get("at", 0)) - seconds} for e in entries]
    session.save()


def _refresh(client) -> None:
    """The persona passes the re-check page: the session's second-factor
    entry is dated now (as allauth's re-authentication records it). Signing
    in again within the same 30 seconds would reuse the authenticator code,
    which allauth rightly refuses."""
    from core import fresh_mfa

    session = client.session
    entries = session.get(fresh_mfa.SESSION_KEY) or []
    assert entries, "the persona signed in with a second factor"
    session[fresh_mfa.SESSION_KEY] = [{**e, "at": time.time()} for e in entries]
    session.save()


def _asks_for_the_check(response) -> None:
    assert response.status_code == 302, response.status_code
    assert "reauthenticate" in response["Location"], response["Location"]


def _get(model, **kw):
    from core.scoping import system_access

    with system_access("persona people and setup"):
        return model.objects.get(**kw)


def _count(model, **kw) -> int:
    from core.scoping import system_access

    with system_access("persona people and setup"):
        return model.objects.filter(**kw).count()


def _person(pk):
    from community.models import Person

    return _get(Person, pk=pk)


def _new_lot(number: int, street: str):
    """Setup: a home on the register (the register import is walked in its own scenarios)."""
    from community.models import Lot
    from core.scoping import system_access

    with system_access("persona people and setup"):
        return Lot.objects.create(number=number, street_address=street)


def _new_person(name: str, email: str = ""):
    """Setup: a person record with no login (as the register or People records one)."""
    from community import services
    from core.policy import SYSTEM

    return services.record_person(display_name=name, email=email, actor=SYSTEM)


def _new_owner(name: str, email: str, lot, days: int = 200):
    from community import services
    from core.policy import SYSTEM

    person = _new_person(name, email)
    services.record_ownership(person=person, lot=lot, start_date=_days_ago(days), actor=SYSTEM)
    return _person(person.pk)


def _account(lot):
    from community.models import Account
    from core.scoping import system_access

    with system_access("persona people and setup"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def _pdf_text(data: bytes) -> str:
    from core.tests.pdftext import pdf_text

    return pdf_text(data)


def _set_level(level: str) -> None:
    """Setup: the community's security level. Lowering it from a page needs two
    board members and a 7-day notice (walked in test_finance_more.py); the
    scenarios here only need to be at a level."""
    from core import security_level

    security_level.set_initial(level)
    assert security_level.current() == level


def _setup_mode(state: str) -> None:
    """Setup: initial setup mode (D112) on for a fresh install, off as the
    persona community runs (re-entering it from a page is a test-server
    sysadmin step walked elsewhere)."""
    from core import setup_mode

    if state == "on":
        setup_mode.start(reason="persona: fresh install")
    assert setup_mode.on() is (state == "on")


@pytest.fixture
def clean_scan(monkeypatch):
    from community import register_import as ri
    from documents.models import ScanResult

    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))


@pytest.fixture
def test_system(settings):
    """View as a person exists only on test systems (owner 2026-11-30)."""
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    return settings


@pytest.fixture
def memory_files(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }


# =============================================================================================
# Guards: the decisions and the variants
# =============================================================================================


def test_every_declared_variant_state_is_walked():
    declared = {
        (f, s, v) for f, settings in VARIANTS.items() for s, vs in settings.items() for v in vs
    }
    assert sorted(declared - _COVERED) == [], "a declared state has no scenario"
    assert sorted(_COVERED - declared) == [], "a scenario walks a state VARIANTS does not declare"


# =============================================================================================
# 1. The home picker (address_045, D96)
# =============================================================================================


def _suggest(client, q):
    return client.get(reverse("home_suggest"), {"q": q})


@pytest.mark.scenario("home_picker.suggest")
@pytest.mark.parametrize("who", allowed_personas("home_picker.suggest"))
def test_a_member_finds_every_home_by_address_with_owner_names_only(world, as_, effects, who):
    """Owner's decision (D96): homes and owners are public in the community;
    never contact details or money; at most ten results; never audited."""
    client = as_(who)
    effects.mark()  # after the sign-in's own audit rows
    response = _suggest(client, "Persona Lane")
    assert response.status_code == 200
    results = response.json()["results"]
    assert len(results) == 10, "at most ten results"
    body = response.content.decode()
    assert "@" not in body and "$" not in body and "balance" not in body.lower()
    lot = world["sole_owner"].lot
    (first,) = [r for r in _suggest(client, lot.label).json()["results"] if r["label"] == lot.label]
    assert first["owners"] == world["sole_owner"].person.display_name
    joint = world["joint_a"].lot
    (row,) = [
        r for r in _suggest(client, joint.label).json()["results"] if r["label"] == joint.label
    ]
    assert world["joint_a"].person.display_name in row["owners"]
    assert world["joint_b"].person.display_name in row["owners"]
    assert effects.audit() == [], "a home-picker query is never audited"


@pytest.mark.scenario("home_picker.suggest")
@pytest.mark.parametrize("who", refused_personas("home_picker.suggest"))
def test_no_current_community_role_gets_no_homes(world, as_, effects, who):
    client = as_(who)
    effects.mark()
    response = _suggest(client, "Persona Lane")
    if who in ("former_owner", "sysadmin"):
        assert response.status_code == 200 and response.json() == {"results": []}
    else:
        _assert_refused(response, who)
    # Nothing about the query is audited (a sysadmin's requests and the
    # unenrolled login's closed setup window are audited by their own rules).
    assert [
        e.action for e in effects.audit() if not e.action.startswith(("auth.", "sysadmin.request"))
    ] == []


@pytest.mark.scenario("home_picker.suggest", persona="president")
def test_the_home_picker_refuses_a_post_even_from_the_board(world, as_, effects):
    client = as_("president")
    effects.mark()
    response = client.post(reverse("home_suggest"), {"q": "Persona"})
    assert response.status_code == 405 and b"Persona Lane" not in response.content
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("home_picker.suggest", persona="treasurer")
def test_an_ownerless_home_is_found_with_no_owner_names(world, as_):
    """D175: a home on the register with nobody on the deed still appears."""
    lot = _new_lot(601, "601 Unbuilt Persona Court (fictional)")
    results = _suggest(as_("treasurer"), "Unbuilt Persona").json()["results"]
    assert [(r["label"], r["owners"]) for r in results] == [(lot.label, "")]


@pytest.mark.scenario("home_picker.suggest", persona="secretary")
def test_the_secretary_reports_a_violation_by_typing_the_homes_address(world, as_, effects):
    from compliance.models import Violation

    lot = world["paper_owner"].lot
    client = as_("secretary")
    before = _count(Violation)
    response = client.post(
        reverse("violations"),
        {
            "lot": lot.label.lower(),
            "category": "other",
            "description": "Trailer on the lawn (persona)",
            "observed_on": _days_ago(1).isoformat(),
        },
    )
    assert response.status_code == 302
    assert _count(Violation) == before + 1
    v = _get(Violation, description="Trailer on the lawn (persona)")
    assert (v.lot_id, v.category, v.observed_on) == (lot.pk, "other", _days_ago(1))
    event = effects.audit("violation.reported")[-1]
    assert event.actor_id == world.user("secretary").pk
    assert lot.street_address not in str(event.metadata)


@pytest.mark.scenario("home_picker.suggest", persona="secretary")
def test_text_that_names_no_home_saves_nothing_and_offers_close_matches(world, as_):
    from compliance.models import Violation

    before = _count(Violation)
    response = as_("secretary").post(
        reverse("violations"),
        {
            "lot": "Persona",
            "category": "other",
            "description": "Unclear home (persona)",
            "observed_on": _days_ago(1).isoformat(),
        },
    )
    assert response.status_code == 200 and "Did you mean" in response.content.decode()
    assert _count(Violation) == before


@pytest.mark.scenario("home_picker.suggest", persona="director")
def test_the_director_sets_a_homes_neighbors_by_address(world, as_):
    from arc import signoffs

    lot = world["sole_owner"].lot
    left, right = world["joint_a"].lot, world["paper_owner"].lot
    response = as_("director").post(
        reverse("arc_neighbors"),
        {"lot": str(lot.number), "left": left.label, "right": right.label, "others": ""},
    )
    assert response.status_code == 302
    sides = signoffs.neighbor_sides(lot)
    assert (sides["left"], sides["right"], sides["other"]) == (left, right, [])


@pytest.mark.scenario("home_picker.suggest")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "tenant", "arc_reviewer"])
def test_home_neighbors_are_the_boards_alone(world, as_, effects, who):
    from arc import signoffs

    lot = world["sole_owner"].lot
    client = as_(who)
    effects.mark()
    assert client.get(reverse("arc_neighbors")).status_code == 403
    response = client.post(
        reverse("arc_neighbors"), {"lot": str(lot.number), "left": world["joint_a"].lot.label}
    )
    assert response.status_code == 403
    assert signoffs.neighbor_sides(lot)["left"] is None
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("home_picker.suggest", persona="two_lots")
def test_an_owner_of_two_homes_requests_a_resale_certificate_only_for_their_own(world, as_):
    from ledger.models import ResaleRequest

    client = as_("two_lots")
    page = client.get(reverse("resales")).content.decode()
    for lot in world["two_lots"].lots:
        assert lot.label in page
    assert world["sole_owner"].lot.label not in page
    before = _count(ResaleRequest)
    client.post(reverse("resales"), {"lot": world["sole_owner"].lot.pk, "requester_name": "Agent"})
    assert _count(ResaleRequest) == before, "another home's lot is never accepted"


# =============================================================================================
# 2. Fresh second-factor checks (fresh_checks_059, D168)
# =============================================================================================


@pytest.mark.scenario("fresh_check.sensitive", persona="president")
def test_the_president_granting_a_role_is_asked_for_a_fresh_check_first(world, as_, effects):
    from community.models import Role, RoleAssignment

    target = _new_person("Pat Fictional [fresh role]")
    client = as_("president")
    _stale(client)
    url = reverse("person_add_role", args=[target.pk])
    data = {"role": Role.AUDITOR, "start_date": _days_ago(0).isoformat()}
    _asks_for_the_check(client.post(url, data))
    assert _count(RoleAssignment, person=target) == 0
    assert not effects.audit("role.granted")
    _refresh(client)
    assert client.post(url, data).status_code == 302
    row = _get(RoleAssignment, person=target)
    assert (row.role, row.start_date) == (Role.AUDITOR, _days_ago(0))
    event = effects.audit("role.granted")[-1]
    assert event.actor_id == world.user("president").pk
    assert "Pat Fictional" not in str(event.metadata)


@pytest.mark.scenario("fresh_check.sensitive", persona="secretary")
def test_the_secretary_starts_a_sign_in_reset_only_after_a_fresh_check(world, as_, effects):
    from accounts.models import MfaReset, VerificationMethod

    owner = world["sole_owner"]
    client = as_("secretary")
    _stale(client)
    url = reverse("reset_start", args=[owner.person.pk])
    _asks_for_the_check(client.post(url, {"verification_method": VerificationMethod.IN_PERSON}))
    assert _count(MfaReset, subject=owner.user) == 0
    _refresh(client)
    response = client.post(url, {"verification_method": VerificationMethod.IN_PERSON})
    assert response.status_code == 302
    reset = _get(MfaReset, subject=owner.user)
    assert reset.started_by == world.user("secretary") and reset.approved_at is None
    assert effects.audit("mfa_reset.started")[-1].actor_id == world.user("secretary").pk


@pytest.mark.scenario("fresh_check.sensitive", persona="treasurer")
def test_a_sign_in_reset_is_approved_by_a_different_board_member_with_a_fresh_check(
    world, as_, effects
):
    from accounts.models import MfaReset, VerificationMethod
    from core import approval_rules as ar

    # The rule set to "one who did not start it" (the owner's starting value,
    # one board member, is walked in core/tests/test_approval_rules_start.py).
    ar._record("accounts.mfa_reset", ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    owner = world["sole_owner"]
    secretary = as_("secretary")
    secretary.post(
        reverse("reset_start", args=[owner.person.pk]),
        {"verification_method": VerificationMethod.IN_PERSON},
    )
    reset = _get(MfaReset, subject=owner.user)
    # The starter's own approval is refused.
    response = secretary.post(reverse("reset_decide", args=[reset.pk, "approve"]))
    assert "different board member" in " ".join(_messages(response))
    reset.refresh_from_db()
    assert reset.approved_at is None
    treasurer = as_("treasurer")
    _stale(treasurer)
    _asks_for_the_check(treasurer.post(reverse("reset_decide", args=[reset.pk, "approve"])))
    reset.refresh_from_db()
    assert reset.approved_at is None
    _refresh(treasurer)
    assert treasurer.post(reverse("reset_decide", args=[reset.pk, "approve"])).status_code == 200
    reset.refresh_from_db()
    assert reset.approved_by == world.user("treasurer") and reset.approved_at is not None


@pytest.mark.scenario("fresh_check.sensitive")
@pytest.mark.parametrize("who", refused_personas("fresh_check.sensitive"))
def test_nobody_off_the_board_starts_a_sign_in_reset(world, as_, effects, who):
    from accounts.models import MfaReset, VerificationMethod

    client = as_(who)
    effects.mark()
    url = reverse("reset_start", args=[world["joint_a"].person.pk])
    _assert_refused(client.post(url, {"verification_method": VerificationMethod.IN_PERSON}), who)
    assert _count(MfaReset, subject=world.user("joint_a")) == 0
    assert effects.emails == [] and not effects.audit("mfa_reset.started")


def _phone(person, value="+12155550161"):
    """Setup: a phone on someone's record (the person's own My profile adds
    one in its own scenario)."""
    from community import services
    from core.policy import SYSTEM

    return services.add_contact_method(
        person, kind="phone", value=value, phone_type="mobile", actor=SYSTEM
    )


@pytest.mark.scenario("fresh_check.sensitive", persona="director")
def test_the_director_removing_someones_phone_without_a_fresh_check_is_refused_and_audited(
    world, as_, effects
):
    from community.models import ContactMethod

    owner = world["sole_owner"]
    method = _phone(owner.person)
    client = as_("director")
    _stale(client)
    effects.mark()
    _asks_for_the_check(client.post(reverse("contact_method_remove", args=[method.pk])))
    assert _count(ContactMethod, pk=method.pk) == 1
    refused = effects.audit("contact.staff_change_refused")[-1]
    assert refused.metadata == {"person_id": owner.person.pk, "reason": "not_fresh"}
    assert refused.outcome == "denied" and refused.actor_id == world.user("director").pk
    assert effects.emails == []


@pytest.mark.scenario("fresh_check.sensitive", persona="director")
def test_the_director_removes_someones_phone_after_a_fresh_check_and_the_person_is_told(
    world, as_, effects
):
    from community.models import ContactMethod

    owner = world["sole_owner"]
    method = _phone(owner.person)
    client = as_("director")
    effects.mark()
    response = client.post(reverse("contact_method_remove", args=[method.pk]))
    assert response.status_code == 302
    assert response["Location"] == reverse("person_detail", args=[owner.person.pk])
    assert _count(ContactMethod, pk=method.pk) == 0
    removed = effects.audit("contact.method_removed")[-1]
    assert removed.metadata == {"kind": "phone", "by_staff": True}
    assert removed.actor_id == world.user("director").pk
    # The person is told at their address; the notice carries no number.
    told = effects.emailed("sole_owner")
    assert told, "the person is told of a staff change"
    assert "0161" not in told[-1].body
    assert not effects.emailed("director")


@pytest.mark.scenario("fresh_check.sensitive", persona="sole_owner")
def test_an_owner_adds_their_own_phone_without_a_staff_check(world, as_, effects):
    from community.models import ContactMethod

    owner = world["sole_owner"]
    client = as_("sole_owner")
    effects.mark()
    response = client.post(
        reverse("my_profile"),
        {"section": "phone_add", "phone_type": "home", "number": "215-555-0142", "label": ""},
    )
    assert response.status_code == 302
    row = _get(ContactMethod, person=owner.person, kind="phone")
    assert (row.value, row.phone_type) == ("+12155550142", "home")
    added = effects.audit("contact.method_added")[-1]
    assert added.metadata == {"kind": "phone"} and added.actor_id == owner.user.pk
    assert not effects.audit("contact.staff_change_refused")
    assert not effects.audit("contact.staff_change_notice")


@pytest.mark.scenario("fresh_check.sensitive")
@pytest.mark.parametrize("who", ["president", "director"])
def test_a_fresh_board_member_still_cannot_grant_themselves_a_role_office_or_home(
    world, as_, effects, who
):
    """No self-grants: a fresh check proves who is acting, never that they may
    appoint or record themselves. Each refusal says so and records nothing."""
    from community.models import Office, OfficeHolding, Ownership, Role, RoleAssignment

    me = world[who]
    client = as_(who)
    today = _days_ago(0).isoformat()
    attempts = (
        ("person_add_role", {"role": Role.AUDITOR, "start_date": today}),
        ("person_add_office", {"office": Office.TREASURER, "start_date": today}),
        (
            "person_add_ownership",
            {
                "lot": world["paper_owner"].lot.label,
                "ownership_type": "sole",
                "start_date": today,
                "joins_household": "on",
            },
        ),
    )
    roles, offices = (
        _count(RoleAssignment, person=me.person),
        _count(OfficeHolding, person=me.person),
    )
    homes = _count(Ownership, person=me.person)
    for name, data in attempts:
        response = client.post(reverse(name, args=[me.person.pk]), data)
        assert response.status_code == 302, name
        assert any("yourself" in m for m in _messages(response)), (name, _messages(response))
    assert _count(RoleAssignment, person=me.person) == roles
    assert _count(OfficeHolding, person=me.person) == offices
    assert _count(Ownership, person=me.person) == homes
    assert not effects.audit("role.granted") and not effects.audit("ownership.recorded")


@pytest.mark.scenario("fresh_check.sensitive", persona="secretary")
def test_an_ordinary_step_needs_no_fresh_check(world, as_):
    """D168: reporting a violation (an ordinary step) works on a session whose
    second factor is an hour old."""
    from compliance.models import Violation

    client = as_("secretary")
    _stale(client)
    response = client.post(
        reverse("violations"),
        {
            "lot": world["joint_a"].lot.label,
            "category": "other",
            "description": "Stale session report (persona)",
            "observed_on": _days_ago(1).isoformat(),
        },
    )
    assert response.status_code == 302
    assert _count(Violation, description="Stale session report (persona)") == 1


@covers("fresh_check.sensitive", "security_level", "high", "medium", "low")
@pytest.mark.scenario("fresh_check.sensitive", persona="treasurer")
@pytest.mark.parametrize("level", ["high", "medium", "low"])
def test_a_ten_minute_old_check_is_fresh_at_medium_and_low_but_not_at_high(world, as_, level):
    """One clock (D168): the window is the security level's preset, 5 minutes
    at High and 15 at Medium and Low."""
    from community.models import Role, RoleAssignment

    _set_level(level)
    target = _new_person(f"Robin Window [{level}]")
    client = as_("treasurer")
    _stale(client, seconds=10 * 60)
    response = client.post(
        reverse("person_add_role", args=[target.pk]),
        {"role": Role.AUDITOR, "start_date": _days_ago(0).isoformat()},
    )
    if level == "high":
        _asks_for_the_check(response)
        assert _count(RoleAssignment, person=target) == 0
    else:
        assert response["Location"] == reverse("person_detail", args=[target.pk])
        assert _count(RoleAssignment, person=target, role=Role.AUDITOR) == 1


# =============================================================================================
# 3. The homes' town line (home_town_line_0641)
# =============================================================================================

TOWN = "Exampletown, PA 00000"


def _profile_data(**extra):
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    return {
        "legal_name": profile.legal_name or "Oak Creek Farms HOA (persona)",
        "fiscal_year_start_month": profile.fiscal_year_start_month or 1,
        **extra,
    }


@pytest.mark.scenario("community.town_line")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_sets_the_town_line_and_letters_to_the_home_carry_it(
    world, as_, effects, who
):
    from community import services
    from community.models import CommunityProfile
    from ledger.letters import _recipients

    lot = world["paper_no_login"].lot
    assert services.home_mailing_address(lot) == lot.street_address
    response = as_(who).post(reverse("community_profile_save"), _profile_data(home_town_line=TOWN))
    assert response.status_code == 302
    assert CommunityProfile.get().home_town_line == TOWN
    event = effects.audit("community.home_town_line_changed")[-1]
    assert event.metadata == {"set": True} and event.actor_id == world.user(who).pk
    # A letter to the home of the paper owner without a login: street, then town.
    assert services.postal_address(world["paper_no_login"].person, lot) == (
        f"{lot.street_address}\n{TOWN}",
        "home",
    )
    assert _recipients(lot)[2] == f"{lot.street_address}\n{TOWN}"
    assert TOWN not in lot.label, "screens keep the street alone"
    # The same value again records no second change.
    as_(who).post(reverse("community_profile_save"), _profile_data(home_town_line=TOWN))
    assert len(effects.audit("community.home_town_line_changed")) == 1


@pytest.mark.scenario("community.town_line", persona="president")
def test_after_a_sale_the_town_line_goes_to_the_buyer_never_the_former_owner(world, as_):
    from community import services

    as_("president").post(reverse("community_profile_save"), _profile_data(home_town_line=TOWN))
    lot = world["former_owner"].lot
    assert services.postal_address(world["former_owner"].person, lot) == ("", "none")
    assert services.postal_address(world["buyer"].person, lot) == (
        f"{lot.street_address}\n{TOWN}",
        "home",
    )


@pytest.mark.scenario("community.town_line")
@pytest.mark.parametrize("who", refused_personas("community.town_line"))
def test_nobody_off_the_board_sets_the_town_line(world, as_, effects, who):
    from community.models import CommunityProfile

    client = as_(who)
    effects.mark()
    response = client.post(reverse("community_profile_save"), _profile_data(home_town_line=TOWN))
    _assert_refused(response, who)
    assert CommunityProfile.get().home_town_line == ""
    assert not effects.audit("community.home_town_line_changed") and effects.emails == []


@pytest.mark.scenario("community.town_line", persona="secretary")
def test_a_town_line_that_is_not_town_state_zip_is_refused_on_both_pages(world, as_, effects):
    from community.models import CommunityProfile

    client = as_("secretary")
    effects.mark()
    response = client.post(
        reverse("community_profile_save"),
        _profile_data(home_town_line="Somewhere"),
        follow=True,
    )
    assert "Anytown, PA 17000" in response.content.decode()  # the example of the right form
    response = client.post(
        reverse("setup_step", args=["community"]),
        {**_profile_data(home_town_line="Nope"), "action": "save"},
    )
    assert response.status_code == 200
    assert CommunityProfile.get().home_town_line == ""
    assert not effects.audit("community.home_town_line_changed")


# =============================================================================================
# 4. Merging duplicate people (person_merge_064, D-MERGE)
# =============================================================================================


def _twin(name="Robin Twin (persona)", email=""):
    return _new_person(name, email)


def _twin_with_history(lot_number=611):
    """Setup: a duplicate with history (an ownership of a home of its own)."""
    from community import services
    from core.policy import SYSTEM

    dup = _twin()
    lot = _new_lot(lot_number, f"{lot_number} Twin Persona Way (fictional)")
    services.record_ownership(person=dup, lot=lot, start_date=_days_ago(100), actor=SYSTEM)
    return _person(dup.pk), lot


def _confirm(client, dup, keeper):
    return client.post(reverse("person_merge_confirm", args=[dup.pk]), {"into": keeper.pk})


def _proposal_for(dup):
    from community.models import PersonMergeProposal

    return _get(PersonMergeProposal, duplicate=dup, outcome="")


@pytest.mark.scenario("person.merge")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_merges_a_duplicate_without_history_at_once(world, as_, effects, who):
    from community.models import ContactMethod, ContactMethodKind, MergeHow, PersonMerge

    keeper = world["sole_owner"].person
    dup = _twin(email="robin.twin@persona.example.com")
    _phone(dup, "+12155550162")
    client = as_(who)
    page = client.get(reverse("person_merge_confirm", args=[dup.pk]) + f"?into={keeper.pk}")
    assert page.status_code == 200 and "merges at once" in page.content.decode()
    effects.mark()
    response = _confirm(client, dup, keeper)
    assert response["Location"] == reverse("person_detail", args=[keeper.pk])
    assert _person(dup.pk).merged_into_id == keeper.pk
    row = _get(PersonMerge, duplicate=dup)
    assert (row.keeper_id, row.how, row.needs_second) == (keeper.pk, MergeHow.AT_ONCE, False)
    assert _count(ContactMethod, person=keeper, kind=ContactMethodKind.PHONE, value="+12155550162")
    # An email never goes onto a record with a sign-in.
    assert _person(keeper.pk).email == world["sole_owner"].email
    assert _count(ContactMethod, person=keeper, value="robin.twin@persona.example.com") == 0
    event = effects.audit("person.merged")[-1]
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {
        "merge_id": row.pk,
        "duplicate_id": dup.pk,
        "keeper_id": keeper.pk,
        "how": "at_once",
        "moved": 1,
    }
    # The merged record opens the keeper's page, which shows it.
    assert client.get(reverse("person_detail", args=[dup.pk])).url == reverse(
        "person_detail", args=[keeper.pk]
    )
    assert (
        "Also recorded as"
        in client.get(reverse("person_detail", args=[keeper.pk])).content.decode()
    )


@covers("person.merge", "security_level", "high", "medium", "low")
@pytest.mark.scenario("person.merge", persona="treasurer")
@pytest.mark.parametrize("level", ["high", "medium", "low"])
def test_a_duplicate_with_history_waits_for_a_second_board_member_at_every_level(
    world, as_, effects, level
):
    from core.my_items import items_for

    _set_level(level)
    dup, _lot = _twin_with_history()
    keeper = world["joint_a"].person
    client = as_("treasurer")
    page = client.get(reverse("person_merge_confirm", args=[dup.pk]) + f"?into={keeper.pk}")
    assert "a second board member must approve" in page.content.decode()
    response = _confirm(client, dup, keeper)
    proposal = _proposal_for(dup)
    assert response["Location"] == reverse("person_merge_proposal", args=[proposal.pk])
    assert (proposal.proposed_by, proposal.keeper_id) == (world.user("treasurer"), keeper.pk)
    assert _person(dup.pk).merged_into_id is None, "nothing moves before the approval"
    for other in ("president", "secretary", "director"):
        assert any("Merge Robin Twin" in i.title for i in items_for(world.user(other))), other
    assert not any("Merge Robin Twin" in i.title for i in items_for(world.user("treasurer")))


@pytest.mark.scenario("person.merge", persona="secretary")
def test_the_second_board_member_approves_and_the_ownership_moves_with_its_deed_date(
    world, as_, effects
):
    from community.models import MergeHow, Ownership, PersonMerge

    dup, lot = _twin_with_history()
    keeper = world["joint_a"].person
    _confirm(as_("treasurer"), dup, keeper)
    proposal = _proposal_for(dup)
    secretary = as_("secretary")
    assert secretary.get(reverse("person_merge_proposal", args=[proposal.pk])).status_code == 200
    effects.mark()
    response = secretary.post(
        reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"}
    )
    assert response["Location"] == reverse("person_detail", args=[keeper.pk])
    proposal.refresh_from_db()
    assert (proposal.outcome, proposal.decided_by) == ("approved", world.user("secretary"))
    assert _person(dup.pk).merged_into_id == keeper.pk
    old = _get(Ownership, person=dup, lot=lot)
    from core.scoping import system_access

    with system_access("persona"):
        new = Ownership.objects.active().get(person=keeper, lot=lot)
    assert old.end_date is not None and old.person_id == dup.pk  # ended, never reassigned
    assert (new.start_date, new.account_id) == (old.start_date, old.account_id)
    row = _get(PersonMerge, duplicate=dup)
    assert row.how == MergeHow.SECOND
    assert effects.audit("person.merged")[-1].actor_id == world.user("secretary").pk


@covers("person.merge", "setup_mode", "on", "off")
@covers("person.merge", "approval:community.person_merge.approvers", "other")
@pytest.mark.scenario("person.merge", persona="treasurer")
@pytest.mark.parametrize("mode", ["on", "off"])
def test_the_proposer_approves_alone_only_in_initial_setup_mode(world, as_, effects, mode):
    """With its approval rule (D181) at "one who did not start it": in
    initial setup mode (D112) one board member with a fresh check completes
    the merge alone (recorded as approved alone); outside it a different
    board member must."""
    from community.models import MergeHow, PersonMerge
    from core import approval_rules as ar
    from core.models import SoloApproval

    ar._record("community.person_merge", ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    _setup_mode(mode)
    dup, _lot = _twin_with_history(612)
    client = as_("treasurer")
    _confirm(client, dup, world["paper_owner"].person)
    proposal = _proposal_for(dup)
    response = client.post(
        reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"}
    )
    proposal.refresh_from_db()
    if mode == "on":
        assert _person(dup.pk).merged_into_id == world["paper_owner"].person.pk
        assert _get(PersonMerge, duplicate=dup).how == MergeHow.ALONE
        assert _count(SoloApproval, action="person.merge") == 1
    else:
        assert "different board member" in " ".join(_messages(response))
        assert proposal.outcome == "" and _person(dup.pk).merged_into_id is None
        assert _count(SoloApproval, action="person.merge") == 0


@covers("person.merge", "approval:community.person_merge.approvers", "one")
@pytest.mark.scenario("person.merge", persona="treasurer")
def test_with_its_starting_value_the_proposer_completes_the_merge(world, as_, effects):
    """The owner's starting value (2026-12-08): one board member, with a
    fresh check, recorded by name (not as setup mode) and emailed to the
    board."""
    from core.models import ApprovalRuleUse, SoloApproval

    dup, _lot = _twin_with_history(613)
    client = as_("treasurer")
    effects.mark()
    _confirm(client, dup, world["paper_owner"].person)
    if _person(dup.pk).merged_into_id is None:  # proposed first, then approved by its proposer
        proposal = _proposal_for(dup)
        response = client.post(
            reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"}
        )
        assert response.status_code in (200, 302), response
    assert _person(dup.pk).merged_into_id == world["paper_owner"].person.pk
    assert _count(ApprovalRuleUse, key="community.person_merge") == 1
    assert _count(SoloApproval, action="person.merge") == 0
    assert effects.audit("approval_rules.completed_alone")[-1].actor_id == (
        world.user("treasurer").pk
    )


@pytest.mark.scenario("person.merge", persona="treasurer")
def test_setup_mode_never_lets_a_board_member_merge_into_their_own_record(world, as_, effects):
    _setup_mode("on")
    dup = _twin()
    response = _confirm(as_("treasurer"), dup, world["treasurer"].person)
    assert "your own record" in " ".join(_messages(response))
    assert _person(dup.pk).merged_into_id is None


@pytest.mark.scenario("person.merge", persona="director")
def test_the_director_never_merges_a_record_that_shares_their_home(world, as_, effects):
    """D65 / SEC-001: the director is joint owner of the home the sole owner
    without a login holds; a merge into that record is refused on the page,
    and the refusal is audited as an own matter."""
    from community.models import PersonMergeProposal

    keeper = world["sole_no_login"].person
    dup = _twin(name="Sole Twin (persona)")
    client = as_("director")
    effects.mark()
    response = _confirm(client, dup, keeper)
    assert "share a home" in " ".join(_messages(response))
    assert _count(PersonMergeProposal, duplicate=dup) == 0
    assert _person(dup.pk).merged_into_id is None
    refused = [
        e
        for e in effects.audit("policy.own_matter_refused")
        if e.metadata.get("area") == "person_merge"
    ]
    assert refused and refused[-1].actor_id == world.user("director").pk


@pytest.mark.scenario("person.merge", persona="director")
def test_the_director_cannot_approve_a_merge_that_moved_into_their_home(world, as_):
    keeper = world["sole_no_login"].person
    dup, _lot = _twin_with_history(614)
    _confirm(as_("president"), dup, keeper)
    proposal = _proposal_for(dup)
    response = as_("director").post(
        reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"}
    )
    assert "share a home" in " ".join(_messages(response))
    proposal.refresh_from_db()
    assert proposal.outcome == "" and _person(dup.pk).merged_into_id is None


@pytest.mark.scenario("person.merge", persona="president")
def test_two_records_with_sign_ins_are_never_merged(world, as_, effects):
    from community.models import PersonMergeProposal

    client = as_("president")
    effects.mark()
    response = _confirm(client, world["joint_b"].person, world["joint_a"].person)
    assert "Both records have a sign-in" in " ".join(_messages(response))
    assert _count(PersonMergeProposal, duplicate=world["joint_b"].person) == 0
    assert _person(world["joint_b"].person.pk).merged_into_id is None
    assert effects.audit("person.merge_refused")[-1].actor_id == world.user("president").pk


@pytest.mark.scenario("person.merge", persona="secretary")
def test_a_merge_on_a_stale_session_asks_for_a_fresh_check_first(world, as_):
    from community.models import PersonMerge

    client = as_("secretary")
    _stale(client)
    dup = _twin()
    _asks_for_the_check(_confirm(client, dup, world["sole_owner"].person))
    assert _person(dup.pk).merged_into_id is None
    assert _count(PersonMerge, duplicate=dup) == 0


@pytest.mark.scenario("person.merge", persona="president")
def test_an_undo_approved_by_another_board_member_moves_back_exactly_what_moved(
    world, as_, effects
):
    from community.models import Ownership, PersonMerge
    from core.scoping import system_access

    dup, lot = _twin_with_history(613)
    keeper = world["mixed_sole"].person
    _confirm(as_("president"), dup, keeper)
    as_("director").post(
        reverse("person_merge_decide", args=[_proposal_for(dup).pk]), {"decision": "approve"}
    )
    merge = _get(PersonMerge, duplicate=dup, action="merge")
    director = as_("director")
    response = director.post(reverse("person_unmerge", args=[merge.pk]))
    undo = _proposal_for(dup)
    assert response["Location"] == reverse("person_merge_proposal", args=[undo.pk])
    effects.mark()
    as_("president").post(reverse("person_merge_decide", args=[undo.pk]), {"decision": "approve"})
    assert _person(dup.pk).merged_into_id is None
    with system_access("persona"):
        assert Ownership.objects.active().filter(person=dup, lot=lot).count() == 1
        assert not Ownership.objects.active().filter(person=keeper, lot=lot).exists()
    back = effects.audit("person.unmerged")[-1]
    assert back.metadata["undoes_id"] == merge.pk and back.actor_id == world.user("president").pk


@pytest.mark.scenario("person.merge")
@pytest.mark.parametrize("who", refused_personas("person.merge"))
def test_nobody_off_the_board_opens_or_sends_a_merge(world, as_, effects, who):
    from community import merges
    from community.models import PersonMerge

    dup = _twin()
    # Setup: an open proposal between two records without logins (the board's own pages
    # are walked above).
    proposal = merges.propose(
        "merge",
        _twin(name="Third Twin (persona)"),
        _twin(name="Keeper Twin (persona)"),
        actor=world.user("president"),
    )
    client = as_(who)
    effects.mark()
    keeper = world["sole_owner"].person
    for url in (
        reverse("person_merge", args=[dup.pk]),
        reverse("person_merge_confirm", args=[dup.pk]) + f"?into={keeper.pk}",
        reverse("person_merge_proposal", args=[proposal.pk]),
    ):
        _assert_refused(client.get(url), who)
    _assert_refused(_confirm(client, dup, keeper), who)
    _assert_refused(
        client.post(reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"}),
        who,
    )
    proposal.refresh_from_db()
    assert proposal.outcome == "" and _person(dup.pk).merged_into_id is None
    assert _count(PersonMerge, duplicate=dup) == 0
    assert effects.emails == [] and not effects.audit("person.merged")


# =============================================================================================
# 5. Shortening an account recovery's wait (recovery_shorten_048, D104)
# =============================================================================================

NOTE = "Met at the clubhouse; photo matched (persona)"
REASON = "Locked out before the annual meeting vote (persona)"
OTHERS_THAN_PRESIDENT = ("treasurer", "secretary", "director")


def _recovery(user, hours_left=47):
    """Setup: an owner's own recovery, waiting (started from the sign-in help
    pages by the person, which are not this area's)."""
    from accounts import recovery
    from accounts.models import AccountRecovery
    from core.scoping import system_access

    now = timezone.now()
    with system_access("persona recovery"):
        return AccountRecovery.objects.create(
            subject=user,
            started_at=now - datetime.timedelta(hours=48 - hours_left),
            wait_hours=48,
            lock_hours=48,
            ready_at=now + datetime.timedelta(hours=hours_left),
            expires_at=now + datetime.timedelta(hours=hours_left) + recovery.FINISH_WITHIN,
        )


def _shorten_form():
    from accounts.models import IdentityCheck

    return {"identity_check": IdentityCheck.IN_PERSON, "identity_note": NOTE, "reason": REASON}


def _propose_shorter(client, row):
    return client.post(reverse("recovery_shorten", args=[row.pk]), _shorten_form())


def _shortening(row):
    from accounts.models import RecoveryShortening

    return _get(RecoveryShortening, recovery=row)


@pytest.mark.scenario("recovery.shorten", persona="president")
def test_the_president_proposes_a_shorter_wait_and_the_owner_and_board_are_told(
    world, as_, effects
):
    from accounts.models import IdentityCheck
    from core.my_items import items_for

    owner = world["sole_owner"]
    row = _recovery(owner.user)
    client = as_("president")
    effects.mark()
    response = _propose_shorter(client, row)
    assert response["Location"] == reverse("recovery_board", args=[row.pk])
    proposal = _shortening(row)
    assert proposal.proposed_by == world.user("president")
    assert proposal.identity_check == IdentityCheck.IN_PERSON
    row.refresh_from_db()
    assert not row.shortened, "nothing changes on one board member's word"
    recipients = sorted(a for m in effects.emails for a in m.to)
    assert recipients == sorted([owner.email, *(world[k].email for k in OTHERS_THAN_PRESIDENT)])
    to_owner = effects.emailed("sole_owner")[-1]
    assert reverse("account_recovery_status") in to_owner.body  # where to cancel
    assert all(NOTE not in m.body and REASON not in m.body for m in effects.emails)
    for key in OTHERS_THAN_PRESIDENT:
        assert effects.emailed(key)[-1].subject.startswith("[Board]"), key
    event = effects.audit("account_recovery.shorten_proposed")[-1]
    assert event.actor_id == world.user("president").pk
    assert event.metadata["identity_check"] == IdentityCheck.IN_PERSON
    assert "@" not in str(event.metadata) and "clubhouse" not in str(event.metadata)
    title = "Approve or decline a shorter recovery wait"
    assert any(i.title.startswith(title) for i in items_for(world.user("treasurer")))
    # The proposer has it too only when its approval rule (D181) lets them
    # finish it (the owner's starting value: one board member).
    from core import approval_rules

    own = any(i.title.startswith(title) for i in items_for(world.user("president")))
    assert own is approval_rules.starter_may_approve("accounts.recovery_shorten")


@pytest.mark.scenario("recovery.shorten", persona="treasurer")
def test_the_treasurer_approves_and_the_wait_becomes_the_shortened_hours(world, as_, effects):
    from accounts import recovery_shorten as shorten

    owner = world["sole_owner"]
    row = _recovery(owner.user)
    _propose_shorter(as_("president"), row)
    proposal = _shortening(row)
    decide = reverse("recovery_shorten_decide", args=[row.pk, proposal.pk])
    effects.mark()
    before = timezone.now()
    response = as_("treasurer").post(decide, {"decision": "approve"})
    assert response["Location"] == reverse("recovery_board", args=[row.pk])
    row.refresh_from_db()
    assert row.shortened and row.status == "waiting"
    wait = row.effective_ready_at - before
    hours = shorten.shortened_wait_hours()
    assert datetime.timedelta(hours=hours) <= wait < datetime.timedelta(hours=hours, minutes=1)
    assert row.ready_at > row.effective_ready_at, "the original wait stays on the record"
    recipients = sorted(a for m in effects.emails for a in m.to)
    assert recipients == sorted(
        [owner.email, *(world[k].email for k in ("president", "secretary", "director"))]
    )
    assert "shortened" in effects.emailed("sole_owner")[-1].subject.lower()
    event = effects.audit("account_recovery.shortened")[-1]
    assert event.actor_id == world.user("treasurer").pk and "@" not in str(event.metadata)


@pytest.mark.scenario("recovery.shorten", persona="secretary")
def test_proposing_a_shorter_wait_on_a_stale_session_asks_for_a_fresh_check(world, as_, effects):
    from accounts.models import RecoveryShortening

    row = _recovery(world.user("joint_a"))
    client = as_("secretary")
    _stale(client)
    effects.mark()
    _asks_for_the_check(_propose_shorter(client, row))
    assert _count(RecoveryShortening, recovery=row) == 0
    assert effects.emails == []


@pytest.mark.scenario("recovery.shorten", persona="secretary")
def test_a_board_member_in_the_owners_household_cannot_propose_a_shorter_wait(world, as_, effects):
    """D65: the secretary made a household member on the sole owner's account
    is refused on the page, and the refusal is audited as an own matter."""
    from accounts.models import RecoveryShortening
    from community import services
    from community.models import ContactKind
    from core.policy import SYSTEM

    owner = world["sole_owner"]
    # Setup: the secretary joins the owner's household (the board's own page for
    # this is walked in the household scenarios).
    services.add_account_contact(
        _account(owner.lot),
        person=world["secretary"].person,
        kind=ContactKind.AUTHORIZED,
        actor=SYSTEM,
    )
    row = _recovery(owner.user)
    client = as_("secretary")
    effects.mark()
    response = _propose_shorter(client, row)
    assert response.status_code == 200
    assert _count(RecoveryShortening, recovery=row) == 0
    refused = effects.audit("policy.own_matter_refused")
    assert refused and refused[-1].actor_id == world.user("secretary").pk
    assert effects.emails == []


@pytest.mark.scenario("recovery.shorten", persona="director")
def test_a_board_member_cannot_shorten_their_own_recovery(world, as_, effects):
    from accounts.models import RecoveryShortening

    row = _recovery(world.user("director"))
    effects.mark()
    response = _propose_shorter(as_("director"), row)
    assert response.status_code == 200
    assert _count(RecoveryShortening, recovery=row) == 0
    assert effects.audit("policy.own_matter_refused")


@covers("recovery.shorten", "setup_mode", "on", "off")
@covers("recovery.shorten", "security_level", "high", "medium", "low")
@covers("recovery.shorten", "approval:accounts.recovery_shorten.approvers", "other")
@pytest.mark.scenario("recovery.shorten", persona="treasurer")
@pytest.mark.parametrize("mode", ["on", "off"])
@pytest.mark.parametrize("level", ["high", "medium", "low"])
def test_the_proposer_can_never_approve_their_own_shorter_wait(world, as_, mode, level):
    """With its approval rule (D181) at "one who did not start it" (the rule
    before the owner's starting value), no security level and not initial
    setup mode (D112; the row's setup fallback is off) lets one board member
    finish it."""
    from core import approval_rules as ar

    _set_level(level)
    _setup_mode(mode)
    ar._record("accounts.recovery_shorten", ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    row = _recovery(world.user("paper_owner"))
    client = as_("treasurer")
    _propose_shorter(client, row)
    proposal = _shortening(row)
    response = client.post(
        reverse("recovery_shorten_decide", args=[row.pk, proposal.pk]), {"decision": "approve"}
    )
    assert response.status_code == 200
    assert "different board member" in response.content.decode()
    row.refresh_from_db()
    assert not row.shortened


@covers("recovery.shorten", "approval:accounts.recovery_shorten.approvers", "one")
@pytest.mark.scenario("recovery.shorten", persona="treasurer")
def test_with_its_starting_value_the_proposer_finishes_a_shorter_wait(world, as_, effects):
    """The owner's starting value (2026-12-08): one board member. The
    proposer finishes it with a fresh check (the persona's sign-in is one),
    recorded by name and emailed to the board."""
    from core import approval_rules as ar

    assert ar.value("accounts.recovery_shorten", ar.APPROVERS) == ar.ONE
    row = _recovery(world.user("paper_owner"))
    client = as_("treasurer")
    _propose_shorter(client, row)
    proposal = _shortening(row)
    effects.mark()
    response = client.post(
        reverse("recovery_shorten_decide", args=[row.pk, proposal.pk]), {"decision": "approve"}
    )
    assert response.status_code == 302, response
    row.refresh_from_db()
    assert row.shortened
    [alone] = effects.audit("approval_rules.completed_alone")
    assert alone.actor_id == world.user("treasurer").pk
    assert alone.metadata["key"] == "accounts.recovery_shorten"
    assert any(m.subject.endswith("Shorten an account recovery's wait") for m in effects.emails)


@pytest.mark.scenario("recovery.shorten")
@pytest.mark.parametrize("who", refused_personas("recovery.shorten"))
def test_nobody_off_the_board_proposes_or_approves_a_shorter_wait(world, as_, effects, who):
    row = _recovery(world.user("two_lots"))
    _propose_shorter(as_("president"), row)
    proposal = _shortening(row)
    client = as_(who)
    effects.mark()
    for url in (
        reverse("recovery_shorten", args=[row.pk]),
        reverse("recovery_shorten_decide", args=[row.pk, proposal.pk]),
    ):
        _assert_refused(client.get(url), who)
        _assert_refused(client.post(url, {"decision": "approve", **_shorten_form()}), who)
    row.refresh_from_db()
    assert not row.shortened
    assert effects.emails == [] and not effects.audit("account_recovery.shortened")


# =============================================================================================
# 6. The register import: conflicts, the importer's own home, refusals, proration
#    (register_import, D54, D175; b083's test_register_homes_083.py walks the rest)
# =============================================================================================

HEADER = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"


def _register(client, *rows):
    from community.models import RegisterImport
    from core.scoping import system_access

    data = (HEADER + "\n" + "\n".join(rows) + "\n").encode()
    response = client.post(
        reverse("register_import"),
        {"file": SimpleUploadedFile("register.csv", data, content_type="text/csv")},
    )
    assert response.status_code == 302, response.status_code
    with system_access("persona register"):
        return RegisterImport.objects.latest("id")


def _check_and_import(client, record):
    page = client.get(reverse("register_import_detail", args=[record.pk]))
    done = client.post(
        reverse("register_import_run", args=[record.pk]),
        {"expect": page.context["fingerprint"]},
        follow=True,
    )
    return page, done


def _active_owners(lot_number):
    from community.models import Ownership
    from core.scoping import system_access

    with system_access("persona register"):
        return sorted(
            Ownership.objects.active()
            .filter(lot__number=lot_number)
            .values_list("person_id", "ownership_type")
        )


@pytest.mark.scenario("register.conflicts", persona="treasurer")
def test_the_treasurers_import_leaves_owned_homes_alone_and_matches_people_by_email(
    world, as_, effects, clean_scan
):
    """Conflicts with the portal: a home with owners is left alone (owners
    never change from a file), a person already in the portal is matched by
    email in any case, joint owners are recorded joint, an address-only row
    loads a home without owners (D175)."""
    sole = world["sole_owner"]
    client = as_("treasurer")
    record = _register(
        client,
        f"{sole.lot.number},{sole.lot.street_address},Someone Else,"
        "else@persona.example.com,2020-01-01,",
        f"621,621 Import Persona Way,{sole.person.display_name},{sole.email.upper()},"
        "2019-06-14,joint",
        "621,621 Import Persona Way,Jo Import (persona),,2019-06-14,joint",
        "625,625 Import Persona Way,,,,",
    )
    effects.mark()
    page, done = _check_and_import(client, record)
    assert sole.lot.number in page.context["result"].skip
    assert "already have owners" in page.content.decode()
    assert page.context["counts"]["people_matched"] == 1
    assert "Register imported" in done.content.decode()
    assert _active_owners(sole.lot.number) == [(sole.person.pk, "sole")]
    owners = _active_owners(621)
    assert len(owners) == 2 and {t for _, t in owners} == {"joint"}
    assert sole.person.pk in {p for p, _ in owners}, "matched by email, not a second record"
    assert _active_owners(625) == []
    imported = effects.audit("register.imported")[-1]
    assert imported.actor_id == world.user("treasurer").pk
    assert all(isinstance(v, int) for v in imported.metadata.values())
    assert imported.metadata["lots_left_alone"] >= 1
    assert "Import Persona" not in str(imported.metadata) and "@" not in str(imported.metadata)


@pytest.mark.scenario("register.conflicts", persona="president")
def test_the_presidents_own_home_is_left_for_another_board_member_to_import(world, as_, clean_scan):
    """D65: a row naming the importer's own email is left; the secretary's
    import of the same row records it."""
    me = world["president"]
    row = f"622,622 Import Persona Way,{me.person.display_name},{me.email},2018-01-05,"
    president = as_("president")
    page, _ = _check_and_import(president, _register(president, row))
    assert page.context["result"].own_lots == [622]
    assert _active_owners(622) == []
    secretary = as_("secretary")
    _check_and_import(secretary, _register(secretary, row))
    assert _active_owners(622) == [(me.person.pk, "sole")]


@pytest.mark.scenario("register.conflicts", persona="director")
def test_an_infected_register_is_refused_stored_nowhere_and_audited(
    world, as_, effects, monkeypatch
):
    from community import register_import as ri
    from community.models import RegisterImport
    from documents.models import ScanResult

    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.INFECTED, "Eicar-Test-Signature"))
    before = _count(RegisterImport)
    client = as_("director")
    effects.mark()
    response = client.post(
        reverse("register_import"),
        {
            "file": SimpleUploadedFile(
                "register.csv",
                (HEADER + "\n623,623 Import Persona Way,X,,2019-01-01,\n").encode(),
                content_type="text/csv",
            )
        },
    )
    assert response.status_code == 400
    assert "malware scanner" in response.content.decode()
    assert _count(RegisterImport) == before
    event = effects.audit("register.upload_blocked")[-1]
    assert event.metadata == {"reason": "malware"}
    assert event.actor_id == world.user("director").pk
    assert _active_owners(623) == []


@pytest.mark.scenario("register.conflicts")
@pytest.mark.parametrize("who", refused_personas("register.conflicts"))
def test_nobody_off_the_board_uploads_reads_or_runs_a_register(
    world, as_, effects, who, clean_scan
):
    from community import register_import as ri
    from community.models import RegisterImport

    # Setup: a register a board member stored (their upload is walked above).
    record = ri.upload(
        SimpleUploadedFile(
            "register.csv",
            (HEADER + "\n624,624 Import Persona Way,Pat Import (persona),,2019-01-01,\n").encode(),
            content_type="text/csv",
        ),
        actor=world.user("president"),
    )
    before = _count(RegisterImport)
    client = as_(who)
    effects.mark()
    _assert_refused(client.get(reverse("register_import")), who)
    _assert_refused(
        client.post(
            reverse("register_import"),
            {"file": SimpleUploadedFile("r.csv", HEADER.encode(), content_type="text/csv")},
        ),
        who,
    )
    for name, method in (
        ("register_import_detail", "get"),
        ("register_import_file", "get"),
        ("register_import_run", "post"),
        ("register_import_remove", "post"),
    ):
        _assert_refused(getattr(client, method)(reverse(name, args=[record.pk])), who)
    record.refresh_from_db()
    assert record.imported_at is None and record.has_file
    assert _count(RegisterImport) == before and _active_owners(624) == []
    assert not effects.audit("register.imported") and effects.emails == []


@covers("register.conflicts", "prorate_first_month", "on", "off")
@pytest.mark.scenario("register.conflicts", persona="treasurer")
@pytest.mark.parametrize("prorate", ["on", "off"])
def test_an_imported_homes_first_owner_pays_the_first_month_by_the_day_only_when_on(
    world, as_, clean_scan, prorate
):
    """D175 addendum: a home loaded address-only gets its first owner from the
    10th of next month; with "Prorate a new home's first month" on that
    month's charge is by the day; off, charges start the month after."""
    from community import services
    from core.policy import SYSTEM
    from core.scoping import system_access
    from ledger import services as ledger
    from ledger.models import LedgerEntry

    # Setup: the board's setting (its own page is walked in settings.page).
    services.set_rule(
        key="dues.prorate_first_month",
        value="true" if prorate == "on" else "false",
        citation="Board (persona)",
        actor=SYSTEM,
    )
    client = as_("treasurer")
    _check_and_import(client, _register(client, "626,626 New Build Persona Way,,,,"))
    from community.models import Lot

    lot = _get(Lot, number=626)
    year, month = _next_month()
    start = datetime.date(year, month, 10)
    buyer = _new_person("First Owner Fictional (persona)")
    response = as_("president").post(
        reverse("person_add_ownership", args=[buyer.pk]),
        {"lot": lot.label, "ownership_type": "sole", "start_date": start.isoformat()},
    )
    assert response.status_code == 302
    from community.models import Ownership

    deed = _get(Ownership, person=buyer, lot=lot)
    assert (deed.start_date, deed.ownership_type) == (start, "sole")
    client.post(reverse("ledger_home"), {"period": f"{year}-{month:02d}"})
    with system_access("persona"):
        charges = list(LedgerEntry.objects.filter(lot=lot, kind="assessment"))
    days = calendar.monthrange(year, month)[1]
    if prorate == "on":
        assert len(charges) == 1
        want = ledger.prorated_cents(P.MONTHLY_CENTS, start)[0]
        assert charges[0].amount_cents == want < P.MONTHLY_CENTS
        assert f"(Prorated: {days - 9} of {days} days)" in charges[0].description
    else:
        # Off, charges begin with the first month that starts on or after the deed
        # date (D175): nothing for this month, then the whole charge.
        assert charges == []
        after = (start.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
        client.post(reverse("ledger_home"), {"period": f"{after.year}-{after.month:02d}"})
        with system_access("persona"):
            (charge,) = LedgerEntry.objects.filter(lot=lot, kind="assessment")
        assert charge.amount_cents == P.MONTHLY_CENTS and "Prorated" not in charge.description


# =============================================================================================
# 7. Roll-out: inviting the owners (rollout_055, welcome_offices_preview_056)
# =============================================================================================


def _status(person_pk):
    from accounts import rollout

    return next(e["status"] for e in rollout.overview().owners if e["person"].pk == person_pk)


@pytest.mark.scenario("rollout.invite")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_sees_every_owners_sign_up_status(world, as_, who):
    from accounts import rollout

    page = as_(who).get(reverse("rollout"))
    assert page.status_code == 200
    ov = rollout.overview()
    headline = re.search(r'data-testid="rollout-headline">([^<]*)<', page.content.decode())
    assert headline and headline.group(1).startswith(f"{ov.signed} of {ov.total} owners")
    assert _status(world["sole_owner"].person.pk) == "signed_up"
    assert _status(world["paper_no_login"].person.pk) == "not_invited"
    assert _status(world["sole_no_login"].person.pk) == "not_invited"
    home = next(h for h in ov.homes if h["lot"].pk == world["joint_a"].lot.pk)
    assert {e["person"].pk for e in home["owners"]} == {
        world["joint_a"].person.pk,
        world["joint_b"].person.pk,
    }
    assert world["former_owner"].person.pk not in {e["person"].pk for e in ov.owners}


@pytest.mark.scenario("rollout.invite")
@pytest.mark.parametrize("who", refused_personas("rollout.invite"))
def test_nobody_off_the_board_opens_or_works_the_rollout(world, as_, effects, who):
    from accounts.models import Invitation

    target = world["paper_no_login"].person
    client = as_(who)
    effects.mark()
    for name in ("rollout", "rollout_send"):
        response = client.get(reverse(name))
        _assert_refused(response, who)
        assert target.display_name.encode() not in response.content
    for name, data in (
        ("rollout_send", {"person": [target.pk], "confirm": "yes"}),
        ("rollout_remind", {}),
        ("rollout_letters", {"person": [target.pk]}),
    ):
        _assert_refused(client.post(reverse(name), data), who)
    assert _count(Invitation, person=target) == 0
    assert effects.emails == [] and not effects.audit("invite.batch_sent")


@pytest.mark.scenario("rollout.invite", persona="secretary")
def test_a_batch_invites_owners_without_a_login_and_stops_at_the_daily_cap(world, as_, effects):
    from unittest import mock

    from accounts import rollout
    from accounts import services as accounts
    from accounts.models import Invitation
    from community import services
    from core.policy import SYSTEM

    # Setup: a cap of one a day (the rule's own page is walked in settings.page).
    services.set_rule(
        key="invitations.daily_cap", value="1", citation="Board (persona)", actor=SYSTEM
    )
    targets = [world["paper_no_login"].person.pk, world["sole_no_login"].person.pk]
    effects.mark()
    with mock.patch("accounts.tasks.send_invitation.defer") as defer:
        response = as_("secretary").post(
            reverse("rollout_send"), {"person": targets, "confirm": "yes"}
        )
        effects.flush()
    assert response["Location"] == reverse("rollout")
    assert _count(Invitation, person_id__in=targets) == 1, "the daily cap holds"
    (invitation,) = [
        _get(Invitation, person_id=p) for p in targets if _count(Invitation, person_id=p)
    ]
    assert defer.call_count == 1 and defer.call_args.kwargs["invitation_id"] == invitation.pk
    batch = effects.audit("invite.batch_sent")[-1]
    assert (batch.metadata["count"], batch.metadata["capped"]) == (1, 1)
    assert batch.actor_id == world.user("secretary").pk
    assert rollout.remaining_today() == 0
    # The worker's step (no page): the invitation email to the person's own address.
    # D157 amended (0.84.0): an owner of record's invitation is the board's welcome
    # letter, filled for them, with the sign-up link where {signup} stands.
    from community import welcome_letter

    assert accounts.send_invitation_email(invitation.pk)
    message = effects.emails[-1]
    person = _person(invitation.person_id)
    assert message.to == [person.email]
    # The wording for this owner: welcoming a new one, or the first letter for one already
    # here (D-LAUNCH-LETTER).
    from core.scoping import system_access

    with system_access("persona people and setup"):
        lot = person.ownerships.select_related("lot").first().lot
    kind = welcome_letter.invitation_kind(person, lot)
    assert message.subject == welcome_letter.rendered(person, lot, kind=kind)[0]
    assert welcome_letter.SIGNUP_LEAD in message.body
    assert "{signup}" not in message.body
    assert "/invite/" in message.body
    assert _status(person.pk) == "invited"


@pytest.mark.scenario("rollout.invite", persona="secretary")
def test_a_batch_never_invites_someone_already_signed_up(world, as_, effects):
    from unittest import mock

    from accounts.models import Invitation

    with mock.patch("accounts.tasks.send_invitation.defer") as defer:
        as_("secretary").post(
            reverse("rollout_send"),
            {"person": [world["sole_owner"].person.pk], "confirm": "yes"},
        )
        effects.flush()
    assert defer.call_count == 0
    assert _count(Invitation, person=world["sole_owner"].person) == 0


@pytest.mark.scenario("rollout.invite")
@pytest.mark.parametrize("who", BOARD)
def test_an_owner_is_never_shown_as_invited_while_sign_ups_are_closed(
    world, as_, effects, settings, who
):
    """D-GOLIVE-FIXES: on the live portal, before the board opens sign-ups, the
    message hold would stop an owner's invitation, so none is made or called sent."""
    from accounts.models import Invitation

    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    owner = world["sole_no_login"].person
    client = as_(who)
    effects.mark()
    page = client.get(reverse("rollout")).content.decode()
    assert 'data-testid="signups-closed"' in page
    said = client.post(
        reverse("rollout_send"), {"person": [owner.pk], "confirm": "yes"}, follow=True
    ).content.decode()
    effects.flush()
    assert "1 not sent." in said and "Open sign-ups first" in said and "on the way" not in said
    assert _count(Invitation, person=owner) == 0 and _status(owner.pk) == "not_invited"
    assert not effects.emailed("sole_no_login")


@pytest.mark.scenario("rollout.invite")
@pytest.mark.parametrize("who", ["president", "treasurer"])
def test_the_board_hears_that_nobody_was_charged(world, as_, who):
    """D-GOLIVE-FIXES: automatic posting off and the first charge month on no home
    is in My items, and the button there offers that month."""
    import time_machine

    from community import services as community
    from core import my_items
    from core.policy import SYSTEM

    for key, value in (("dues.auto_post", "false"), ("golive.first_charge_on", "2028-04-01")):
        community.set_rule(key=key, value=value, citation="Board resolution (demo)", actor=SYSTEM)
    noon = timezone.make_aware(datetime.datetime(2028, 4, 3, 12))
    with time_machine.travel(noon, tick=True):
        titles = [i.title for i in my_items.items_for(world.user(who))]
        assert any("isn't posted yet" in t for t in titles), titles
        for lot_owner in ("sole_owner", "tenant"):
            assert not any(
                "isn't posted yet" in i.title for i in my_items.items_for(world.user(lot_owner))
            )


@pytest.mark.scenario("rollout.invite", persona="president")
def test_a_printed_letter_carries_the_welcome_letter_and_a_single_use_code(world, as_, effects):
    """Feature paper_invitations (on in the persona community): an owner with
    no email and no login gets a letterhead PDF, the welcome letter first and
    the activation code below; recorded as mailed; the code opens the sign-up."""
    from accounts.models import Invitation, InvitationChannel

    client = as_("president")
    client.post(
        reverse("letters_settings"),
        {
            "section": "welcome",
            "subject": "Welcome home (persona)",
            "body": "A printed welcome for {home}.",
        },
    )
    lot = _new_lot(631, "631 Letter Persona Way (fictional)")
    owner = _new_owner("Lee Letter (persona)", "", lot)
    effects.mark()
    response = client.post(reverse("rollout_letters"), {"person": [owner.pk]})
    assert response["Content-Type"] == "application/pdf"
    text = _pdf_text(response.content)
    assert "Welcome home (persona)" in text
    assert f"A printed welcome for {lot.street_address}" in text
    assert text.index("A printed welcome") < text.index("activation code")
    code = re.search(r"([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})", text).group(1)
    invitation = _get(Invitation, person=owner)
    assert invitation.channel == InvitationChannel.PAPER and invitation.mailed_at is None
    printed = effects.audit("invite.letters_printed")[-1]
    assert printed.actor_id == world.user("president").pk
    assert code.replace("-", "") not in str(printed.metadata)
    client.post(reverse("rollout_letters_mailed"), {"invitation": [invitation.pk]})
    invitation.refresh_from_db()
    assert invitation.mailed_at is not None
    response = as_("anonymous").post(
        reverse("invite_code"), {"code": code.lower().replace("-", " ")}
    )
    assert response["Location"] == reverse("invite_accept")
    invitation.refresh_from_db()
    assert invitation.opened_at is not None


@pytest.mark.scenario("rollout.invite", persona="president")
def test_a_printed_letter_is_refused_for_an_owner_who_has_an_email_or_a_login(world, as_):
    from accounts.models import Invitation

    client = as_("president")
    for key in ("sole_owner", "paper_no_login"):
        response = client.post(reverse("rollout_letters"), {"person": [world[key].person.pk]})
        assert response["Location"] == reverse("rollout"), key
        assert _messages(response), key
        assert _count(Invitation, person=world[key].person) == 0, key


@pytest.mark.scenario("rollout.invite", persona="secretary")
def test_a_letter_for_a_rented_home_waits_until_a_person_confirms_it(world, as_, effects):
    """#676: the letter's code activates the owner's account, and the tenant opens the mail."""
    from accounts.models import Invitation
    from community import services as community
    from community.models import Account
    from core.policy import SYSTEM

    lot = _new_lot(632, "632 Rented Persona Way (fictional)")
    owner = _new_owner("Rowan Rented (persona)", "", lot)
    tenant = community.record_person(display_name="Toby Tenant (persona)", email="", actor=SYSTEM)
    community.add_account_contact(
        account=_get(Account, lot=lot), person=tenant, kind="tenant", actor=SYSTEM
    )
    client = as_("secretary")
    effects.mark()
    response = client.post(reverse("rollout_letters"), {"person": [owner.pk]})
    assert "Add the owner's mailing address first" in response.content.decode()
    assert _count(Invitation, person=owner) == 0
    assert effects.audit("invite.letters_printed") == []
    response = client.post(
        reverse("rollout_letters"),
        {"person": [owner.pk], "seen": [owner.pk], "to_home": [owner.pk]},
    )
    assert response["Content-Type"] == "application/pdf"
    (printed,) = effects.audit("invite.letters_printed")
    assert printed.metadata["to_tenant_home"] == str(owner.pk)
    assert _count(Invitation, person=owner) == 1


def _invited_fifteen_days_ago(world, keys, actor):
    """Setup: invitations sent 15 days ago (the batch itself is walked above)."""
    from unittest import mock

    from accounts import services as accounts
    from accounts.models import Invitation
    from core.scoping import system_access

    with mock.patch("accounts.tasks.send_invitation.defer"):
        for key in keys:
            accounts.create_invitation(person=world[key].person, actor=world.user(actor))
    old = timezone.now() - datetime.timedelta(days=15)
    with system_access("persona"):
        Invitation.objects.filter(person__in=[world[k].person for k in keys]).update(
            created_at=old, sent_at=old
        )


@pytest.mark.scenario("rollout.invite", persona="treasurer")
def test_the_treasurer_sends_gentle_reminders_only_to_those_not_signed_up(world, as_, effects):
    from unittest import mock

    _invited_fifteen_days_ago(world, ("paper_no_login", "sole_no_login"), "treasurer")
    effects.mark()
    with mock.patch("accounts.tasks.send_invitation.defer") as defer:
        response = as_("treasurer").post(reverse("rollout_remind"))
        effects.flush()
    assert response["Location"] == reverse("rollout")
    assert defer.call_count == 2
    assert all(c.kwargs.get("reminder") is True for c in defer.call_args_list)
    batch = effects.audit("invite.batch_sent")[-1]
    assert batch.metadata["reminder"] is True and batch.metadata["count"] == 2


@pytest.mark.scenario("rollout.invite", persona="director")
def test_the_board_is_told_how_many_owners_have_not_signed_up_after_fourteen_days(world, effects):
    from accounts import rollout
    from core.my_items import items_for

    _invited_fifteen_days_ago(world, ("paper_no_login", "sole_no_login"), "director")
    for key in BOARD:
        titles = [i.title for i in items_for(world.user(key))]
        assert "Invitations: 2 owners haven't signed up after 14 days" in titles, key
    for key in ("manager", "sole_owner", "auditor"):
        assert not [i for i in items_for(world.user(key)) if "Invitations" in i.title], key
    effects.mark()
    # The weekly job (no page): counts only, to the board.
    assert rollout.weekly_board_nudge() == 2
    nudges = [m for m in effects.emails if "2 owners" in m.subject]
    assert sorted(a for m in nudges for a in m.to) == sorted(world[k].email for k in BOARD)
    body = " ".join(m.body for m in nudges)
    for key in ("paper_no_login", "sole_no_login"):
        assert world[key].person.display_name not in body and world[key].email not in body
    assert effects.audit("invite.rollout_nudge")[-1].metadata == {"count": 2, "days": 14}


# =============================================================================================
# 8. Time zone, logo and keeping every record (settings_048, D125-D127)
# =============================================================================================


@pytest.mark.scenario("settings.zone_logo_records")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_changes_the_community_time_zone(world, as_, effects, who):
    from community import site_time

    response = as_(who).post(
        reverse("community_profile_save"),
        _profile_data(time_zone="America/Los_Angeles"),
        follow=True,
    )
    text = response.content.decode()
    assert "America/New_York" in text and "America/Los_Angeles" in text  # the change, named
    site_time.reset()
    assert site_time.name() == "America/Los_Angeles"
    event = effects.audit("community.time_zone_changed")[-1]
    assert event.metadata == {"from": "America/New_York", "to": "America/Los_Angeles"}
    assert event.actor_id == world.user(who).pk
    site_time.reset()


def _png():
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGBA", (300, 150), (20, 90, 60, 255)).save(out, "PNG")
    return SimpleUploadedFile("logo.png", out.getvalue(), content_type="image/png")


@pytest.mark.scenario("settings.zone_logo_records")
@pytest.mark.parametrize("who", ["president", "treasurer", "sysadmin"])
def test_a_board_member_or_the_sysadmin_uploads_a_logo(world, as_, effects, memory_files, who):
    from community import branding
    from community.models import BrandLogo

    client = as_(who)
    effects.mark()
    response = client.post(reverse("branding_settings"), {"action": "logo_upload", "logo": _png()})
    assert response["Location"] == reverse("branding_settings")
    branding._forget_logo()
    logo = BrandLogo.objects.get()
    assert logo.uploaded_by == world.user(who) and (logo.width, logo.height) == (300, 150)
    event = effects.audit("branding.logo_set")[-1]
    assert event.actor_id == world.user(who).pk
    assert event.metadata["kind"] == "png" and "logo.png" not in str(event.metadata)
    branding._forget_logo()


@pytest.mark.scenario("settings.zone_logo_records", persona="sysadmin")
def test_the_sysadmin_cannot_change_the_time_zone(world, as_, effects):
    from community import site_time

    client = as_("sysadmin")
    effects.mark()
    response = client.post(reverse("community_profile_save"), _profile_data(time_zone="Asia/Tokyo"))
    assert response.status_code == 403
    site_time.reset()
    assert site_time.name() == "America/New_York"
    assert not effects.audit("community.time_zone_changed")


@pytest.mark.scenario("settings.zone_logo_records")
@pytest.mark.parametrize("who", refused_personas("settings.zone_logo_records"))
def test_nobody_else_changes_the_time_zone_or_the_logo(world, as_, effects, memory_files, who):
    from community import site_time
    from community.models import BrandLogo

    client = as_(who)
    effects.mark()
    _assert_refused(
        client.post(reverse("community_profile_save"), _profile_data(time_zone="Asia/Tokyo")), who
    )
    _assert_refused(
        client.post(reverse("branding_settings"), {"action": "logo_upload", "logo": _png()}), who
    )
    site_time.reset()
    assert site_time.name() == "America/New_York"
    assert not BrandLogo.objects.exists()
    assert not effects.audit("community.time_zone_changed") and not effects.audit(
        "branding.logo_set"
    )


@pytest.mark.scenario("settings.zone_logo_records", persona="secretary")
def test_the_secretary_keeps_every_record_forever_and_disposals_stop(world, as_, effects):
    from community.rules import rule
    from documents import retention

    client = as_("secretary")
    assert rule("records.keep_forever") is False
    page = client.get(reverse("setup_step", args=["records"])).content.decode()
    assert "Keep everything forever (no disposal)" in page
    response = client.post(
        reverse("community_rule_save"),
        {"key": "records.keep_forever", "value": "true", "citation": "Board (persona)"},
    )
    assert response.status_code == 302
    assert rule("records.keep_forever") is True and retention.keep_forever()
    assert retention.due() == []
    assert retention.my_items(world.user("president")) == []
    event = effects.audit("community.rule_changed")[-1]
    assert event.metadata["key"] == "records.keep_forever"
    assert event.actor_id == world.user("secretary").pk
    settings_page = as_("president").get(reverse("community_settings")).content.decode()
    assert "Keep every record forever" in settings_page


# =============================================================================================
# 9. The community settings page (settings_060)
# =============================================================================================

LIMIT = "invoice.dual_approval_cents"


def _row(html: str, key: str) -> str:
    return html.split(f'id="rule-{key}"', 1)[1].split('<li class="rule', 1)[0]


@pytest.mark.scenario("settings.page")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_reads_every_rule_with_its_filters_and_edit_panels(world, as_, who):
    from community.rules import REGISTRY

    html = as_(who).get(reverse("community_settings")).content.decode()
    bar = html.split('data-testid="attention-summary"', 1)[1].split("</nav>", 1)[0]
    assert f"All {len(REGISTRY)}" in bar and 'href="?show=attention"' in bar
    for key in ("dues.monthly_cents", "dues.auto_post", LIMIT):
        assert f'id="rule-{key}"' in html, key
    row = _row(html, "dues.monthly_cents")
    assert "250.00" in row and "Decl. 8.1" in row  # the persona community's charge, cited
    assert "rule-form" in html


@pytest.mark.scenario("settings.page")
@pytest.mark.parametrize("who", ["manager", "auditor"])
def test_the_manager_and_auditor_read_the_rules_without_forms(world, as_, who):
    html = as_(who).get(reverse("community_settings")).content.decode()
    row = _row(html, "dues.monthly_cents")
    assert "250.00" in row
    assert "rule-form" not in html


@pytest.mark.scenario("settings.page")
@pytest.mark.parametrize("who", refused_personas("settings.page"))
def test_nobody_else_opens_community_settings(world, as_, effects, who):
    from community.rules import rule

    client = as_(who)
    effects.mark()
    _assert_refused(client.get(reverse("community_settings")), who)
    before = rule(LIMIT)
    _assert_refused(
        client.post(reverse("community_rule_save"), {"key": LIMIT, "value": "1", "citation": "x"}),
        who,
    )
    assert rule(LIMIT) == before and not effects.audit("community.rule_changed")


@covers("settings.page", "security_level", "high", "medium", "low")
@pytest.mark.scenario("settings.page", persona="treasurer")
@pytest.mark.parametrize("level", ["high", "medium", "low"])
def test_a_loosening_waits_on_its_row_and_only_at_high_another_member_may_agree(world, as_, level):
    """(Name kept for its stable ID.) An approval amount raised on Community
    settings is a loosening of its approval rule (D181): it waits on the row
    "Loosen an approval rule"
    (starting value, owner 2026-12-25: one board member and a 24-hour notice, 7 days
    at High, any board member may cancel), shown on the setting's row."""
    from community.rules import rule
    from core import approval_rules, delayed

    _set_level(level)
    before = rule(LIMIT)
    higher = (before + 150_000) // 100  # a higher limit is a loosening at every level
    response = as_("treasurer").post(
        reverse("community_rule_save"),
        {"key": LIMIT, "value": str(higher), "citation": "R1 (persona)"},
    )
    assert response.status_code == 302 and response["Location"].endswith(f"#rule-{LIMIT}")
    assert rule(LIMIT) == before, "a loosening waits"
    (action,) = delayed.open_actions(approval_rules.LOOSEN_KIND)
    assert action.delay_hours == (168 if level == "high" else 24) and action.approvals_needed == 0
    agree = reverse("delayed_action", args=[action.pk, "agree"])
    assert agree not in _row(
        as_("treasurer").get(reverse("community_settings")).content.decode(), LIMIT
    )
    other = _row(as_("president").get(reverse("community_settings")).content.decode(), LIMIT)
    assert 'data-testid="rule-waiting"' in other
    assert agree not in other  # nothing to agree: a notice any board member may cancel


# =============================================================================================
# 10. The Setup guide: who may use it, step states, phone codes (setup_wizard)
# =============================================================================================


def _step(key):
    return reverse("setup_step", args=[key])


@pytest.mark.scenario("setup.wizard")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_saves_community_details_through_the_setup_guide(world, as_, effects, who):
    from community import setup
    from community.models import CommunityProfile

    client = as_(who)
    effects.mark()
    response = client.post(
        _step("community"),
        {
            "action": "save",
            "legal_name": "Oak Creek Farms Homeowners Association (persona)",
            "fiscal_year_start_month": "1",
            "letterhead": "Oak Creek Farms HOA\nPO Box 1 (fictional)",
            "remit_to": "PO Box 1, Nowhere PA (fictional)",
            "letter_contact": "board@persona.example.com",
            "letter_signature": "",
            "home_town_line": TOWN,
        },
    )
    assert response["Location"] == _step(setup.neighbours("community")[1])
    profile = CommunityProfile.get()
    assert profile.legal_name == "Oak Creek Farms Homeowners Association (persona)"
    assert (profile.home_town_line, profile.remit_to) == (TOWN, "PO Box 1, Nowhere PA (fictional)")
    assert effects.audit("community.profile_changed")[-1].actor_id == world.user(who).pk
    assert effects.audit("community.letters_changed")
    done = effects.audit("setup.step_completed")[-1]
    assert done.metadata == {"step": "community", "run": setup.current_run()}
    assert setup.step_states(setup.current_run())["community"] == "completed"


@pytest.mark.scenario("setup.wizard")
@pytest.mark.parametrize("who", refused_personas("setup.wizard"))
def test_nobody_off_the_board_opens_or_saves_the_setup_guide(world, as_, effects, who):
    from community.models import SetupStepRecord
    from community.rules import rule

    client = as_(who)
    effects.mark()
    for url in (_step("community"), _step("charge"), _step("review")):
        _assert_refused(client.get(url), who)
    _assert_refused(client.post(reverse("setup_start")), who)
    _assert_refused(
        client.post(_step("charge"), {"action": "save", "dues-monthly_cents__value": "99.00"}), who
    )
    assert rule("dues.monthly_cents") == P.MONTHLY_CENTS
    assert not SetupStepRecord.objects.exists()
    assert not effects.audit("setup.step_completed") and effects.emails == []


@covers("setup.wizard", "step_state", "to_do", "completed", "skipped", "switched_off")
@pytest.mark.scenario("setup.wizard", persona="director")
@pytest.mark.parametrize("state", ["to_do", "completed", "skipped", "switched_off"])
def test_a_steps_page_and_the_progress_follow_its_state(world, as_, effects, state):
    """A step is to do, done (saved), skipped (recorded, nothing saved) or left
    out while its feature is switched off (not shown, counted or flagged)."""
    from community import setup
    from community.rules import rule
    from core import features

    client = as_("director")
    key = "violations" if state == "switched_off" else "collections"
    total = setup.progress(setup.current_run())["all"]["total"]
    if state == "completed":
        client.post(_step(key), {"action": "save"})
    elif state == "skipped":
        client.post(_step(key), {"action": "skip", "collections-notice_days__value": "9"})
    elif state == "switched_off":
        on = [f.key for f in features.FEATURES if features.enabled(f.key) and f.key != key]
        response = client.post(
            _step("features"),
            {"action": "save", "confirm": "yes", **{f"feature__{k}": "on" for k in on}},
        )
        assert response.status_code == 302
        assert not features.enabled(key)
    page = client.get(_step(key)).content.decode()
    label = page.split('id="setup-progress-label"', 1)[1].split("</p>", 1)[0]
    run = setup.current_run()
    states = setup.step_states(run) if run else {}
    if state == "to_do":
        assert key not in states and "Done" not in label and "Skipped" not in label
    elif state == "completed":
        assert states[key] == "completed" and "Done" in label
        assert effects.audit("setup.step_completed")[-1].metadata["step"] == key
    elif state == "skipped":
        assert states[key] == "skipped" and "Skipped" in label
        assert rule("collections.notice_days") != 9, "a skip saves nothing"
        assert effects.audit("setup.step_skipped")[-1].metadata["step"] == key
    else:
        assert 'data-testid="setup-step-off"' in page and key not in setup.active_keys()
        assert setup.progress(setup.current_run())["all"]["total"] == total - 1
        assert _step(key) not in client.get(_step("review")).content.decode()


def _people_step_features(phone: bool) -> dict:
    from core import features

    keys = [k for k in setup_people_features() if features.enabled(k) and k != "phone_signin"]
    data = {f"feature__{k}": "on" for k in keys}
    if phone:
        data["feature__phone_signin"] = "on"
    return {"action": "save", "confirm": "yes", **data}


def setup_people_features():
    from community import setup

    return setup.BY_KEY["people"].features


@pytest.mark.scenario("setup.wizard", persona="secretary")
def test_switching_phone_codes_off_on_a_stale_session_is_refused(world, as_, effects):
    from core import features

    client = as_("secretary")
    _stale(client)
    effects.mark()
    _asks_for_the_check(client.post(_step("people"), _people_step_features(phone=False)))
    assert features.enabled("phone_signin")
    assert not effects.audit("feature.switched") and effects.emails == []


@covers("setup.wizard", "phone_signin", "off")
@pytest.mark.scenario("setup.wizard", persona="president")
def test_with_phone_codes_switched_off_the_phone_only_owner_cannot_sign_in_by_text(
    world, as_, effects
):
    """D164: the board switches phone codes off on People and access with a
    fresh check; the board is told how many people use them (counts only),
    and the owner who signs in by text is no longer offered a code."""
    from core import features

    effects.mark()
    response = as_("president").post(_step("people"), _people_step_features(phone=False))
    assert response.status_code == 302
    assert not features.enabled("phone_signin")
    switched = effects.audit("feature.switched")[-1]
    assert switched.metadata == {"feature": "phone_signin", "enabled": False, "people": 1}
    assert switched.actor_id == world.user("president").pk
    told = [m for m in effects.emails if "switched off" in m.subject]
    assert sorted(a for m in told for a in m.to) == sorted(world[k].email for k in BOARD)
    assert "1 person" in told[0].body
    assert P.PHONE_NUMBER not in told[0].body and world["phone_only"].email not in told[0].body
    owner = as_("anonymous")
    response = owner.post(
        reverse("account_login"), {"login": world["phone_only"].email, "password": P.PASSWORD}
    )
    assert response.get("Location") != reverse("mfa_phone_authenticate")
    assert owner.session.get("_auth_user_id") is None


@covers("setup.wizard", "phone_signin", "on")
@pytest.mark.scenario("setup.wizard", persona="phone_only")
def test_with_phone_codes_on_the_phone_only_owner_signs_in_by_text(world, as_):
    from core import features

    assert features.enabled("phone_signin")
    client = as_("phone_only")  # password, then the texted code (personas.sign_in)
    assert client.session["_auth_user_id"] == str(world.user("phone_only").pk)
    assert client.get(reverse("home")).status_code == 200


@pytest.mark.scenario("setup.wizard", persona="president")
def test_my_items_ask_the_board_to_finish_the_setup_guide_until_it_is_finished(world, as_):
    from core.my_items import items_for

    def setup_items(key):
        return [
            i for i in items_for(world.user(key)) if i.title.startswith("Finish the Setup guide")
        ]

    for key in BOARD:
        assert len(setup_items(key)) == 1, key
    for key in ("manager", "sole_owner", "auditor"):
        assert setup_items(key) == [], key
    response = as_("president").post(_step("review"), {"defer_kit": "on"})
    assert response["Location"] == reverse("settings_hub") + "#setup"
    for key in BOARD:
        assert setup_items(key) == [], key


@pytest.mark.scenario("setup.wizard", persona="treasurer")
def test_no_setup_step_has_a_field_for_a_key_or_secret(world, as_):
    from community import setup

    secretish = re.compile(r"(^|[-_])(secret|api_key|password|token)($|[-_])")
    client = as_("treasurer")
    for key in setup.KEYS:
        html = client.get(_step(key)).content.decode().lower()
        names = re.findall(r'name="([^"]+)"', html)
        assert not [n for n in names if n != "csrfmiddlewaretoken" and secretish.search(n)], key


# =============================================================================================
# 11. The Setup guide's progress (setup_parts_069)
# =============================================================================================


@pytest.mark.scenario("setup.progress")
@pytest.mark.parametrize("who", ["president", "secretary"])
def test_the_progress_line_is_the_same_on_settings_my_items_and_every_step(world, as_, who):
    from community import setup
    from core.my_items import items_for

    client = as_(who)
    client.post(_step("server"), {"action": "skip"})
    prog = setup.progress(setup.current_run())
    sentence = prog["text"]
    assert sentence.startswith("Needed before opening:")
    assert sentence in client.get(reverse("settings_hub")).content.decode()
    assert sentence in client.get(_step("charge")).content.decode()
    assert sentence in client.get(_step("review")).content.decode()
    item = next(
        i for i in items_for(world.user(who)) if i.title.startswith("Finish the Setup guide")
    )
    assert item.detail.startswith(sentence.split(" · ")[0])
    assert setup.homes_check()["ok"], "the persona community's homes have owners"


@pytest.mark.scenario("setup.progress", persona="director")
def test_each_step_says_its_section_its_place_and_what_skipping_means(world, as_):
    from community import setup

    client = as_("director")
    page = client.get(_step("server")).content.decode()
    place, total, _ = setup.position("server")
    assert "Email and notices" in page and f"Step {place} of {total}" in page
    assert 'data-testid="setup-needed-tag"' in page and 'data-testid="setup-skip-note"' in page
    assert "Save and next" in client.get(_step("charge")).content.decode()
    assert 'data-testid="setup-needed-tag"' not in client.get(_step("branding")).content.decode()


@covers("setup.progress", "setup_mode", "on", "off")
@pytest.mark.scenario("setup.progress", persona="treasurer")
@pytest.mark.parametrize("mode", ["on", "off"])
def test_finishing_the_last_work_step_ends_initial_setup_mode(world, as_, effects, mode):
    """D112: initial setup mode switches itself off when every work step is
    done, and the board is told; with it off nothing happens."""
    from community import setup
    from core import setup_mode
    from core.models import SetupModeEvent

    _setup_mode(mode)
    client = as_("treasurer")
    client.post(reverse("setup_start"))
    # Setup: every other work step recorded as done (each is a page walked on its own).
    # Every step counts for setup mode, not only the required path (B5, 0.104.0).
    for key in setup.step_keys():
        if key not in ("collections", "homes") and not setup.BY_KEY[key].optional:
            setup.record_step(key, actor=world.user("treasurer"))
    assert setup.every_step_left(setup.current_run()) == 1
    events = _count(SetupModeEvent)
    effects.mark()
    client.post(_step("collections"), {"action": "save"})
    assert setup.every_step_left(setup.current_run()) == 0
    if mode == "on":
        assert not setup_mode.on()
        assert _count(SetupModeEvent, kind=SetupModeEvent.Kind.COMPLETED) == 1
        told = [m for m in effects.emails if "setup mode" in m.subject.lower()]
        assert sorted(a for m in told for a in m.to) == sorted(world[k].email for k in BOARD)
        assert effects.audit("setup_mode.ended")[-1].metadata.get("how") == "complete"
    else:
        assert _count(SetupModeEvent) == events
        assert not effects.audit("setup_mode.ended")


# =============================================================================================
# 12. The Setup guide's order and review (wizard_order_064)
# =============================================================================================


@pytest.mark.scenario("setup.order", persona="treasurer")
def test_back_and_next_follow_the_order(world, as_):
    from community import setup

    client = as_("treasurer")
    prev, nxt = setup.neighbours("late_fees")
    assert f'href="{_step(prev)}">Back' in client.get(_step("late_fees")).content.decode()
    assert client.post(_step("late_fees"), {"action": "skip"})["Location"] == _step(nxt)
    keys = setup.active_keys()
    assert keys.index(prev) + 1 == keys.index("late_fees") == keys.index(nxt) - 1


@pytest.mark.scenario("setup.order", persona="secretary")
def test_saving_a_step_without_typing_records_nothing(world, as_, effects):
    from community.models import GoverningRule

    client = as_("secretary")
    before = GoverningRule.objects.count()
    effects.mark()
    assert client.post(_step("collections"), {"action": "save"}).status_code == 302
    assert GoverningRule.objects.count() == before
    assert not effects.audit("community.rule_changed")


@pytest.mark.scenario("setup.order", persona="secretary")
def test_use_the_default_records_the_default_on_purpose(world, as_, effects):
    from community.models import GoverningRule
    from community.rules import REGISTRY

    response = as_("secretary").post(
        _step("late_fees"), {"action": "save", "ledger-assessments_before_fees__use_default": "on"}
    )
    assert response.status_code == 302
    row = GoverningRule.objects.get(key="ledger.assessments_before_fees")
    assert row.value == REGISTRY["ledger.assessments_before_fees"].default
    event = effects.audit("community.rule_changed")[-1]
    assert event.metadata["key"] == "ledger.assessments_before_fees"
    assert event.actor_id == world.user("secretary").pk


@pytest.mark.scenario("setup.order")
@pytest.mark.parametrize("who", ["president", "director"])
def test_the_review_is_a_printable_summary_with_needs_attention_first(world, as_, who):
    from community import setup

    page = as_(who).get(_step("review")).content.decode()
    assert 'data-testid="review-print">Print or save as PDF' in page
    attention = page.index('data-testid="review-attention"')
    places = [page.index(f'id="review-{k}"') for k in setup.active_keys() if k != "review"]
    assert attention < places[0] and places == sorted(places)
    charge = page.split('id="review-charge"', 1)[1].split("</section>", 1)[0]
    assert "Decl. 8.1" in charge  # a governing setting shows its citation


# =============================================================================================
# 13. View as a person (view_as_person_055, welcome_offices_preview_056)
# =============================================================================================


def _view_as(client, person):
    return client.post(reverse("person_preview_start", args=[person.pk]))


@covers("preview.view_as_person", "test_system", "on")
@pytest.mark.scenario("preview.view_as_person")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_views_an_owner_of_two_homes_read_only(
    world, as_, effects, test_system, who
):
    client = as_(who)
    target = world["two_lots"]
    effects.mark()
    assert _view_as(client, target.person)["Location"] == reverse("home")
    assert (
        f"Viewing as {target.person.display_name}" in client.get(reverse("home")).content.decode()
    )
    for lot in target.lots:
        assert client.get(reverse("lot_detail", args=[lot.pk])).status_code == 200
    assert client.get(reverse("lot_detail", args=[world["sole_owner"].lot.pk])).status_code == 404
    assert client.post(reverse("my_profile"), {"phone": "x"}).status_code == 403
    started = effects.audit("preview.person_started")[-1]
    assert started.actor_id == world.user(who).pk
    assert started.metadata == {"person_id": target.person.pk}
    response = client.post(reverse("owner_preview_stop"))
    assert response["Location"] == reverse("person_detail", args=[target.person.pk])
    assert effects.audit("preview.person_stopped")[-1].metadata == {"person_id": target.person.pk}


@pytest.mark.scenario("preview.view_as_person", persona="manager")
def test_the_manager_views_a_homes_first_owner_from_the_home(world, as_, effects, test_system):
    """The manager starts it from a home's Preview as owner (the person pages
    are the board's: person.manage): the home's first owner, every home of
    theirs, read-only; Exit returns to the home."""
    client = as_("manager")
    target = world["two_lots"]
    lot = target.lots[0]
    effects.mark()
    assert client.post(reverse("owner_preview_start"), {"lot": lot.pk}).status_code == 302
    assert (
        f"Viewing as {target.person.display_name}" in client.get(reverse("home")).content.decode()
    )
    for home in target.lots:
        assert client.get(reverse("lot_detail", args=[home.pk])).status_code == 200
    assert client.post(reverse("my_profile"), {"phone": "x"}).status_code == 403
    assert effects.audit("preview.owner_started")[-1].actor_id == world.user("manager").pk
    response = client.post(reverse("owner_preview_stop"))
    assert response["Location"] == reverse("lot_detail", args=[lot.pk])
    assert _view_as(client, target.person).status_code == 403, (
        "the person page's start is the board's"
    )


@pytest.mark.scenario("preview.view_as_person", persona="secretary")
def test_a_board_member_viewed_is_shown_without_board_powers(world, as_, effects, test_system):
    client = as_("secretary")
    _view_as(client, world["treasurer"].person)
    effects.mark()
    assert (
        "Their board or staff powers are not shown." in client.get(reverse("home")).content.decode()
    )
    assert client.get(reverse("people")).status_code == 403
    assert client.get(reverse("lot_detail", args=[world["treasurer"].lot.pk])).status_code == 200
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("preview.view_as_person", persona="president")
def test_a_former_owner_is_seen_with_history_only(world, as_, effects, test_system):
    client = as_("president")
    _view_as(client, world["former_owner"].person)
    effects.mark()
    history = client.get(reverse("my_history"))
    assert history.status_code == 200
    assert world["former_owner"].lot.label in history.content.decode()
    assert client.get(reverse("lot_detail", args=[world["former_owner"].lot.pk])).status_code == 404
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("preview.view_as_person", persona="director")
def test_nobody_views_themselves_or_someone_with_no_homeowner_side(
    world, as_, effects, test_system
):
    client = as_("director")
    effects.mark()
    _view_as(client, world["director"].person)
    _view_as(client, world["manager"].person)
    assert not effects.audit("preview.person_started")
    assert client.get(reverse("people")).status_code == 200  # still the board's own view


@pytest.mark.scenario("preview.view_as_person", persona="treasurer")
def test_view_as_a_tenant_shows_the_tenants_own_requests_never_the_viewers(world, as_, test_system):
    from core.scoping import system_access
    from operations.models import OwnerRequest

    # Setup: the requests each filed (filing is walked in the requests scenarios).
    with system_access("persona"):
        theirs = OwnerRequest.objects.create(
            lot=world["tenant"].lot,
            requested_by=world.user("tenant"),
            request_type="question",
            subject="Tenant asks about the pool (persona)",
            description="x",
        )
        OwnerRequest.objects.create(
            lot=world["treasurer"].lot,
            requested_by=world.user("treasurer"),
            request_type="question",
            subject="Treasurer's own ask (persona)",
            description="x",
        )
    client = as_("treasurer")
    _view_as(client, world["tenant"].person)
    page = client.get(reverse("requests")).content.decode()
    assert "Tenant asks about the pool" in page and "Treasurer&#x27;s own ask" not in page
    assert "Treasurer's own ask" not in page
    client.post(reverse("request_action", args=[theirs.pk, "withdraw"]))
    theirs.refresh_from_db()
    assert theirs.state == "submitted", "the preview is read-only"


@pytest.mark.scenario("preview.view_as_person", persona="president")
def test_preview_as_owner_of_an_ownerless_home_keeps_the_one_home_view(world, as_, test_system):
    lot = _new_lot(641, "641 Empty Persona Way (fictional)")
    client = as_("president")
    client.post(reverse("owner_preview_start"), {"lot": lot.pk})
    assert "Preview as owner:" in client.get(reverse("home")).content.decode()


@pytest.mark.scenario("preview.view_as_person")
@pytest.mark.parametrize("who", refused_personas("preview.view_as_person"))
def test_nobody_else_starts_view_as_a_person(world, as_, effects, test_system, who):
    from core import preview

    client = as_(who)
    effects.mark()
    _assert_refused(_view_as(client, world["joint_a"].person), who)
    # Nor from a home's Preview as owner, their own home included.
    lot = world[who].lot or world["joint_a"].lot
    _assert_refused(client.post(reverse("owner_preview_start"), {"lot": lot.pk}), who)
    assert not effects.audit("preview.person_started")
    assert not effects.audit("preview.owner_started")
    assert not client.session.get(preview.PERSON_KEY)


@covers("preview.view_as_person", "test_system", "off")
@pytest.mark.scenario("preview.view_as_person", persona="president")
def test_on_production_view_as_a_person_is_not_there(world, as_, effects, settings):
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    client = as_("president")
    effects.mark()
    assert _view_as(client, world["sole_owner"].person).status_code == 404
    page = client.get(
        reverse("person_detail", args=[world["sole_owner"].person.pk])
    ).content.decode()
    assert 'data-testid="view-as-person"' not in page
    assert not effects.audit("preview.person_started")


# =============================================================================================
# 14. The welcome letter and the board offices (welcome_offices_preview_056, D157, D158)
# =============================================================================================


def _save_letter(client, subject, body):
    return client.post(
        reverse("letters_settings"), {"section": "welcome", "subject": subject, "body": body}
    )


@pytest.mark.scenario("welcome.letter")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_saves_a_welcome_letter_version_and_previews_its_pdf(
    world, as_, effects, who
):
    from community import welcome_letter
    from community.models import WelcomeLetterVersion

    client = as_(who)
    before = _count(WelcomeLetterVersion)
    effects.mark()
    response = _save_letter(client, "Hello neighbor (persona)", "Our wording for {home}.")
    assert response.status_code == 302
    assert welcome_letter.current()[:2] == ("Hello neighbor (persona)", "Our wording for {home}.")
    assert _count(WelcomeLetterVersion) == before + 1
    saved = [e for e in effects.audit() if e.action.startswith("welcome.")][-1]
    assert saved.actor_id == world.user(who).pk and "Our wording" not in str(saved.metadata)
    preview = client.get(reverse("welcome_letter_preview"))
    assert preview.status_code == 200 and preview["Content-Type"] == "application/pdf"
    text = _pdf_text(preview.content)
    assert "Hello neighbor (persona)" in text and "Our wording for" in text
    assert "activation code" not in text


@pytest.mark.scenario("welcome.letter")
@pytest.mark.parametrize("who", refused_personas("welcome.letter"))
def test_nobody_off_the_board_saves_or_previews_the_welcome_letter(world, as_, effects, who):
    from community import welcome_letter
    from community.models import WelcomeLetterVersion

    client = as_(who)
    before = (welcome_letter.current()[:2], _count(WelcomeLetterVersion))
    effects.mark()
    _assert_refused(_save_letter(client, "X", "Y {home}."), who)
    _assert_refused(client.get(reverse("welcome_letter_preview")), who)
    assert (welcome_letter.current()[:2], _count(WelcomeLetterVersion)) == before
    assert effects.emails == []


@covers("welcome.letter", "welcome_after_sale", "on", "off")
@pytest.mark.scenario("welcome.letter", persona="president")
@pytest.mark.parametrize("after_sale", ["on", "off"])
def test_a_new_owner_with_a_login_is_emailed_the_letter_only_when_after_sale_is_on(
    world, as_, effects, after_sale
):
    """welcome.after_sale (off by default): on, a new owner with a login on a
    home that had a different earlier owner gets the letter with its PDF; off,
    nothing is sent."""
    from community import services
    from core.policy import SYSTEM

    # Setup: the board's setting (the rule's page is walked in settings.page).
    services.set_rule(
        key="welcome.after_sale",
        value="true" if after_sale == "on" else "false",
        citation="Board (persona)",
        actor=SYSTEM,
    )
    lot = world["former_owner"].lot  # sold 30 days ago: it had an earlier owner
    effects.mark()
    response = as_("president").post(
        reverse("person_add_ownership", args=[world["tenant"].person.pk]),
        {
            "lot": lot.label,
            "ownership_type": "joint",
            "start_date": _days_ago(0).isoformat(),
            "joins_household": "on",  # joins the owners there (D-OWN-ERA)
        },
    )
    assert response.status_code == 302 and "Ownership recorded." in _messages(response)
    sent = [m for m in effects.emailed("tenant") if m.attachments]
    if after_sale == "on":
        assert len(sent) == 1 and sent[0].attachments[0][0] == "welcome-letter.pdf"
        assert lot.street_address in _pdf_text(sent[0].attachments[0][1])
        assert effects.audit("welcome.letter_sent")[-1].metadata == {
            "person_id": world["tenant"].person.pk,
            "lot_id": lot.pk,
            "how": "after_sale",
        }
    else:
        assert sent == [] and not effects.audit("welcome.letter_sent")


@pytest.mark.scenario("welcome.letter", persona="secretary")
def test_a_new_owner_without_a_login_is_never_emailed_the_letter(world, as_, effects):
    from community import services
    from core.policy import SYSTEM

    services.set_rule(key="welcome.after_sale", value="true", citation="Board", actor=SYSTEM)
    nobody = _new_person("No Login Buyer (persona)")
    effects.mark()
    as_("secretary").post(
        reverse("person_add_ownership", args=[nobody.pk]),
        {
            "lot": world["former_owner"].lot.label,
            "ownership_type": "joint",
            "start_date": _days_ago(0).isoformat(),
        },
    )
    assert not effects.audit("welcome.letter_sent")
    assert not [m for m in effects.emails if m.attachments]


@pytest.mark.scenario("welcome.own_letter")
@pytest.mark.parametrize("who", allowed_personas("welcome.own_letter"))
def test_an_owner_reads_the_welcome_letter_for_their_own_home_only(world, as_, who):
    from community import welcome_letter

    welcome_letter.save(
        subject="Welcome home", body="Welcome to {home}.", actor=world.user("president")
    )
    html = as_(who).get(reverse("getting_started")).content.decode()
    letter = html.split('data-testid="welcome-letter"', 1)[1]
    assert any(f"Welcome to {lot.street_address}" in letter for lot in world[who].lots)
    others = [k for k in ("sole_owner", "paper_owner") if k != who]
    assert world[others[0]].lot.street_address not in letter


# D157 addendum (0.84.0): a household member or tenant at a home reads the
# household version, never the owners' letter; nobody else at no home reads one.
AT_A_HOME_NOT_ON_THE_DEED = ("tenant", "authorized")


@pytest.mark.scenario("welcome.own_letter")
@pytest.mark.parametrize("who", refused_personas("welcome.own_letter"))
def test_people_not_on_a_deed_never_get_the_owners_welcome_letter(world, as_, who):
    from community import welcome_letter

    president = world.user("president")
    welcome_letter.save(subject="Welcome, owners", body="Owners of {home}.", actor=president)
    welcome_letter.save(
        subject="Welcome, household",
        body="Hello at {home}.",
        actor=president,
        kind=welcome_letter.HOUSEHOLD,
    )
    response = as_(who).get(reverse("getting_started"))
    if who not in NOT_ON_A_DEED:
        _assert_refused(response, who)
        return
    assert response.status_code == 200
    html = response.content.decode()
    assert "Welcome, owners" not in html and "Owners of " not in html
    if who in AT_A_HOME_NOT_ON_THE_DEED:
        letter = html.split('data-testid="welcome-letter"', 1)[1]
        assert "Welcome, household" in letter
        assert any(f"Hello at {lot.street_address}" in letter for lot in world[who].lots)
    else:
        assert 'data-testid="welcome-letter"' not in html


DUTIES = "Keeps the minutes and signs certificates. Bylaws Art. V, Sec. 4 (persona)."


@pytest.mark.scenario("offices.duties")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_records_an_offices_duties_in_the_setup_guide(world, as_, effects, who):
    """D158: each office's duties from the Bylaws, "in a sentence or two, with
    the article", with a citation, on the Board offices
    step (B084 fix: free text was refused as "one or two plain words", and
    Who can do what linked to the wrong step)."""
    from community.rules import rule

    client = as_(who)
    assert _step("offices") in client.get(reverse("who_can_do_what")).content.decode()
    effects.mark()
    response = client.post(
        _step("offices"),
        {
            "action": "save",
            "office-secretary_duties__value": DUTIES,
            "office-secretary_duties__citation": "Bylaws Art. V, Sec. 4",
        },
    )
    assert response.status_code == 302
    assert rule("office.secretary_duties") == DUTIES
    changed = effects.audit("community.rule_changed")[-1]
    assert changed.metadata["key"] == "office.secretary_duties"
    assert changed.actor_id == world.user(who).pk
    assert "Keeps the minutes" not in str(changed.metadata)


@pytest.mark.scenario("offices.duties")
@pytest.mark.parametrize("who", refused_personas("offices.duties"))
def test_nobody_off_the_board_records_an_offices_duties(world, as_, effects, who):
    from community.rules import rule

    client = as_(who)
    effects.mark()
    _assert_refused(
        client.post(
            _step("offices"),
            {"action": "save", "office-secretary_duties__value": DUTIES},
        ),
        who,
    )
    assert rule("office.secretary_duties") in (None, "")
    assert not effects.audit("community.rule_changed")


@pytest.mark.scenario("offices.duties", persona="treasurer")
def test_holding_an_office_grants_no_extra_power(world):
    from core import policy

    differ = [
        action
        for action in policy.PERMISSIONS
        if policy.can(world.user("treasurer"), action) != policy.can(world.user("director"), action)
    ]
    # Starts with the President and the Treasurer (owner 2026-12-24); the board's to change.
    assert differ == ["automation.set_tolerances"]


@pytest.mark.scenario("offices.read")
@pytest.mark.parametrize("who", allowed_personas("offices.read"))
def test_everyone_signed_in_reads_the_board_offices_and_their_duties(world, as_, who):
    from community import services
    from core.policy import SYSTEM

    # Setup: duties recorded (the board's page for it is walked in offices.duties).
    services.set_rule(
        key="office.secretary_duties", value=DUTIES, citation="Bylaws Art. V, Sec. 4", actor=SYSTEM
    )
    page = as_(who).get(reverse("who_can_do_what"))
    assert page.status_code == 200
    text = page.content.decode()
    office = text.split('data-testid="office-secretary"', 1)[1].split("</section>", 1)[0]
    assert "Keeps the minutes and signs certificates" in office
    assert (_step("offices") in text) is (who in BOARD), "only the board edits"


@pytest.mark.scenario("offices.read")
@pytest.mark.parametrize("who", refused_personas("offices.read"))
def test_who_can_do_what_needs_sign_in(world, as_, who):
    _assert_refused(as_(who).get(reverse("who_can_do_what")), who)
