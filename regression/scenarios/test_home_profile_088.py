"""0.88.0, owner feedback from testing (2026-12-08): My home, My profile and
My account, walked as each person they concern.

* ``names.own_only``: Change my name is on My profile; each owner on the deed
  asks for their own name only, and a board member other than them approves.
* ``account_change.transfer_request``: Request a transfer to a new owner on
  My home; the board records the sale with Transfer to new owner, which
  closes the request.
* ``profile.cards``: My profile as the owner's mockup: six cards (About me, How
  we reach you, Owner directory for owners, Email updates, Sign-in and
  security, Words and data) and Appearance across; Install the app is gone;
  the profile photo (set, shown in the directory only when chosen).
* ``statements.no_consent_by_mail``: without the email choice everything
  comes by mail, statements included, whatever the paper-statements setting.
* ``my_account.upcoming_and_special``: Upcoming charges (next 90 days) and the
  special assessment's "N of M payments made" line with the schedule folded.

Fictional people only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.scoping import system_access

pytestmark = pytest.mark.django_db

OWNERS_ASKING = ("sole_owner", "joint_a", "two_lots")
LOT_OF = {"sole_owner": "sole_owner", "joint_a": "joint", "two_lots": "two_lots_1"}
NOT_ON_DEED = ("authorized", "view_only", "tenant")


def _account(world, lot_name):
    from community.models import Account

    with system_access("persona account"):
        return Account.objects.get(lot=world.lots[lot_name], closed_on__isnull=True)


def _requests(**filters) -> list:
    from community.models import AccountChangeRequest

    with system_access("persona account changes"):
        return list(AccountChangeRequest.objects.filter(**filters))


def _name(world, key) -> str:
    """Read the name afresh: never refresh the world's shared Person object,
    whose in-memory name would outlive this scenario's rollback."""
    from community.models import Person

    with system_access("persona name"):
        return Person.objects.get(pk=world[key].person.pk).display_name


# --- names.own_only ---------------------------------------------------------------------------


@pytest.mark.scenario("names.own_only")
@pytest.mark.parametrize("who", OWNERS_ASKING)
def test_an_owner_asks_for_their_own_name_and_another_board_member_approves(
    world, as_, effects, who
):
    from community import services

    old = _name(world, who)
    new = old.split(" [")[0] + " Married"
    client = as_(who)
    assert 'data-testid="change-my-name"' in client.get(reverse("my_profile")).content.decode()
    effects.mark()
    response = client.post(
        reverse("my_name_change"),
        {"display_name": new, "legal_name": "", "reason": "Married name"},
    )
    assert response.status_code == 302
    assert _name(world, who) == old  # nothing changes before the board decides
    [change] = _requests(action="rename_owner", requested_by=world.user(who), state="pending")
    assert change.ownership.person_id == world[who].person.pk
    assert effects.audit("account.change_requested")
    services.decide_account_change(change, approve=True, actor=world.user("secretary"))
    assert _name(world, who) == new
    event = effects.audit("person.name_changed")[-1]
    assert event.metadata["how"] == "request" and new not in str(event.metadata)


