"""People and setup, walked as the personas (B084, area "people and setup"):
the home picker, fresh second-factor checks, the homes' town line, merging
duplicate people, shortening an account recovery, the register import's
conflicts and refusals, the owners' roll-out, the community settings (time
zone, logo, keep every record, the settings page), the Setup guide (progress,
order, review, who may use it), View as a person, the welcome letter and the
board offices.

Each scenario runs as the personas a feature matters to: those who may act
succeed with the records, emails, PDFs and audit rows the feature promises;
everyone else is refused (403 or 404, as the policy says). Fresh second-factor
checks come from the session the persona signed in with (password, then the
authenticator code); a stale check is made by ageing that session's entry,
never by switching the check off. The virus scan of an uploaded register is
the module's test seam (``register_import.scan``), as the unit tests use.
Fictional data only.
"""

from __future__ import annotations

import datetime
import time

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

BOARD = list(P.BOARD)
STAFF_AND_OWNERS = ["manager", "auditor", "sysadmin", "sole_owner", "tenant", "authorized"]


def _refused(response) -> bool:
    return response.status_code in (403, 404)


def _days_ago(n: int) -> datetime.date:
    return timezone.localdate() - datetime.timedelta(days=n)


def _stale(client) -> None:
    """Age the session's second-factor entries an hour: the sign-in is no
    longer a fresh check (the window is at most 30 minutes)."""
    from core import fresh_mfa

    session = client.session
    entries = session.get(fresh_mfa.SESSION_KEY) or []
    session[fresh_mfa.SESSION_KEY] = [{**e, "at": float(e.get("at", 0)) - 3600} for e in entries]
    session.save()


def _refresh(client) -> None:
    """The persona passes the re-check (as the reauthenticate page records it):
    the session's second-factor entry is dated now. Signing in again within
    the same 30 seconds would reuse the authenticator code, which allauth
    rightly refuses."""
    from core import fresh_mfa

    session = client.session
    entries = session.get(fresh_mfa.SESSION_KEY) or []
    session[fresh_mfa.SESSION_KEY] = [{**e, "at": time.time()} for e in entries]
    session.save()


def _request(world, key: str, client=None):
    """A request for a service call, carrying the persona's own signed-in
    session (fresh from the sign-in unless ``_stale`` aged it)."""
    from django.contrib.sessions.backends.db import SessionStore
    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = world.user(key)
    if client is not None:
        request.session = SessionStore(session_key=client.session.session_key)
    else:
        from core import fresh_mfa

        request.session = SessionStore()
        request.session[fresh_mfa.SESSION_KEY] = [
            {"method": "mfa", "type": "totp", "at": time.time()}
        ]
    return request


def _get(model, **kw):
    from core.scoping import system_access

    with system_access("persona people and setup"):
        return model.objects.get(**kw)


def _person(pk):
    from community.models import Person

    return _get(Person, pk=pk)


def _new_lot(number: int, street: str):
    from community.models import Lot
    from core.scoping import system_access

    with system_access("persona people and setup"):
        return Lot.objects.create(number=number, street_address=street)


def _new_owner(name: str, email: str, lot, days: int = 200):
    from community import services
    from core.policy import SYSTEM

    person = services.record_person(display_name=name, email=email, actor=SYSTEM)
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


# =============================================================================================
# 1. The home picker (address_045, D96)
# =============================================================================================


def _suggest(client, q):
    return client.get(reverse("home_suggest"), {"q": q})


MEMBERS = [
    *BOARD,
    "manager",
    "auditor",
    "arc_reviewer",
    "committee_chair",
    "sole_owner",
    "joint_a",
    "two_lots",
    "phone_only",
    "tenant",
    "authorized",
    "view_only",
    "buyer",
]


@pytest.mark.scenario("home_picker.suggest")
@pytest.mark.parametrize("who", MEMBERS)
def test_every_member_finds_every_home_by_address_with_owner_names_only(world, as_, effects, who):
    """Owner's decision (D96): homes and owners are public in the community;
    never contact details or money, and the typing is never audited."""
    client = as_(who)
    effects.mark()  # after the sign-in's own audit rows
    response = _suggest(client, "Persona Lane")
    assert response.status_code == 200
    results = response.json()["results"]
    assert len(results) == 10, "at most ten results"
    body = response.content.decode()
    assert "@" not in body and "$" not in body and "balance" not in body.lower()
    # The sole owner's home names the owner, as on the deed.
    lot = world["sole_owner"].lot
    one = _suggest(as_(who), str(lot.number)).json()["results"]
    assert one and one[0]["label"] == lot.label
    assert world["sole_owner"].person.display_name in one[0]["owners"]
    assert world["sole_owner"].email not in body
    assert not effects.audit(), "a home-picker query is never audited"


@pytest.mark.scenario("home_picker.suggest")
@pytest.mark.parametrize("who", ["former_owner", "sysadmin"])
def test_no_current_community_role_gets_no_homes(world, as_, who):
    response = _suggest(as_(who), "Persona Lane")
    assert response.status_code == 200 and response.json() == {"results": []}


@pytest.mark.scenario("home_picker.suggest", persona="anonymous")
def test_the_home_picker_needs_sign_in_and_takes_get_only(world, as_):
    response = _suggest(as_("anonymous"), "Persona")
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))
    assert as_("president").post(reverse("home_suggest"), {"q": "Persona"}).status_code == 405


@pytest.mark.scenario("home_picker.suggest", persona="unenrolled")
def test_a_login_without_a_second_factor_gets_no_homes(world, as_):
    response = _suggest(as_("unenrolled"), "Persona")
    assert response.status_code != 200 or response.json() == {"results": []}


@pytest.mark.scenario("home_picker.suggest", persona="president")
def test_an_ownerless_home_is_found_with_no_owner_names(world, as_):
    """D175: a home on the register with nobody on the deed still appears."""
    lot = _new_lot(601, "601 Unbuilt Persona Court (fictional)")
    results = _suggest(as_("president"), "Unbuilt Persona").json()["results"]
    assert [r["label"] for r in results] == [lot.label]
    assert results[0]["owners"] == ""


@pytest.mark.scenario("home_picker.suggest", persona="secretary")
def test_the_board_reports_a_violation_by_typing_the_address(world, as_, effects):
    from compliance.models import Violation
    from core.scoping import system_access

    lot = world["paper_owner"].lot
    client = as_("secretary")
    response = client.post(
        reverse("violations"),
        {
            "lot": lot.label.lower(),
            "category": "other",
            "description": "Trailer on the lawn (persona)",
            "observed_on": timezone.localdate().isoformat(),
        },
    )
    assert response.status_code == 302
    with system_access("persona"):
        assert Violation.objects.filter(lot=lot, description__contains="persona").exists()
    # Text that names no home saves nothing and offers close matches.
    response = client.post(
        reverse("violations"),
        {
            "lot": "Persona",
            "category": "other",
            "description": "x",
            "observed_on": timezone.localdate().isoformat(),
        },
    )
    assert response.status_code == 200 and "Did you mean" in response.content.decode()


@pytest.mark.scenario("home_picker.suggest", persona="director")
def test_home_neighbors_are_picked_by_address_board_only(world, as_):
    from arc import signoffs

    lot = world["sole_owner"].lot
    left, right = world["joint_a"].lot, world["paper_owner"].lot
    response = as_("director").post(
        reverse("arc_neighbors"),
        {"lot": str(lot.number), "left": left.label, "right": right.label, "others": ""},
    )
    assert response.status_code == 302
    sides = signoffs.neighbor_sides(lot)
    assert (sides["left"], sides["right"]) == (left, right)
    for who in ("sole_owner", "manager", "tenant"):
        assert _refused(as_(who).get(reverse("arc_neighbors"))), who


@pytest.mark.scenario("home_picker.suggest", persona="two_lots")
def test_an_owners_resale_form_lists_only_their_own_homes(world, as_):
    page = as_("two_lots").get(reverse("resales")).content.decode()
    for lot in world["two_lots"].lots:
        assert lot.label in page
    assert world["sole_owner"].lot.label not in page


# =============================================================================================
# 2. Fresh second-factor checks (fresh_checks_059, D168)
# =============================================================================================


@pytest.mark.scenario("fresh_check.sensitive", persona="president")
def test_granting_a_role_asks_for_a_fresh_check_on_the_person_page(world, as_, effects):
    from community.models import Person, Role, RoleAssignment
    from core.scoping import system_access

    with system_access("persona"):
        target = Person.objects.create(display_name="Pat Fictional [fresh role]")
    client = as_("president")
    _stale(client)
    url = reverse("person_add_role", args=[target.pk])
    data = {"role": Role.AUDITOR, "start_date": timezone.localdate().isoformat()}
    response = client.post(url, data)
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    with system_access("persona"):
        assert not RoleAssignment.objects.filter(person=target).exists()
    # The service asks too, whatever the route.
    from community import services

    with pytest.raises(services.CommunityError, match="passkey or authenticator"):
        services.grant_role(
            person=target,
            role=Role.AUDITOR,
            actor=world.user("president"),
            request=_request(world, "president", client),
        )
    # A fresh sign-in: granted and audited.
    _refresh(client)
    client.post(url, data)
    with system_access("persona"):
        assert RoleAssignment.objects.filter(person=target, role=Role.AUDITOR).exists()
    assert effects.audit("role.granted")