@pytest.mark.scenario("names.own_only", persona="mixed_sole")
def test_a_co_owner_cannot_ask_for_the_other_owners_name(world, effects):
    from community import services
    from community.models import Ownership

    with system_access("persona ownership"):
        theirs = Ownership.objects.active().get(person=world["mixed_joint"].person)
    effects.mark()
    with pytest.raises(services.CommunityError, match="only your own name"):
        services.request_account_change(
            _account(world, "mixed"),
            action="rename_owner",
            ownership=theirs,
            name="Mixed Renamed",
            reason="Married name",
            actor=world.user("mixed_sole"),
        )
    assert _requests(action="rename_owner") == []
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("names.own_only")
@pytest.mark.parametrize("who", NOT_ON_DEED)
def test_people_not_on_the_deed_are_pointed_to_the_board(world, as_, effects, who):
    client = as_(who)
    page = client.get(reverse("my_name_change")).content.decode()
    assert 'data-testid="name-change-not-owner"' in page
    effects.mark()
    old = _name(world, who)
    client.post(
        reverse("my_name_change"),
        {"display_name": old.split(" [")[0] + " Jr", "legal_name": "", "reason": "r"},
    )
    assert _requests(action="rename_owner") == [] and _name(world, who) == old
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("names.own_only", persona="president")
def test_a_board_member_never_approves_their_own_name(world, effects):
    from django.core.exceptions import PermissionDenied

    from community import name_changes, services

    me = world["president"].person
    change = name_changes.request_own_name_change(
        me, display_name="President Renamed", reason="Married name", actor=world.user("president")
    )
    effects.mark()
    with pytest.raises((PermissionDenied, services.CommunityError)):
        services.decide_account_change(change, approve=True, actor=world.user("president"))
    change.refresh_from_db()
    assert change.state == "pending" and "Renamed" not in _name(world, "president")
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("names.own_only", persona="manager")
def test_the_manager_does_not_decide_a_name(world, effects):
    from django.core.exceptions import PermissionDenied

    from community import name_changes, services

    change = name_changes.request_own_name_change(
        world["sole_owner"].person,
        display_name="Sole owner Married",
        reason="Married name",
        actor=world.user("sole_owner"),
    )
    effects.mark()
    with pytest.raises((PermissionDenied, services.CommunityError)):
        services.decide_account_change(change, approve=True, actor=world.user("manager"))
    change.refresh_from_db()
    assert change.state == "pending"
    assert effects.nothing_changed(), effects.changes()


# --- account_change.transfer_request ----------------------------------------------------------


def _ask_sale(client, account, days=40, resale=False):
    data = {
        "action": "transfer",
        "settlement_date": (timezone.localdate() + datetime.timedelta(days=days)).isoformat(),
        "name": "Pat Buyer (fictional)",
        "reason": "Under agreement",
    }
    if resale:
        data["resale_certificate"] = "on"
    return client.post(reverse("account_change_request", args=[account.pk]), data)


@pytest.mark.scenario("account_change.transfer_request")
@pytest.mark.parametrize("who", OWNERS_ASKING)
def test_an_owner_tells_the_board_of_a_sale_and_the_recorded_transfer_closes_it(
    world, as_, effects, who
):
    from community import services
    from ledger.models import ResaleRequest

    account = _account(world, LOT_OF[who])
    client = as_(who)
    page = client.get(reverse("my_lot")).content.decode()
    assert "Request a transfer to a new owner" in page and "<h3>Household members</h3>" in page
    effects.mark()
    assert _ask_sale(client, account, resale=True).status_code == 302
    [change] = _requests(action="transfer", account=account)
    assert change.state == "pending" and change.requested_by == world.user(who)
    assert effects.audit("account.change_requested")[-1].metadata["action"] == "transfer"
    with system_access("persona resale"):
        resale = ResaleRequest.objects.filter(lot=account.lot).latest("created_at")
    assert resale.requested_by == world.user(who)
    # The board starts the transfer from the card, then records it.
    board = as_("president")
    detail = board.get(reverse("lot_detail", args=[account.lot_id])).content.decode()
    assert f"?from_request={change.pk}" in detail
    buyer = services.record_person(
        display_name="Pat Buyer (fictional)", actor=world.user("president")
    )
    services.transfer_lot(account.lot, new_owners=[buyer], actor=world.user("president"))
    change.refresh_from_db()
    assert change.state == "approved" and change.decided_by == world.user("president")
    assert effects.audit("account.change_decided")[-1].metadata["how"] == "transfer_recorded"