@pytest.mark.scenario("fresh_check.sensitive")
@pytest.mark.parametrize("who", ["president", "director"])
def test_a_fresh_check_never_lets_a_board_member_grant_themselves_anything(world, as_, who):
    """No self-grants: a fresh check proves who is acting, never that they may
    seat, appoint or record themselves."""
    from community import services
    from community.models import Office, Role, RoleAssignment
    from core.scoping import system_access

    me = world[who]
    request = _request(world, who, as_(who))
    for call in (
        lambda: services.grant_role(
            person=me.person, role=Role.AUDITOR, actor=me.user, request=request
        ),
        lambda: services.record_office(
            person=me.person, office=Office.TREASURER, start_date=_days_ago(0), actor=me.user
        ),
        lambda: services.record_ownership(
            person=me.person, lot=world["sole_owner"].lot, start_date=_days_ago(0), actor=me.user
        ),
    ):
        with pytest.raises(services.CommunityError, match=r"yourself|your own"):
            call()
    with system_access("persona"):
        assert not RoleAssignment.objects.filter(person=me.person, role=Role.AUDITOR).exists()


@pytest.mark.scenario("fresh_check.sensitive", persona="secretary")
def test_starting_and_approving_a_sign_in_reset_ask_for_a_fresh_check(world, as_, effects):
    from accounts import mfa_reset
    from accounts.models import MfaReset, VerificationMethod
    from core.scoping import system_access

    owner = world["sole_owner"]
    secretary = as_("secretary")
    _stale(secretary)
    url = reverse("reset_start", args=[owner.person.pk])
    response = secretary.post(url, {"verification_method": VerificationMethod.IN_PERSON})
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    with system_access("persona"):
        assert not MfaReset.objects.filter(subject=owner.user).exists()
    _refresh(secretary)
    secretary.post(url, {"verification_method": VerificationMethod.IN_PERSON})
    with system_access("persona"):
        reset = MfaReset.objects.get(subject=owner.user)
    assert effects.audit("mfa_reset.started")
    # The starter never approves; another board member does, fresh.
    with pytest.raises(mfa_reset.MfaResetError, match="different board member"):
        mfa_reset.approve_reset(
            reset, actor=world.user("secretary"), request=_request(world, "secretary", secretary)
        )
    treasurer = as_("treasurer")
    _stale(treasurer)
    response = treasurer.post(reverse("reset_decide", args=[reset.pk, "approve"]))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    _refresh(treasurer)
    assert treasurer.post(reverse("reset_decide", args=[reset.pk, "approve"])).status_code == 200
    reset.refresh_from_db()
    assert reset.approved_by == world.user("treasurer")


@pytest.mark.scenario("fresh_check.sensitive")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner"])
def test_people_off_the_board_cannot_start_a_sign_in_reset(world, as_, who):
    from accounts.models import MfaReset, VerificationMethod
    from core.scoping import system_access

    url = reverse("reset_start", args=[world["joint_a"].person.pk])
    response = as_(who).post(url, {"verification_method": VerificationMethod.IN_PERSON})
    assert _refused(response) or "reauthenticate" not in response.get("Location", "")
    with system_access("persona"):
        assert not MfaReset.objects.filter(subject=world.user("joint_a")).exists()


@pytest.mark.scenario("fresh_check.sensitive", persona="director")
def test_changing_someone_elses_contact_details_needs_a_fresh_check(world, as_, effects):
    """0.59.0: the board changing another person's email or phone needs a
    fresh check of their own; refused and audited otherwise; the person is
    told at every address on file, with no address in the notice."""
    from community import services
    from community.models import ContactMethod
    from core.scoping import system_access

    owner = world["sole_owner"]
    director = as_("director")
    _stale(director)
    with pytest.raises(services.StaffFreshCheckNeeded):
        services.add_contact_method(
            owner.person,
            kind="email",
            value="sole.owner.second@persona.example.com",
            actor=world.user("director"),
            request=_request(world, "director", director),
        )
    refused = effects.audit("contact.staff_change_refused")
    assert refused and refused[-1].metadata == {"person_id": owner.person.pk, "reason": "not_fresh"}
    with system_access("persona"):
        assert not ContactMethod.objects.filter(person=owner.person).exists()
    effects.mark()
    services.add_contact_method(
        owner.person,
        kind="email",
        value="sole.owner.second@persona.example.com",
        actor=world.user("director"),
        request=_request(world, "director"),
    )
    told = [m for m in effects.emails if "contact details were changed" in m.subject]
    to = sorted(a for m in told for a in m.to)
    assert to == sorted([owner.email, "sole.owner.second@persona.example.com"])
    body = next(m.body for m in told if owner.email in m.to)
    assert "an email address was added to your record" in body
    assert "sole.owner.second" not in body
    assert effects.audit("contact.method_added")[-1].metadata == {"kind": "email", "by_staff": True}


@pytest.mark.scenario("fresh_check.sensitive", persona="sole_owner")
def test_a_person_changes_their_own_phone_without_a_staff_check(world, as_, effects):
    from community import services

    services.add_contact_method(
        world["sole_owner"].person,
        kind="phone",
        value="215-555-0142",
        phone_type="home",
        actor=world.user("sole_owner"),
        request=_request(world, "sole_owner", as_("sole_owner")),
    )
    assert not effects.audit("contact.staff_change_refused")
    assert "by_staff" not in effects.audit("contact.method_added")[-1].metadata


@pytest.mark.scenario("fresh_check.sensitive", persona="treasurer")
def test_ordinary_steps_never_ask_for_a_fresh_check(world, as_):
    """D168: Who can do what names only the fresh-checked actions; an ordinary
    page (an announcement draft, the payments list) works on a stale session."""
    client = as_("treasurer")
    _stale(client)
    for name in ("home", "who_can_do_what", "announcements"):
        response = client.get(reverse(name))
        assert response.status_code == 200, name
    from core import fresh_mfa

    assert "minutes" in fresh_mfa.confirm_words()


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
def test_the_board_sets_the_town_line_and_letters_to_homes_carry_it(world, as_, effects, who):
    from community import services
    from community.models import CommunityProfile
    from ledger.letters import _recipients

    lot = world["paper_no_login"].lot
    assert services.home_mailing_address(lot) == lot.street_address
    response = as_(who).post(reverse("community_profile_save"), _profile_data(home_town_line=TOWN))
    assert response.status_code in (200, 302)
    assert CommunityProfile.get().home_town_line == TOWN
    event = effects.audit("community.home_town_line_changed")[-1]
    assert event.metadata == {"set": True} and "Exampletown" not in str(event.metadata)
    assert event.actor_id == world.user(who).pk
    # Letters mailed to the home: the paper owner without a login.
    assert services.postal_address(world["paper_no_login"].person, lot) == (
        f"{lot.street_address}\n{TOWN}",
        "home",
    )
    assert _recipients(lot)[2] == f"{lot.street_address}\n{TOWN}"
    # Screens keep the street alone.
    assert TOWN not in lot.label
    # The same value again records nothing new.
    as_(who).post(reverse("community_profile_save"), _profile_data(home_town_line=TOWN))
    assert len(effects.audit("community.home_town_line_changed")) == 1


@pytest.mark.scenario("community.town_line", persona="former_owner")
def test_a_former_owner_never_gets_the_home_they_left(world):
    from community import services
    from community.models import CommunityProfile

    CommunityProfile.get()
    CommunityProfile.objects.filter(pk=1).update(home_town_line=TOWN)
    lot = world["former_owner"].lot
    assert services.postal_address(world["former_owner"].person, lot) == ("", "none")
    # The buyer gets the home with the town line.
    assert services.postal_address(world["buyer"].person, lot)[0].endswith(TOWN)


@pytest.mark.scenario("community.town_line")
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner", "tenant", "arc_reviewer"])
def test_people_who_do_not_edit_community_settings_cannot_set_the_town_line(world, as_, who):
    from community.models import CommunityProfile

    before = CommunityProfile.get().home_town_line
    response = as_(who).post(reverse("community_profile_save"), _profile_data(home_town_line=TOWN))
    assert _refused(response), f"{who}: {response.status_code}"
    assert CommunityProfile.get().home_town_line == before


@pytest.mark.scenario("community.town_line", persona="secretary")
def test_a_bad_town_line_is_refused_and_the_old_one_kept(world, as_):
    from community import services
    from community.models import CommunityProfile

    with pytest.raises(services.CommunityError):
        services.update_profile(
            **_profile_data(home_town_line="Somewhere"), actor=world.user("secretary")
        )
    assert CommunityProfile.get().home_town_line == ""
    response = as_("secretary").post(
        reverse("setup_step", args=["community"]),
        {**_profile_data(home_town_line="Nope"), "action": "save"},
    )
    assert response.status_code == 200 and CommunityProfile.get().home_town_line == ""


# =============================================================================================
# 4. Merging duplicate people (person_merge_064, D-MERGE)
# =============================================================================================


def _twin(name="Robin Twin (persona)", email=""):
    from community import services
    from core.policy import SYSTEM

    return services.record_person(display_name=name, email=email, actor=SYSTEM)


def _twin_with_history(lot_number=611):
    from community import services
    from core.policy import SYSTEM

    dup = _twin()
    lot = _new_lot(lot_number, f"{lot_number} Twin Persona Way (fictional)")
    services.record_ownership(person=dup, lot=lot, start_date=_days_ago(100), actor=SYSTEM)
    return _person(dup.pk), lot


@pytest.mark.scenario("person.merge")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_merges_a_duplicate_without_history_at_once(world, as_, effects, who):
    from community.models import ContactMethod, ContactMethodKind, MergeHow
    from core.scoping import system_access

    keeper = world["sole_owner"].person
    dup = _twin(email="robin.twin@persona.example.com")
    with system_access("persona"):
        ContactMethod.objects.create(
            person=dup, kind=ContactMethodKind.PHONE, value="+12155550161", phone_type="cell"
        )
    client = as_(who)
    page = client.get(reverse("person_merge_confirm", args=[dup.pk]) + f"?into={keeper.pk}")
    assert page.status_code == 200 and b"merges at once" in page.content
    response = client.post(reverse("person_merge_confirm", args=[dup.pk]), {"into": keeper.pk})
    assert response.status_code == 302
    assert _person(dup.pk).merged_into_id == keeper.pk
    with system_access("persona"):
        moved = set(ContactMethod.objects.filter(person=keeper).values_list("kind", "value"))
    assert (ContactMethodKind.PHONE, "+12155550161") in moved
    # An email never goes onto a record with a sign-in.
    assert _person(keeper.pk).email == world["sole_owner"].email
    event = effects.audit("person.merged")[-1]
    assert event.actor_id == world.user(who).pk
    assert event.metadata["how"] == MergeHow.AT_ONCE
    assert "Robin" not in str(event.metadata) and "persona.example" not in str(event.metadata)
    # The merged record opens the keeper's page, which shows it.
    assert client.get(reverse("person_detail", args=[dup.pk])).url == reverse(
        "person_detail", args=[keeper.pk]
    )
    assert b"Also recorded as" in client.get(reverse("person_detail", args=[keeper.pk])).content


@pytest.mark.scenario("person.merge", persona="treasurer")
def test_a_duplicate_with_history_needs_a_second_board_member(world, as_, effects):
    from community.models import MergeHow, Ownership, PersonMergeProposal
    from core.my_items import items_for
    from core.scoping import system_access

    dup, lot = _twin_with_history()
    keeper = world["joint_a"].person
    treasurer = as_("treasurer")
    page = treasurer.get(reverse("person_merge_confirm", args=[dup.pk]) + f"?into={keeper.pk}")
    assert b"a second board member must approve" in page.content
    treasurer.post(reverse("person_merge_confirm", args=[dup.pk]), {"into": keeper.pk})
    with system_access("persona"):
        proposal = PersonMergeProposal.objects.get(duplicate=dup)
    assert _person(dup.pk).merged_into_id is None, "nothing moves before the approval"
    # The second board member's My items; never the proposer's.
    assert any("Merge Robin Twin" in i.title for i in items_for(world.user("secretary")))
    assert not any("Merge Robin Twin" in i.title for i in items_for(world.user("treasurer")))
    # The proposer cannot approve.
    treasurer.post(reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"})
    proposal.refresh_from_db()
    assert proposal.outcome == ""
    secretary = as_("secretary")
    assert secretary.get(reverse("person_merge_proposal", args=[proposal.pk])).status_code == 200
    secretary.post(reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"})
    proposal.refresh_from_db()
    assert proposal.outcome == "approved" and proposal.decided_by == world.user("secretary")
    assert _person(dup.pk).merged_into_id == keeper.pk
    with system_access("persona"):
        old = Ownership.objects.get(person=dup, lot=lot)
        new = Ownership.objects.active().get(person=keeper, lot=lot)
    assert old.end_date is not None and old.person_id == dup.pk  # ended, never reassigned
    assert new.start_date == old.start_date  # the deed start is kept
    assert effects.audit("person.merged")[-1].metadata["how"] == MergeHow.SECOND


@pytest.mark.scenario("person.merge", persona="director")
def test_a_board_member_never_merges_a_record_that_shares_their_home(world, as_, effects):
    """D65 / SEC-001: the director is joint owner of the home the sole owner
    without a login holds; merging a duplicate into that record is refused,
    and audited as an own matter."""
    from community import merges

    keeper = world["sole_no_login"].person
    dup = _twin(name="Sole Twin (persona)")
    with pytest.raises(merges.MergeError, match="share a home"):
        merges.propose(
            "merge",
            dup,
            keeper,
            actor=world.user("director"),
            request=_request(world, "director", as_("director")),
        )
    assert [
        e
        for e in effects.audit("policy.own_matter_refused")
        if e.metadata.get("area") == "person_merge"
    ]
    # Another board member may.
    proposal = merges.propose(
        "merge", dup, keeper, actor=world.user("president"), request=_request(world, "president")
    )
    with pytest.raises(merges.MergeError, match="share a home"):
        merges.decide(
            proposal,
            decision="approve",
            actor=world.user("director"),
            request=_request(world, "director"),
        )


@pytest.mark.scenario("person.merge", persona="president")
def test_nobody_merges_into_their_own_record_and_two_logins_are_refused(world, as_, effects):
    from community import merges

    request = _request(world, "president", as_("president"))
    with pytest.raises(merges.MergeError, match="your own record"):
        merges.merge_now(
            _twin(), world["president"].person, actor=world.user("president"), request=request
        )
    with pytest.raises(merges.MergeError, match="Both records have a sign-in"):
        merges.start(
            world["joint_b"].person,
            world["joint_a"].person,
            actor=world.user("president"),
            request=request,
        )
    assert effects.audit("person.merge_refused")


@pytest.mark.scenario("person.merge", persona="secretary")
def test_a_merge_needs_a_fresh_check(world, as_):
    from community import merges

    client = as_("secretary")
    _stale(client)
    dup = _twin()
    response = client.post(
        reverse("person_merge_confirm", args=[dup.pk]), {"into": world["sole_owner"].person.pk}
    )
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert _person(dup.pk).merged_into_id is None
    with pytest.raises(merges.MergeFreshCheckNeeded):
        merges.merge_now(
            dup,
            world["sole_owner"].person,
            actor=world.user("secretary"),
            request=_request(world, "secretary", client),
        )


@pytest.mark.scenario("person.merge", persona="treasurer")
def test_in_setup_mode_one_board_member_approves_alone_but_never_their_own(world, effects):
    from community import merges
    from community.models import MergeHow
    from core import setup_mode
    from core.models import SoloApproval

    setup_mode.start(reason="persona: fresh install")
    dup, _lot = _twin_with_history(612)
    request = _request(world, "treasurer")
    _, proposal = merges.start(
        dup, world["paper_owner"].person, actor=world.user("treasurer"), request=request
    )
    row = merges.decide(
        proposal, decision="approve", actor=world.user("treasurer"), request=request
    )
    assert row.how == MergeHow.ALONE
    assert SoloApproval.objects.filter(action="person.merge").exists()
    with pytest.raises(merges.MergeError, match="your own record"):
        merges.start(
            _twin(), world["treasurer"].person, actor=world.user("treasurer"), request=request
        )


@pytest.mark.scenario("person.merge", persona="president")
def test_an_undo_moves_back_exactly_what_moved(world, effects):
    from community import merges
    from community.models import Ownership
    from core.scoping import system_access

    dup, lot = _twin_with_history(613)
    keeper = world["mixed_sole"].person
    _, proposal = merges.start(
        dup, keeper, actor=world.user("president"), request=_request(world, "president")
    )
    merge = merges.decide(
        proposal,
        decision="approve",
        actor=world.user("director"),
        request=_request(world, "director"),
    )
    done, undo = merges.start_undo(
        merge, actor=world.user("director"), request=_request(world, "director")
    )
    assert done == "proposed"
    back = merges.decide(
        undo,
        decision="approve",
        actor=world.user("president"),
        request=_request(world, "president"),
    )
    assert back.undoes_id == merge.pk
    assert _person(dup.pk).merged_into_id is None
    with system_access("persona"):
        assert Ownership.objects.active().filter(person=dup, lot=lot).count() == 1
        assert not Ownership.objects.active().filter(person=keeper, lot=lot).exists()
    assert effects.audit("person.unmerged")[-1].metadata["undoes_id"] == merge.pk


@pytest.mark.scenario("person.merge")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "sysadmin", "sole_owner", "joint_a", "tenant", "former_owner"]
)
def test_nobody_off_the_board_reaches_a_merge(world, as_, who):
    from community import merges

    dup = _twin()
    proposal = merges.propose(
        "merge",
        _twin(name="Third Twin (persona)"),
        _twin(name="Keeper Twin (persona)"),
        actor=world.user("president"),
        request=_request(world, "president"),
    )
    client = as_(who)
    for url in (
        reverse("person_merge", args=[dup.pk]),
        reverse("person_merge_confirm", args=[dup.pk]) + f"?into={world['sole_owner'].person.pk}",
        reverse("person_merge_proposal", args=[proposal.pk]),
    ):
        assert _refused(client.get(url)), (who, url)
    assert _refused(
        client.post(reverse("person_merge_decide", args=[proposal.pk]), {"decision": "approve"})
    )
    assert _refused(
        client.post(
            reverse("person_merge_confirm", args=[dup.pk]),
            {"into": world["sole_owner"].person.pk},
        )
    )
    proposal.refresh_from_db()
    assert proposal.outcome == "" and _person(dup.pk).merged_into_id is None