@pytest.mark.scenario("account_change.transfer_request")
@pytest.mark.parametrize("who", (*NOT_ON_DEED, "former_owner", "manager"))
def test_people_not_on_the_deed_cannot_ask_for_a_transfer(world, as_, effects, who):
    lot = "sole_owner" if who == "tenant" else "joint"
    account = _account(world, lot)
    effects.mark()
    response = _ask_sale(as_(who), account)
    assert response.status_code in (403, 404)
    assert _requests(action="transfer") == []
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("account_change.transfer_request", persona="secretary")
def test_the_board_never_approves_a_sale_request_without_recording_it(world, as_, effects):
    from community import services

    _ask_sale(as_("sole_owner"), _account(world, "sole_owner"))
    [change] = _requests(action="transfer")
    effects.mark()
    with pytest.raises(services.CommunityError, match="Transfer to new owner"):
        services.decide_account_change(change, approve=True, actor=world.user("secretary"))
    change.refresh_from_db()
    assert change.state == "pending"
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("account_change.transfer_request", persona="director")
def test_a_board_member_selling_their_own_home_never_records_it(world, as_, effects):
    from community import services

    account = _account(world, "director")
    _ask_sale(as_("director"), account)
    [change] = _requests(action="transfer", account=account)
    page = as_("director").get(reverse("lot_detail", args=[account.lot_id])).content.decode()
    assert f"?from_request={change.pk}" not in page
    effects.mark()
    buyer = world["sole_owner"].person
    with pytest.raises(Exception):  # noqa: B017 - own home (D65): refused, whatever the class
        services.transfer_lot(account.lot, new_owners=[buyer], actor=world.user("director"))
    change.refresh_from_db()
    assert change.state == "pending"
    assert not effects.audit("ownership.transferred")


# --- profile.cards (the owner's mockup: six cards two by two, Appearance across) ---------------


@pytest.mark.scenario("profile.cards")
@pytest.mark.parametrize(
    "who", ("sole_owner", "paper_owner", "authorized", "tenant", "president", "manager", "auditor")
)
def test_my_profile_is_six_cards_without_install_the_app(world, as_, effects, who):
    page = as_(who).get(reverse("my_profile")).content.decode()
    # A tenant has no notices choice, so no "How we reach you" card; everyone has Contact details.
    reach = [] if who == "tenant" else ["reach"]
    anchors = ["about", *reach, "contact", "choices", "security", "words", "appearance"]
    positions = [page.index(f'id="{a}"') for a in anchors]
    assert positions == sorted(positions)
    assert "Install the app" not in page and "data-install-app" not in page
    assert reverse("my_name_change") in page and reverse("mfa_index") in page
    # The Owner directory card is for owners on the deed only; residents
    # (household, tenant) get the opt-in card for their home (0.108.0).
    owner = who in ("sole_owner", "paper_owner", "president")
    resident = who in ("authorized", "tenant")
    assert ('id="directory"' in page) is (owner or resident), who
    assert ('data-testid="directory-card"' in page) is owner, who
    assert ('data-testid="resident-directory-card"' in page) is resident, who
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("profile.cards", persona="sole_owner")
def test_a_photo_shows_in_the_directory_only_when_chosen(world, as_, effects):
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (300, 200), (40, 120, 70)).save(out, "JPEG")
    upload = SimpleUploadedFile("me.jpg", out.getvalue(), content_type="image/jpeg")
    owner = as_("sole_owner")
    assert owner.post(reverse("my_photo"), {"photo": upload}).status_code == 302
    assert effects.audit("profile.photo_set")[-1].metadata == {
        "person_id": world["sole_owner"].person.pk
    }
    url = reverse("profile_photo", args=[world["sole_owner"].person.pk])
    assert owner.get(url).status_code == 200
    neighbor = as_("joint_a")
    owner.post(
        reverse("my_profile"),
        {"section": "directory", "in_directory": "on", "directory_show_photo": ""},
    )
    assert url not in neighbor.get(reverse("directory")).content.decode()
    assert neighbor.get(url).status_code == 404  # listed, photo not shown (the default)
    owner.post(
        reverse("my_profile"),
        {"section": "directory", "in_directory": "on", "directory_show_photo": "on"},
    )
    assert f'src="{url}"' in neighbor.get(reverse("directory")).content.decode()
    assert neighbor.get(url).status_code == 200


# --- statements.no_consent_by_mail ---------------------------------------------------------


def _emailed(account) -> set[str]:
    from ledger.statement_email import recipients

    return {r.email for r in recipients(account)}


def _paper_people(lot) -> set[int]:
    from community.services import paper_statement_groups

    return {p for g in paper_statement_groups(lot_ids=[lot.pk]) for p in g["people"]}