# =============================================================================================
# 5. Shortening an account recovery's wait (recovery_shorten_048, D104)
# =============================================================================================

NOTE = "Met at the clubhouse; photo matched (persona)"
REASON = "Locked out before the annual meeting vote (persona)"


def _recovery(user, hours_left=47):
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


@pytest.mark.scenario("recovery.shorten", persona="president")
def test_two_board_members_shorten_an_owners_recovery_and_everyone_is_told(world, as_, effects):
    from accounts.models import RecoveryShortening
    from core.my_items import items_for
    from core.scoping import system_access

    owner = world["sole_owner"]
    row = _recovery(owner.user)
    president = as_("president")
    response = president.post(reverse("recovery_shorten", args=[row.pk]), _shorten_form())
    assert response["Location"] == reverse("recovery_board", args=[row.pk])
    with system_access("persona"):
        proposal = RecoveryShortening.objects.get(recovery=row)
    row.refresh_from_db()
    assert not row.shortened, "nothing changes on one board member's word"
    # Every step tells the person and the other board members.
    to = {a for m in effects.emails for a in m.to}
    assert owner.email in to
    others = {world[k].email for k in ("treasurer", "secretary", "director")}
    assert others <= to and world["president"].email not in to
    person_mail = effects.emailed("sole_owner")[0]
    assert "If this wasn't you, cancel" in person_mail.body
    assert NOTE not in "".join(m.body for m in effects.emails)
    assert all(m.subject.startswith("[Board]") for m in effects.emails if set(m.to) & others)
    # The other board members see it in My items; the proposer does not.
    title = "Approve or decline a shorter recovery wait"
    assert any(i.title.startswith(title) for i in items_for(world.user("treasurer")))
    assert not any(i.title.startswith(title) for i in items_for(world.user("president")))
    # The proposer cannot approve.
    decide = reverse("recovery_shorten_decide", args=[row.pk, proposal.pk])
    assert b"Approve the shorter wait" not in president.get(decide).content
    effects.mark()
    as_("treasurer").post(decide, {"decision": "approve"})
    row.refresh_from_db()
    assert row.shortened and row.effective_ready_at < row.ready_at
    assert any("shortened" in m.subject for m in effects.emailed("sole_owner"))
    actions = {e.action for e in effects.audit()}
    assert "account_recovery.shortened" in actions
    for event in effects.audit():
        assert "@" not in str(event.metadata) and "clubhouse" not in str(event.metadata)


@pytest.mark.scenario("recovery.shorten", persona="secretary")
def test_shortening_asks_each_board_member_for_a_fresh_check(world, as_):
    from accounts.models import RecoveryShortening
    from core.scoping import system_access

    row = _recovery(world.user("joint_a"))
    client = as_("secretary")
    _stale(client)
    response = client.post(reverse("recovery_shorten", args=[row.pk]), _shorten_form())
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    with system_access("persona"):
        assert not RecoveryShortening.objects.filter(recovery=row).exists()


@pytest.mark.scenario("recovery.shorten", persona="director")
def test_nobody_shortens_a_recovery_in_their_own_household(world, as_, effects):
    """D65: the director's household (joint owner with the sole owner without a
    login); a board member added as the sole owner's household member is
    refused too, and both refusals are audited as own matters."""
    from accounts import recovery_shorten as shorten
    from community import services
    from community.models import ContactKind
    from core.policy import SYSTEM

    owner = world["sole_owner"]
    services.add_account_contact(
        _account(owner.lot),
        person=world["secretary"].person,
        kind=ContactKind.AUTHORIZED,
        actor=SYSTEM,
    )
    row = _recovery(owner.user)
    with pytest.raises(shorten.ShortenError, match="own household"):
        shorten.propose(
            row,
            actor=world.user("secretary"),
            request=_request(world, "secretary"),
            **_shorten_form(),
        )
    # Never one's own recovery either.
    own = _recovery(world.user("director"))
    with pytest.raises((shorten.ShortenError, Exception)):
        shorten.propose(
            own,
            actor=world.user("director"),
            request=_request(world, "director"),
            **_shorten_form(),
        )
    assert effects.audit("policy.own_matter_refused")


@pytest.mark.scenario("recovery.shorten", persona="treasurer")
def test_setup_mode_never_lets_one_board_member_shorten_a_recovery_alone(world):
    """A board-accelerated recovery is an always-two floor (D111 ALWAYS_TWO):
    initial setup mode (D112) does not relax it."""
    from accounts import recovery_shorten as shorten
    from core import setup_mode

    setup_mode.start(reason="persona: fresh install")
    row = _recovery(world.user("paper_owner"))
    proposal = shorten.propose(
        row, actor=world.user("treasurer"), request=_request(world, "treasurer"), **_shorten_form()
    )
    with pytest.raises(shorten.ShortenError, match="different board member"):
        shorten.decide(
            proposal,
            actor=world.user("treasurer"),
            decision="approve",
            request=_request(world, "treasurer"),
        )
    row.refresh_from_db()
    assert not row.shortened


@pytest.mark.scenario("recovery.shorten")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "sysadmin", "sole_owner", "joint_b", "tenant"]
)
def test_nobody_off_the_board_proposes_or_approves_a_shorter_wait(world, as_, who):
    from accounts import recovery_shorten as shorten

    row = _recovery(world.user("two_lots"))
    proposal = shorten.propose(
        row, actor=world.user("president"), request=_request(world, "president"), **_shorten_form()
    )
    client = as_(who)
    for url in (
        reverse("recovery_shorten", args=[row.pk]),
        reverse("recovery_shorten_decide", args=[row.pk, proposal.pk]),
    ):
        assert client.get(url).status_code == 403, (who, url)
        assert client.post(url, {"decision": "approve", **_shorten_form()}).status_code == 403
    row.refresh_from_db()
    assert not row.shortened


# =============================================================================================
# 6. The register import: conflicts, the importer's own home, refusals (register_import, D54)
# =============================================================================================

HEADER = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"


@pytest.fixture
def clean_scan(monkeypatch):
    from community import register_import as ri
    from documents.models import ScanResult

    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))


def _register(client, *rows):
    from community.models import RegisterImport
    from core.scoping import system_access

    data = (HEADER + "\n" + "\n".join(rows) + "\n").encode()
    client.post(
        reverse("register_import"),
        {"file": SimpleUploadedFile("register.csv", data, content_type="text/csv")},
    )
    with system_access("persona register"):
        return RegisterImport.objects.latest("id")


def _run(client, record):
    page = client.get(reverse("register_import_detail", args=[record.pk]))
    return page, client.post(
        reverse("register_import_run", args=[record.pk]),
        {"expect": page.context["fingerprint"]},
        follow=True,
    )


def _active_owners(lot_number):
    from community.models import Ownership
    from core.scoping import system_access

    with system_access("persona register"):
        return list(
            Ownership.objects.active()
            .filter(lot__number=lot_number)
            .values_list("person_id", "ownership_type")
        )


@pytest.mark.scenario("register.conflicts", persona="treasurer")
def test_an_import_leaves_owned_homes_alone_and_matches_people_by_email(
    world, as_, effects, clean_scan
):
    """Conflicts with the portal: a home that already has owners is left alone
    (the owners never change from a file), a person already in the portal is
    matched by email (any case), and joint owners are recorded joint."""
    sole = world["sole_owner"]
    client = as_("treasurer")
    record = _register(
        client,
        f"{sole.lot.number},{sole.lot.street_address},Someone Else,else@persona.example.com,2020-01-01,",
        f"621,621 Import Persona Way,{sole.person.display_name},{sole.email.upper()},2019-06-14,joint",
        "621,621 Import Persona Way,Jo Import (persona),,2019-06-14,joint",
        "625,625 Import Persona Way,,,,",  # address only: a home with no owner yet (D175)
    )
    page, done = _run(client, record)
    result = page.context["result"]
    assert sole.lot.number in result.skip
    assert "already have owners" in page.content.decode()
    assert page.context["counts"]["people_matched"] >= 1
    assert done.status_code == 200 and "Register imported" in done.content.decode()
    # The sole owner's own home keeps its one owner.
    assert _active_owners(sole.lot.number) == [(sole.person.pk, "sole")]
    owners = _active_owners(621)
    assert len(owners) == 2 and {t for _, t in owners} == {"joint"}
    assert sole.person.pk in {p for p, _ in owners}, "matched by email, not a second record"
    assert _active_owners(625) == [], "an address-only row loads the home without owners"
    imported = effects.audit("register.imported")[-1]
    assert imported.actor_id == world.user("treasurer").pk
    assert all(isinstance(v, int) for v in imported.metadata.values())
    assert "Import Persona" not in str(imported.metadata)


@pytest.mark.scenario("register.conflicts", persona="president")
def test_the_importers_own_home_is_left_for_another_board_member(world, as_, clean_scan):
    """D65: a row naming the importer's own email is a home left for another
    board member; the next board member's import records it."""
    me = world["president"]
    row = f"622,622 Import Persona Way,{me.person.display_name},{me.email},2018-01-05,"
    president = as_("president")
    record = _register(president, row)
    page, _ = _run(president, record)
    assert page.context["result"].own_lots == [622]
    assert "left for another board member" in page.content.decode()
    assert _active_owners(622) == []
    secretary = as_("secretary")
    _run(secretary, _register(secretary, row))
    assert _active_owners(622) == [(me.person.pk, "sole")]


@pytest.mark.scenario("register.conflicts", persona="director")
def test_an_infected_register_is_refused_and_audited(world, as_, effects, monkeypatch):
    from community import register_import as ri
    from community.models import RegisterImport
    from core.scoping import system_access
    from documents.models import ScanResult

    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.INFECTED, "Eicar-Test-Signature"))
    with system_access("persona"):
        before = RegisterImport.objects.count()
    response = as_("director").post(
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
    assert "flagged by the malware scanner" in response.content.decode()
    with system_access("persona"):
        assert RegisterImport.objects.count() == before, "nothing stored"
    event = effects.audit("register.upload_blocked")[-1]
    assert event.metadata == {"reason": "malware"} and event.actor_id == world.user("director").pk
    assert _active_owners(623) == []


@pytest.mark.scenario("register.conflicts")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner", "view_only"])
def test_nobody_off_the_board_reads_or_runs_a_stored_register(world, as_, who, clean_scan):
    record = _register(
        as_("president"), "624,624 Import Persona Way,Pat Import (persona),,2019-01-01,"
    )
    client = as_(who)
    for name, method in (
        ("register_import_detail", "get"),
        ("register_import_file", "get"),
        ("register_import_run", "post"),
        ("register_import_remove", "post"),
    ):
        response = getattr(client, method)(reverse(name, args=[record.pk]))
        assert _refused(response), (who, name, response.status_code)
    record.refresh_from_db()
    assert record.imported_at is None and record.has_file
    assert _active_owners(624) == []


# =============================================================================================
# 7. Roll-out: inviting the owners (rollout_055, welcome_offices_preview_056)
# =============================================================================================


def _status(person_pk):
    from accounts import rollout

    return next(e["status"] for e in rollout.overview().owners if e["person"].pk == person_pk)


@pytest.mark.scenario("rollout.invite")
@pytest.mark.parametrize("who", BOARD)
def test_the_board_sees_every_owners_sign_up_status(world, as_, who):
    from accounts import rollout

    page = as_(who).get(reverse("rollout"))
    assert page.status_code == 200
    ov = rollout.overview()
    assert f"{ov.signed} of {ov.total} owner" in page.content.decode()
    assert _status(world["sole_owner"].person.pk) == "signed_up"
    assert _status(world["paper_no_login"].person.pk) == "not_invited"
    assert _status(world["phone_only"].person.pk) in ("signed_up", "no_authenticator", "backup_set")
    # Joint owners of one home are listed under it.
    home = next(h for h in ov.homes if h["lot"].pk == world["joint_a"].lot.pk)
    assert {e["person"].pk for e in home["owners"]} == {
        world["joint_a"].person.pk,
        world["joint_b"].person.pk,
    }


@pytest.mark.scenario("rollout.invite")
@pytest.mark.parametrize(
    "who", ["manager", "auditor", "sysadmin", "sole_owner", "joint_a", "tenant", "former_owner"]
)
def test_nobody_off_the_board_opens_or_works_the_rollout(world, as_, who):
    from accounts.models import Invitation
    from core.scoping import system_access

    client = as_(who)
    for name in ("rollout", "rollout_send"):
        response = client.get(reverse(name))
        assert _refused(response), (who, name)
        assert world["paper_no_login"].person.display_name.encode() not in response.content
    for name, data in (
        ("rollout_send", {"person": [world["paper_no_login"].person.pk], "confirm": "yes"}),
        ("rollout_remind", {}),
        ("rollout_letters", {"person": [world["paper_no_login"].person.pk]}),
    ):
        assert _refused(client.post(reverse(name), data)), (who, name)
    with system_access("persona"):
        assert not Invitation.objects.filter(person=world["paper_no_login"].person).exists()


@pytest.mark.scenario("rollout.invite", persona="secretary")
def test_a_batch_invites_owners_without_a_login_under_the_daily_cap(world, as_, effects):
    from unittest import mock

    from accounts import rollout
    from accounts import services as accounts
    from accounts.models import Invitation
    from community import services
    from core.policy import SYSTEM
    from core.scoping import system_access

    services.set_rule(
        key="invitations.daily_cap", value="1", citation="Board (persona)", actor=SYSTEM
    )
    targets = [world["paper_no_login"].person.pk, world["sole_no_login"].person.pk]
    with mock.patch("accounts.tasks.send_invitation.defer") as defer:
        response = as_("secretary").post(
            reverse("rollout_send"), {"person": targets, "confirm": "yes"}
        )
        effects.flush()
    assert response["Location"] == reverse("rollout")
    with system_access("persona"):
        invitations = list(Invitation.objects.filter(person_id__in=targets))
    assert len(invitations) == 1, "the daily cap holds"
    assert defer.call_count == 1
    batch = effects.audit("invite.batch_sent")[-1]
    assert batch.metadata["count"] == 1 and batch.metadata["capped"] == 1
    assert rollout.remaining_today() == 0
    # The email itself: to the person's own address, saying little.
    invitation = invitations[0]
    assert accounts.send_invitation_email(invitation.pk)
    message = effects.emails[-1]
    person = _person(invitation.person_id)
    assert message.to == [person.email]
    assert message.subject.startswith("Your invitation to the")
    assert _status(person.pk) == "invited"
    # Never to someone already signed up.
    result = rollout.send_batch([world["sole_owner"].person.pk], actor=world.user("secretary"))
    assert result.sent == 0


@pytest.mark.scenario("rollout.invite", persona="president")
def test_a_printed_letter_carries_the_welcome_letter_and_a_single_use_code(world, as_, effects):
    """Feature paper_invitations (on in the persona community): an owner with
    no email and no login gets a letterhead PDF with the welcome letter first
    and the sign-up code box below it; the code opens the sign-up once."""
    import re

    from accounts.models import Invitation, InvitationChannel
    from community import welcome_letter
    from core.scoping import system_access

    welcome_letter.save(
        subject="Welcome home (persona)",
        body="A printed welcome for {home}.",
        actor=world.user("president"),
    )
    lot = _new_lot(631, "631 Letter Persona Way (fictional)")
    owner = _new_owner("Lee Letter (persona)", "", lot)
    client = as_("president")
    response = client.post(reverse("rollout_letters"), {"person": [owner.pk]})
    assert response["Content-Type"] == "application/pdf"
    text = _pdf_text(response.content)
    assert (
        "Welcome home (persona)" in text and f"A printed welcome for {lot.street_address}" in text
    )
    assert text.index("A printed welcome") < text.index("Your personal sign-up code")
    code = re.search(r"([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})", text).group(1)
    with system_access("persona"):
        invitation = Invitation.objects.get(person=owner)
    assert invitation.channel == InvitationChannel.PAPER
    printed = effects.audit("invite.letters_printed")[-1]
    assert code.replace("-", "") not in str(printed.metadata)
    # Recorded as mailed.
    client.post(reverse("rollout_letters_mailed"), {"invitation": [invitation.pk]})
    invitation.refresh_from_db()
    assert invitation.mailed_at is not None
    # The owner types the code: it opens the sign-up.
    anonymous = as_("anonymous")
    response = anonymous.post(reverse("invite_code"), {"code": code.lower().replace("-", " ")})
    assert response["Location"] == reverse("invite_accept")
    # A letter is refused for someone with an email or a login.
    from accounts import rollout

    with pytest.raises(rollout.RolloutError):
        rollout.print_letters([world["sole_owner"].person.pk], actor=world.user("president"))


@pytest.mark.scenario("rollout.invite", persona="treasurer")
def test_reminders_and_the_boards_nudge_count_only_those_not_signed_up(world, as_, effects):
    from unittest import mock

    from accounts import rollout
    from accounts import services as accounts
    from accounts.models import Invitation
    from core.my_items import items_for
    from core.scoping import system_access

    with mock.patch("accounts.tasks.send_invitation.defer"):
        for key in ("paper_no_login", "sole_no_login"):
            accounts.create_invitation(person=world[key].person, actor=world.user("treasurer"))
    old = timezone.now() - datetime.timedelta(days=15)
    with system_access("persona"):
        Invitation.objects.filter(
            person__in=[world["paper_no_login"].person, world["sole_no_login"].person]
        ).update(created_at=old, sent_at=old)
    titles = [i.title for i in items_for(world.user("treasurer"))]
    assert any(t.startswith("Invitations: 2 owners haven't signed up") for t in titles), titles
    assert not [i for i in items_for(world.user("sole_owner")) if "Invitations" in i.title]
    effects.mark()
    assert rollout.weekly_board_nudge() == 2
    nudges = [m for m in effects.emails if "haven't signed up" in m.subject]
    assert nudges
    body = " ".join(m.body for m in nudges)
    assert world["paper_no_login"].person.display_name not in body
    assert world["paper_no_login"].email not in body
    # The gentle reminder goes to the owners invited ten days ago, a new link each.
    with mock.patch("accounts.tasks.send_invitation.defer") as defer:
        result = rollout.send_reminders(actor=world.user("treasurer"))
        effects.flush()
    assert result.sent == 2 and defer.call_count == 2
    assert all(c.kwargs.get("reminder") is True for c in defer.call_args_list)


# =============================================================================================
# 8. Time zone, logo and keeping every record (settings_048, D125-D127)
# =============================================================================================


@pytest.mark.scenario("settings.zone_logo_records")
@pytest.mark.parametrize("who", BOARD)
def test_the_board_changes_the_community_time_zone(world, as_, effects, who):
    from community import site_time

    response = as_(who).post(
        reverse("community_profile_save"),
        _profile_data(time_zone="America/Los_Angeles"),
        follow=True,
    )
    text = response.content.decode()
    assert "The time zone changed from America/New_York to America/Los_Angeles" in text
    assert "Scheduled jobs" in text
    site_time.reset()
    assert site_time.name() == "America/Los_Angeles"
    event = effects.audit("community.time_zone_changed")[-1]
    assert event.metadata == {"from": "America/New_York", "to": "America/Los_Angeles"}
    assert event.actor_id == world.user(who).pk
    site_time.reset()


@pytest.mark.scenario("settings.zone_logo_records")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner", "tenant"])
def test_nobody_else_changes_the_time_zone(world, as_, who):
    from community import site_time

    site_time.reset()
    response = as_(who).post(
        reverse("community_profile_save"), _profile_data(time_zone="Asia/Tokyo")
    )
    assert _refused(response), f"{who}: {response.status_code}"
    site_time.reset()
    assert site_time.name() != "Asia/Tokyo"


def _png():
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGBA", (300, 150), (20, 90, 60, 255)).save(out, "PNG")
    return SimpleUploadedFile("logo.png", out.getvalue(), content_type="image/png")


@pytest.mark.scenario("settings.zone_logo_records")
@pytest.mark.parametrize("who", ["president", "sysadmin"])
def test_the_board_or_sysadmin_uploads_a_logo_and_it_tops_the_letters(
    world, as_, effects, settings, who
):
    from community import branding
    from community.models import BrandLogo

    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    client = as_(who)
    effects.mark()
    client.post(reverse("branding_settings"), {"action": "logo_upload", "logo": _png()})
    branding._forget_logo()
    assert BrandLogo.objects.count() == 1
    events = [e for e in effects.audit() if e.action.startswith("branding.")]
    assert events and events[-1].actor_id == world.user(who).pk
    # Kind and size only: never the file's name.
    assert "logo.png" not in str(events[-1].metadata) and "kind" in events[-1].metadata
    # The menu and the sign-in page show it.
    assert client.get(reverse("home")).status_code == 200
    branding._forget_logo()


@pytest.mark.scenario("settings.zone_logo_records")
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner", "arc_reviewer"])
def test_owners_and_staff_but_the_sysadmin_cannot_change_the_logo(world, as_, settings, who):
    from community.models import BrandLogo

    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    response = as_(who).post(
        reverse("branding_settings"), {"action": "logo_upload", "logo": _png()}
    )
    assert _refused(response)
    assert not BrandLogo.objects.exists()


@pytest.mark.scenario("settings.zone_logo_records", persona="secretary")
def test_keeping_every_record_forever_stops_disposals_and_is_audited(world, as_, effects):
    from community import services
    from community.rules import rule
    from documents import retention

    assert rule("records.keep_forever") is False
    page = as_("secretary").get(reverse("setup_step", args=["records"])).content.decode()
    assert "Keep everything forever (no disposal)" in page
    services.set_rule(
        key="records.keep_forever",
        value="true",
        citation="Board (persona)",
        actor=world.user("secretary"),
    )
    assert retention.keep_forever()
    assert retention.due() == [] and retention.my_items(world.user("president")) == []
    event = effects.audit("community.rule_changed")[-1]
    assert event.metadata["key"] == "records.keep_forever"
    assert (
        "Keep every record forever"
        in as_("president").get(reverse("community_settings")).content.decode()
    )


# =============================================================================================
# 9. The community settings page (settings_060)
# =============================================================================================


@pytest.mark.scenario("settings.page")
@pytest.mark.parametrize("who", BOARD)
def test_the_board_reads_every_rule_with_filters_and_edit_panels(world, as_, who):
    from community.rules import REGISTRY

    client = as_(who)
    html = client.get(reverse("community_settings")).content.decode()
    bar = html.split('data-testid="attention-summary"', 1)[1].split("</nav>", 1)[0]
    assert f"All {len(REGISTRY)}" in bar and 'href="?show=attention"' in bar
    assert 'data-testid="security-level-note"' in html
    for key in ("dues.monthly_cents", "dues.auto_post", "invoice.dual_approval_cents"):
        assert f'id="rule-{key}"' in html, key
    assert "rule-form" in html
    # The persona community recorded the monthly charge with a citation.
    row = html.split('id="rule-dues.monthly_cents"', 1)[1].split('<li class="rule', 1)[0]
    assert "250.00" in row and "Decl. 8.1" in row


@pytest.mark.scenario("settings.page", persona="manager")
def test_the_manager_reads_the_rules_without_forms(world, as_):
    html = as_("manager").get(reverse("community_settings")).content.decode()
    assert 'id="rule-dues.monthly_cents"' in html and "rule-form" not in html


@pytest.mark.scenario("settings.page")
@pytest.mark.parametrize(
    "who", ["sole_owner", "arc_reviewer", "tenant", "former_owner", "sysadmin"]
)
def test_owners_and_the_arc_reviewer_cannot_open_community_settings(world, as_, who):
    response = as_(who).get(reverse("community_settings"))
    assert _refused(response), f"{who}: {response.status_code}"


@pytest.mark.scenario("settings.page", persona="treasurer")
def test_a_loosening_waits_on_its_row_and_another_board_member_sees_it(world, as_, effects):
    from community.rules import rule
    from core import delayed, rule_guard

    key = "invoice.dual_approval_cents"
    before = rule(key)
    client = as_("treasurer")
    response = client.post(
        reverse("community_rule_save"), {"key": key, "value": "4000", "citation": "R1 (persona)"}
    )
    assert response.status_code == 302 and response["Location"].endswith(f"#rule-{key}")
    assert rule(key) == before, "a loosening waits"
    assert delayed.open_actions(rule_guard.KIND)
    html = as_("president").get(reverse("community_settings")).content.decode()
    row = html.split(f'id="rule-{key}"', 1)[1].split('<li class="rule', 1)[0]
    assert 'data-testid="rule-waiting"' in row


# =============================================================================================
# 10-12. The Setup guide: who may use it, progress, order and review
#        (setup_wizard, setup_parts_069, wizard_order_064)
# =============================================================================================


def _step(key):
    return reverse("setup_step", args=[key])


@pytest.mark.scenario("setup.wizard")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_saves_a_step_through_its_service(world, as_, effects, who):
    """The community step saves through update_profile and the letter
    settings with their audit; the run is recorded step by step."""
    from community import setup
    from community.models import CommunityProfile

    client = as_(who)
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
    assert response.status_code == 302 and response["Location"] == _step(
        setup.neighbours("community")[1]
    )
    assert CommunityProfile.get().legal_name.endswith("(persona)")
    assert effects.audit("community.profile_changed")[-1].actor_id == world.user(who).pk
    assert effects.audit("community.home_town_line_changed")
    done = effects.audit("setup.step_completed")[-1]
    assert done.metadata["step"] == "community" and set(done.metadata) == {"step", "run"}
    assert setup.step_states(setup.current_run())["community"] == "completed"


@pytest.mark.scenario("setup.wizard")
@pytest.mark.parametrize(
    "who",
    [
        "manager",
        "auditor",
        "sysadmin",
        "sole_owner",
        "tenant",
        "authorized",
        "view_only",
        "arc_reviewer",
    ],
)
def test_nobody_off_the_board_opens_or_saves_the_setup_guide(world, as_, who):
    from community.models import GoverningRule, SetupStepRecord
    from community.rules import rule

    client = as_(who)
    for url in (reverse("setup_home"), _step("charge"), _step("review")):
        assert _refused(client.get(url)), (who, url)
    assert _refused(client.post(reverse("setup_start")))
    response = client.post(
        _step("charge"), {"action": "save", "dues-monthly_cents__value": "99.00"}
    )
    assert _refused(response)
    assert rule("dues.monthly_cents") == P.MONTHLY_CENTS
    assert not SetupStepRecord.objects.exists()
    assert GoverningRule.objects.get(key="dues.monthly_cents").value == str(P.MONTHLY_CENTS)


@pytest.mark.scenario("setup.wizard", persona="anonymous")
def test_the_setup_guide_sends_visitors_to_sign_in(world, as_):
    for url in (reverse("setup_home"), _step("community")):
        response = as_("anonymous").get(url)
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("account_login"))