@pytest.mark.scenario("statements.no_consent_by_mail")
@pytest.mark.parametrize("who", ("sole_owner", "paper_owner", "paper_no_login"))
def test_owners_get_the_statement_one_way_by_their_choice(world, effects, who):
    lot = world.lots[who]
    account = _account(world, who)
    email = world[who].email
    if who == "sole_owner":  # chose email
        assert email in _emailed(account) and world[who].person.pk not in _paper_people(lot)
    else:  # chose mail, or has no login: paper, never the email
        assert email not in _emailed(account) and world[who].person.pk in _paper_people(lot)
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("statements.no_consent_by_mail", persona="sole_owner")
def test_an_owner_who_switches_to_mail_gets_paper_whatever_the_setting(world, as_, effects):
    from comms import paper_statements

    client = as_("sole_owner")
    client.post(reverse("my_profile"), {"section": "notices", "choice": "post"})
    assert effects.audit("profile.updated")
    lot, account = world.lots["sole_owner"], _account(world, "sole_owner")
    assert world["sole_owner"].email not in _emailed(account)
    assert world["sole_owner"].person.pk in _paper_people(lot)
    assert paper_statements.current() is not None  # paper statements are always on
    page = client.get(reverse("my_profile")).content.decode()
    assert "keep emailing" not in page


@pytest.mark.scenario("statements.no_consent_by_mail", persona="authorized")
def test_a_household_member_gets_the_statement_email_only_with_the_email_choice(
    world, as_, effects
):
    account = _account(world, "joint")
    assert world["authorized"].email in _emailed(account)  # chose email (persona world)
    as_("authorized").post(reverse("my_profile"), {"section": "notices", "choice": "post"})
    assert world["authorized"].email not in _emailed(account)
    assert world["authorized"].person.pk not in _paper_people(world.lots["joint"])
    assert effects.audit("profile.updated")


# --- my_account.upcoming_and_special ------------------------------------------------------


def _levy(world, installments=10):
    """A special assessment with monthly installments on the 7th from next
    month (fictional), levied as the treasurer through the service."""
    from ledger import special_assessments

    today = timezone.localdate()
    index = today.year * 12 + today.month  # next month, zero-based month index
    dates = [datetime.date((index + i) // 12, (index + i) % 12 + 1, 7) for i in range(installments)]
    return special_assessments.levy(
        title="Persona pond repair (fictional)",
        purpose="Fictional repair",
        total_cents=installments * 21 * 1_000,
        due_dates=dates,
        resolution_ref="Persona resolution 1",
        actor=world.user("treasurer"),
    )


@pytest.mark.scenario("my_account.upcoming_and_special")
@pytest.mark.parametrize("who", ("sole_owner", "joint_a", "authorized"))
def test_upcoming_charges_cover_90_days_and_the_levy_reads_as_one_line(world, as_, effects, who):
    import re

    _levy(world)
    page = as_(who).get(reverse("my_account")).content.decode()
    assert "Upcoming charges (next 90 days)" in page
    table = page.split('data-testid="upcoming-title"', 1)[1].split("</table>", 1)[0]
    horizon = timezone.localdate() + datetime.timedelta(days=90)
    dues = re.findall(r"([A-Z][a-z]{2}) (\d{1,2}), (\d{4})", table)
    assert dues, "no upcoming charge listed"
    for month, day, year in dues:
        due = datetime.datetime.strptime(f"{month} {day} {year}", "%b %d %Y").date()
        assert due <= horizon, f"{due} is past the 90 days"
    # Ten installments are levied; only those within 90 days are listed.
    assert table.count("Persona pond repair") < 10
    card = page.split('data-testid="special-assessment"', 1)[1].split("</section>", 1)[0]
    assert "0 of 10 payments made" in card and "due monthly on the 7th" in card
    assert 'data-testid="special-schedule"' in card  # the schedule folds
    assert effects.audit("special_assessment.levied")


@pytest.mark.scenario("my_account.upcoming_and_special")
@pytest.mark.parametrize("who", ("tenant", "former_owner"))
def test_tenants_and_former_owners_see_no_upcoming_charges_for_the_home(world, as_, effects, who):
    _levy(world)
    effects.mark()
    page = as_(who).get(reverse("my_account"))
    text = page.content.decode() if page.status_code == 200 else ""
    assert "Persona pond repair" not in text
    assert effects.nothing_changed(), effects.changes()