@pytest.mark.scenario("setup.wizard", persona="director")
def test_skip_records_the_step_and_saves_nothing(world, as_, effects):
    from community import setup
    from community.rules import rule

    response = as_("director").post(
        _step("charge"), {"action": "skip", "dues-monthly_cents__value": "12.00"}
    )
    assert response["Location"] == _step(setup.neighbours("charge")[1])
    assert rule("dues.monthly_cents") == P.MONTHLY_CENTS
    assert setup.step_states(setup.current_run())["charge"] == "skipped"
    assert effects.audit("setup.step_skipped")[-1].metadata["step"] == "charge"


@pytest.mark.scenario("setup.wizard", persona="president")
def test_my_items_ask_the_board_to_finish_the_setup_guide_until_it_is_finished(world, as_):
    from core.my_items import items_for

    def setup_items(key):
        return [
            i for i in items_for(world.user(key)) if i.title.startswith("Finish the Setup guide")
        ]

    assert len(setup_items("president")) == 1
    assert setup_items("secretary")
    for key in ("manager", "sole_owner", "auditor"):
        assert setup_items(key) == [], key
    response = as_("president").post(_step("review"), {"defer_kit": "on"})
    assert response["Location"] == reverse("settings_hub") + "#setup"
    assert setup_items("president") == [] and setup_items("director") == []


@pytest.mark.scenario("setup.wizard", persona="treasurer")
def test_no_setup_step_takes_a_key_or_secret(world, as_):
    import re

    from community import setup

    client = as_("treasurer")
    for key in setup.KEYS:
        html = client.get(_step(key)).content.decode().lower()
        names = re.findall(r'name="([^"]+)"', html)
        secretish = re.compile(r"(^|[-_])(secret|api_key|password|token)($|[-_])")
        assert not [n for n in names if n != "csrfmiddlewaretoken" and secretish.search(n)], key


@pytest.mark.scenario("setup.progress")
@pytest.mark.parametrize("who", ["president", "secretary"])
def test_the_progress_line_is_the_same_on_settings_my_items_and_every_step(world, as_, who):
    from community import setup
    from core.my_items import items_for

    client = as_(who)
    client.post(_step("server"), {"action": "skip"})
    prog = setup.progress(setup.current_run())
    sentence = prog["text"]
    assert sentence.startswith("Needed before opening:") or sentence.startswith("Ready to open")
    assert sentence in client.get(reverse("settings_hub")).content.decode()
    assert sentence in client.get(_step("charge")).content.decode()
    assert sentence in client.get(_step("review")).content.decode()
    item = next(
        i for i in items_for(world.user(who)) if i.title.startswith("Finish the Setup guide")
    )
    assert item.detail.startswith(sentence.split(" · ")[0])
    # The persona community has homes with owners: Homes and owners is done by the data.
    assert setup.homes_check()["ok"]


@pytest.mark.scenario("setup.progress", persona="director")
def test_each_step_says_its_section_its_place_and_what_skipping_means(world, as_):
    from community import setup

    client = as_("director")
    page = client.get(_step("server")).content.decode()
    assert "Email and notices" in page
    place, total, _ = setup.position("server")
    assert f"Step {place} of {total}" in page
    assert 'data-testid="setup-needed-tag"' in page and 'data-testid="setup-skip-note"' in page
    assert "Save and next" in client.get(_step("charge")).content.decode()
    branding = client.get(_step("branding")).content.decode()
    assert 'data-testid="setup-needed-tag"' not in branding


@pytest.mark.scenario("setup.order", persona="treasurer")
def test_back_next_and_a_switched_off_feature_follow_the_order(world, as_):
    from community import setup
    from core import features
    from core.policy import SYSTEM

    client = as_("treasurer")
    prev, nxt = setup.neighbours("late_fees")
    assert f'href="{_step(prev)}">Back' in client.get(_step("late_fees")).content.decode()
    assert client.post(_step("late_fees"), {"action": "skip"})["Location"] == _step(nxt)
    features.set_feature("violations", False, actor=SYSTEM)
    assert "violations" not in setup.active_keys()
    page = client.get(_step("violations")).content.decode()
    assert 'data-testid="setup-step-off"' in page
    assert _step("violations") not in client.get(_step("review")).content.decode()


@pytest.mark.scenario("setup.order", persona="secretary")
def test_saving_a_step_without_typing_records_nothing_and_use_the_default_does(world, as_, effects):
    from community.models import GoverningRule
    from community.rules import REGISTRY

    client = as_("secretary")
    before = GoverningRule.objects.count()
    assert client.post(_step("collections"), {"action": "save"}).status_code == 302
    assert GoverningRule.objects.count() == before
    response = client.post(
        _step("late_fees"), {"action": "save", "late_fee-auto_apply__use_default": "on"}
    )
    assert response.status_code == 302
    row = GoverningRule.objects.get(key="late_fee.auto_apply")
    assert row.value == REGISTRY["late_fee.auto_apply"].default
    assert effects.audit("community.rule_changed")[-1].metadata["key"] == "late_fee.auto_apply"


@pytest.mark.scenario("setup.order")
@pytest.mark.parametrize("who", ["president", "director"])
def test_the_review_is_a_printable_summary_with_needs_attention_first(world, as_, who):
    from community import setup

    page = as_(who).get(_step("review")).content.decode()
    assert 'data-testid="review-print">Print or save as PDF' in page
    assert 'data-testid="review-attention"' in page
    places = [page.index(f'id="review-{k}"') for k in setup.active_keys() if k != "review"]
    assert places == sorted(places)
    charge = page.split('id="review-charge"', 1)[1].split("</section>", 1)[0]
    assert "Decl. 8.1" in charge  # a governing setting shows its citation


# =============================================================================================
# 13. View as a person (view_as_person_055, welcome_offices_preview_056)
# =============================================================================================


@pytest.fixture
def test_system(settings):
    """View as a person exists only on test systems (owner 2026-11-30)."""
    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    return settings


def _view_as(client, person):
    return client.post(reverse("person_preview_start", args=[person.pk]))


@pytest.mark.scenario("preview.view_as_person")
@pytest.mark.parametrize("who", ["president", "director"])
def test_the_board_views_an_owner_of_two_homes(world, as_, effects, test_system, who):
    client = as_(who)
    target = world["two_lots"]
    assert _view_as(client, target.person).status_code == 302
    page = client.get(reverse("home")).content.decode()
    assert f"Viewing as {target.person.display_name}" in page
    for lot in target.lots:
        assert client.get(reverse("lot_detail", args=[lot.pk])).status_code == 200
    assert _refused(client.get(reverse("lot_detail", args=[world["sole_owner"].lot.pk])))
    # Read-only and nothing is marked seen.
    assert client.post(reverse("my_profile"), {"phone": "x"}).status_code == 403
    started = effects.audit("preview.person_started")[-1]
    assert started.actor_id == world.user(who).pk
    assert started.metadata["person_id"] == target.person.pk
    # Exit goes back to the person's page and is audited.
    response = client.post(reverse("owner_preview_stop"))
    assert response["Location"] == reverse("person_detail", args=[target.person.pk])
    assert effects.audit("preview.person_stopped")


@pytest.mark.scenario("preview.view_as_person", persona="manager")
def test_the_manager_views_a_homes_first_owner_from_the_home(world, as_, effects, test_system):
    """The manager starts it from a home's Preview as owner (the person pages
    are the board's, person.manage): the home's first owner, every home of
    theirs, read-only; Exit returns to the home."""
    client = as_("manager")
    target = world["two_lots"]
    lot = target.lots[0]
    assert client.post(reverse("owner_preview_start"), {"lot": lot.pk}).status_code == 302
    page = client.get(reverse("home")).content.decode()
    assert f"Viewing as {target.person.display_name}" in page
    for home in target.lots:
        assert client.get(reverse("lot_detail", args=[home.pk])).status_code == 200
    assert client.post(reverse("my_profile"), {"phone": "x"}).status_code == 403
    assert effects.audit("preview.owner_started")[-1].actor_id == world.user("manager").pk
    assert client.post(reverse("owner_preview_stop"))["Location"] == reverse(
        "lot_detail", args=[lot.pk]
    )
    # The person page's own start is the board's.
    assert _refused(_view_as(client, target.person))


@pytest.mark.scenario("preview.view_as_person", persona="secretary")
def test_a_board_member_is_shown_without_board_powers(world, as_, test_system):
    client = as_("secretary")
    _view_as(client, world["treasurer"].person)
    page = client.get(reverse("home")).content.decode()
    assert "Their board or staff powers are not shown." in page
    assert _refused(client.get(reverse("people")))
    assert client.get(reverse("lot_detail", args=[world["treasurer"].lot.pk])).status_code == 200


@pytest.mark.scenario("preview.view_as_person", persona="president")
def test_a_former_owner_and_a_tenant_are_seen_as_they_are(world, as_, test_system):
    client = as_("president")
    _view_as(client, world["former_owner"].person)
    assert client.get(reverse("my_history")).status_code == 200
    assert _refused(client.get(reverse("lot_detail", args=[world["former_owner"].lot.pk])))
    client.post(reverse("owner_preview_stop"))
    _view_as(client, world["tenant"].person)
    page = client.get(reverse("home")).content.decode()
    assert f"Viewing as {world['tenant'].person.display_name}" in page


@pytest.mark.scenario("preview.view_as_person", persona="director")
def test_nobody_views_themselves_or_someone_without_a_homeowner_side(
    world, as_, effects, test_system
):
    client = as_("director")
    _view_as(client, world["director"].person)
    _view_as(client, world["manager"].person)
    assert not effects.audit("preview.person_started")
    assert client.get(reverse("people")).status_code == 200  # still the board's own view


@pytest.mark.scenario("preview.view_as_person", persona="treasurer")
def test_view_as_shows_the_persons_own_requests_never_the_viewers(world, as_, test_system):
    from core.scoping import system_access
    from operations.models import OwnerRequest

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
    assert "Tenant asks about the pool" in page and "Treasurer's own ask" not in page
    client.post(reverse("request_action", args=[theirs.pk, "withdraw"]))
    theirs.refresh_from_db()
    assert theirs.state == "submitted", "the preview is read-only"


@pytest.mark.scenario("preview.view_as_person", persona="president")
def test_preview_as_owner_on_an_ownerless_home_keeps_the_one_home_view(world, as_, test_system):
    lot = _new_lot(641, "641 Empty Persona Way (fictional)")
    client = as_("president")
    client.post(reverse("owner_preview_start"), {"lot": lot.pk})
    assert "Preview as owner:" in client.get(reverse("home")).content.decode()


@pytest.mark.scenario("preview.view_as_person")
@pytest.mark.parametrize("who", ["auditor", "sysadmin", "arc_reviewer", "sole_owner", "tenant"])
def test_nobody_else_starts_view_as_a_person(world, as_, effects, test_system, who):
    response = _view_as(as_(who), world["joint_a"].person)
    assert _refused(response), f"{who}: {response.status_code}"
    assert not effects.audit("preview.person_started")


@pytest.mark.scenario("preview.view_as_person", persona="president")
def test_on_production_view_as_a_person_is_404(world, as_, effects, settings):
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    client = as_("president")
    assert _view_as(client, world["sole_owner"].person).status_code == 404
    page = client.get(
        reverse("person_detail", args=[world["sole_owner"].person.pk])
    ).content.decode()
    assert 'data-testid="view-as-person"' not in page
    assert not effects.audit("preview.person_started")


# =============================================================================================
# 14. The welcome letter and the board offices (welcome_offices_preview_056, D157, D158)
# =============================================================================================


@pytest.mark.scenario("welcome.letter")
@pytest.mark.parametrize("who", BOARD)
def test_the_board_saves_a_welcome_letter_version_and_previews_the_pdf(world, as_, effects, who):
    from community import welcome_letter
    from community.models import WelcomeLetterVersion
    from core.scoping import system_access

    client = as_(who)
    response = client.post(
        reverse("letters_settings"),
        {"section": "welcome", "subject": "Hello neighbor", "body": "Our new wording for {home}."},
    )
    assert response.status_code in (200, 302)
    assert welcome_letter.current()[1] == "Our new wording for {home}."
    with system_access("persona"):
        assert WelcomeLetterVersion.objects.exists()
    event = effects.audit()[-1]
    assert "Our new wording" not in str(event.metadata)
    preview = client.get(reverse("welcome_letter_preview"))
    assert preview.status_code == 200 and preview["Content-Type"] == "application/pdf"
    text = _pdf_text(preview.content)
    assert "Hello neighbor" in text and "sign-up code" not in text


@pytest.mark.scenario("welcome.letter")
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner", "tenant"])
def test_nobody_else_saves_or_previews_the_welcome_letter(world, as_, who):
    from community import welcome_letter

    client = as_(who)
    before = welcome_letter.current()[1]
    response = client.post(
        reverse("letters_settings"), {"section": "welcome", "subject": "X", "body": "Y {home}."}
    )
    assert _refused(response), f"{who}: {response.status_code}"
    assert welcome_letter.current()[1] == before
    assert _refused(client.get(reverse("welcome_letter_preview")))


@pytest.mark.scenario("welcome.letter", persona="sole_owner")
def test_an_owner_reads_their_own_welcome_letter_only(world, as_):
    from community import welcome_letter

    welcome_letter.save(
        subject="Welcome home", body="Welcome to {home}.", actor=world.user("president")
    )
    html = as_("sole_owner").get(reverse("getting_started")).content.decode()
    assert 'data-testid="welcome-letter"' in html
    assert f"Welcome to {world['sole_owner'].lot.street_address}" in html
    assert world["joint_a"].lot.street_address not in html


@pytest.mark.scenario("welcome.letter", persona="buyer")
def test_after_a_sale_the_new_owner_with_a_login_is_emailed_the_letter(world, effects):
    """welcome.after_sale (off by default): on, a new owner with a login on a
    home that had a different earlier owner gets the letter with a PDF; a
    buyer without a login never does."""
    from community import services
    from core.policy import SYSTEM

    services.set_rule(
        key="welcome.after_sale", value="true", citation="Board (persona)", actor=SYSTEM
    )
    lot = world["sole_owner"].lot
    services.transfer_lot(
        lot,
        new_owners=[world["tenant"].person],
        transfer_date=_days_ago(1),
        contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Persona"},
        actor=SYSTEM,
    )
    sent = [m for m in effects.emailed("tenant") if m.attachments]
    assert len(sent) == 1 and sent[0].attachments[0][0] == "welcome-letter.pdf"
    assert effects.audit("welcome.letter_sent")[-1].metadata == {
        "person_id": world["tenant"].person.pk,
        "lot_id": lot.pk,
        "how": "after_sale",
    }
    # No login: no letter by email.
    effects.mark()
    nobody = services.record_person(display_name="No Login Buyer (persona)", actor=SYSTEM)
    services.transfer_lot(
        world["paper_owner"].lot,
        new_owners=[nobody],
        transfer_date=_days_ago(1),
        contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Persona"},
        actor=SYSTEM,
    )
    assert not effects.audit("welcome.letter_sent")


DUTIES = "Keeps the minutes and signs certificates. Bylaws Art. V, Sec. 4 (persona)."


@pytest.mark.scenario("offices.duties")
@pytest.mark.parametrize("who", BOARD)
def test_a_board_member_records_an_offices_duties_in_the_setup_guide(world, as_, effects, who):
    """D158: each office's duties from the Bylaws, "in a sentence or two, with
    the article", recorded with a citation on the Setup guide's Records,
    resale and board offices step (B084 fix: free text was refused as "one
    or two plain words", and Who can do what linked to the wrong step)."""
    from community.rules import rule

    client = as_(who)
    roles_page = client.get(reverse("who_can_do_what")).content.decode()
    assert _step("governance_records") in roles_page, "the edit link opens the duties' step"
    step = client.get(_step("governance_records")).content.decode()
    assert 'name="office-secretary_duties__value"' in step
    response = client.post(
        _step("governance_records"),
        {
            "action": "save",
            "office-secretary_duties__value": DUTIES,
            "office-secretary_duties__citation": "Bylaws Art. V, Sec. 4",
        },
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    assert rule("office.secretary_duties") == DUTIES
    changed = effects.audit("community.rule_changed")[-1]
    assert changed.metadata["key"] == "office.secretary_duties"
    assert changed.actor_id == world.user(who).pk
    assert "Keeps the minutes" not in str(changed.metadata)


@pytest.mark.scenario("offices.duties")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "manager", "president"])
def test_everyone_reads_the_board_offices_and_their_recorded_duties(world, as_, who):
    from community import services

    services.set_rule(
        key="office.secretary_duties",
        value=DUTIES,
        citation="Bylaws Art. V, Sec. 4",
        actor=world.user("director"),
    )
    page = as_(who).get(reverse("who_can_do_what"))
    assert page.status_code == 200
    text = page.content.decode()
    assert 'data-testid="office-secretary"' in text and "Keeps the minutes and signs" in text
    edit = _step("governance_records")
    assert (edit in text) == (who == "president"), "only the board gets the edit link"


@pytest.mark.scenario("offices.duties", persona="treasurer")
def test_an_office_grants_no_extra_power(world):
    from core import policy

    for action in policy.PERMISSIONS:
        assert policy.can(world.user("treasurer"), action) == policy.can(
            world.user("director"), action
        ), action
