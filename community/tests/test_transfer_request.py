"""My home (owner 2026-12-08, 0.88.0): everyone on the account in one
"Household members" list with their role; Ask to add someone above the deed
change; "Ask to change the owners on the deed" says it is for corrections and
co-owners, not a sale, beside "Request a transfer to a new owner", which
tells the board the home is being sold (and, ticked, asks for the resale
certificate as the owner). The board records the sale with Transfer to new
owner, which closes the request; nobody approves it any other way. Fictional
data only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services
from community.models import (
    Account,
    AccountChangeRequest,
    ContactKind,
    Person,
)
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger.models import ResaleRequest

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _account(lot):
    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def _requests(**filters):
    with system_access("t"):
        return list(AccountChangeRequest.objects.filter(action="transfer", **filters))


def _resales(lot):
    with system_access("t"):
        return list(ResaleRequest.objects.filter(lot=lot))


@pytest.fixture
def w():
    lot = LotFactory()
    owner = make_member(lots=[lot])
    member = make_member()
    services.add_account_contact(
        _account(lot), person=_person(member), kind=ContactKind.AUTHORIZED, actor=SYSTEM
    )
    return {
        "lot": lot,
        "owner": owner,
        "member": member,
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "other_lot": (other := LotFactory()),
        "other_owner": make_member(lots=[other]),
    }


def _ask(client, user, lot, *, days=45, buyers="Pat Buyer", resale=False):
    client.force_login(user)
    data = {
        "action": "transfer",
        "settlement_date": (TODAY + datetime.timedelta(days=days)).isoformat(),
        "name": buyers,
        "reason": "Under agreement",
    }
    if resale:
        data["resale_certificate"] = "on"
    return client.post(reverse("account_change_request", args=[_account(lot).pk]), data)


# --- My home's layout ----------------------------------------------------------------------


def test_household_members_is_one_list_with_each_role(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("my_lot")).content.decode()
    assert "<h3>Household members</h3>" in page
    assert "Owners on the deed</h3>" not in page and "Other people on the account" not in page
    members = page.split('data-testid="household-members"', 1)[1].split("</ul>", 1)[0]
    assert _person(w["owner"]).display_name in members
    assert _person(w["member"]).display_name in members
    roles = members.split('data-testid="member-role">')[1:]
    assert [r.split("<", 1)[0] for r in roles] == ["Owner on the deed", "Household member"]


def test_add_someone_comes_before_the_deed_change_and_the_sale_sits_beside_it(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("my_lot")).content.decode()
    add = page.index("<summary>Ask to add someone</summary>")
    deed = page.index("<summary>Ask to change the owners on the deed</summary>")
    sale = page.index("<summary>Request a transfer to a new owner</summary>")
    assert add < deed < sale
    pair = page.split('data-testid="ownership-requests"', 1)[1]
    assert pair.index("Ask to change the owners on the deed") < pair.index(
        "Request a transfer to a new owner"
    )
    purpose = page.split('data-testid="deed-change-purpose"', 1)[1].split("</p>", 1)[0]
    assert "For corrections, and for adding or removing a co-owner" in purpose
    assert "Not for a sale" in purpose and "#transfer-" in purpose
    assert 'data-testid="change-name"' not in page  # Change my name is on My profile


def test_a_household_member_sees_the_list_but_no_requests(client, w):
    client.force_login(w["member"])
    page = client.get(reverse("my_lot")).content.decode()
    assert "<h3>Household members</h3>" in page
    assert "Request a transfer to a new owner" not in page
    assert "Ask to change the owners on the deed" not in page


# --- Request a transfer to a new owner -------------------------------------------------------


def test_an_owner_tells_the_board_and_the_board_is_told(
    client, w, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = _ask(client, w["owner"], w["lot"])
    assert response.status_code == 302
    [change] = _requests()
    assert change.settlement_date == TODAY + datetime.timedelta(days=45)
    assert change.name == "Pat Buyer" and change.requested_by == w["owner"]
    assert change.state == "pending" and callbacks
    event = AuditEvent.objects.filter(action="account.change_requested").latest("id")
    assert event.metadata["action"] == "transfer" and "Pat" not in str(event.metadata)
    page = client.get(reverse("my_lot")).content.decode()
    assert "Sale to a new owner: closing expected" in page and "Pat Buyer" in page
    assert _resales(w["lot"]) == []  # not ticked


def test_ticked_it_also_asks_for_the_resale_certificate_as_the_owner(client, w):
    _ask(client, w["owner"], w["lot"], resale=True)
    [resale] = _resales(w["lot"])
    assert resale.requested_by == w["owner"]
    assert resale.requester_name == _person(w["owner"]).display_name
    assert resale.expected_settlement == TODAY + datetime.timedelta(days=45)
    assert AuditEvent.objects.filter(action="resale.requested").exists()
    # One open certificate: the box is not offered again, a line says why.
    with system_access("t"):
        AccountChangeRequest.objects.filter(action="transfer").update(state="withdrawn")
    page = client.get(reverse("my_lot")).content.decode()
    sale = page.split('data-testid="transfer-request"', 1)[1].split("</details>", 1)[0]
    assert 'name="resale_certificate"' not in sale and "already open" in sale


def test_one_sale_waits_at_a_time_and_the_date_is_checked(client, w):
    _ask(client, w["owner"], w["lot"])
    with system_access("t"):
        account = _account(w["lot"])
    with pytest.raises(services.CommunityError, match="already waiting"):
        services.request_account_change(
            account, action="transfer", settlement_date=TODAY, actor=w["owner"]
        )
    with pytest.raises(services.CommunityError, match="closing date"):
        services.request_account_change(account, action="transfer", actor=w["owner"])
    with pytest.raises(services.CommunityError, match="two years"):
        services.request_account_change(
            account,
            action="transfer",
            settlement_date=TODAY + datetime.timedelta(days=900),
            actor=w["owner"],
        )
    assert len(_requests()) == 1


def test_the_owner_may_withdraw_it(client, w):
    _ask(client, w["owner"], w["lot"])
    [change] = _requests()
    client.post(reverse("account_change_withdraw", args=[change.pk]))
    change.refresh_from_db()
    assert change.state == "withdrawn"


# --- Who may ask ---------------------------------------------------------------------------


def test_another_homes_owner_gets_404_and_nothing_is_recorded(client, w):
    response = _ask(client, w["other_owner"], w["lot"], resale=True)
    assert response.status_code == 404
    assert _requests() == [] and _resales(w["lot"]) == []


def test_a_household_member_or_the_manager_cannot_ask(client, w):
    from community.models import Role

    assert _ask(client, w["member"], w["lot"]).status_code == 403
    manager = make_member(roles=[Role.MANAGER])
    assert _ask(client, manager, w["lot"]).status_code in (403, 404)
    assert _requests() == []


# --- The board records the sale ------------------------------------------------------------


def test_the_board_card_starts_the_transfer_and_has_no_approve(client, w):
    _ask(client, w["owner"], w["lot"])
    [change] = _requests()
    client.force_login(w["board"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    card = page.split("Changes requested by the owners", 1)[1].split("</section>", 1)[0]
    start = reverse("lot_transfer_sale", args=[w["lot"].pk]) + f"?from_request={change.pk}"
    assert 'data-testid="start-transfer"' in card and start in card
    assert reverse("account_change_decide", args=[change.pk, "approve"]) not in card
    assert reverse("account_change_decide", args=[change.pk, "decline"]) in card
    # Approving it any other way is refused; declining works.
    with pytest.raises(services.CommunityError, match="Transfer to new owner"):
        services.decide_account_change(change, approve=True, actor=w["board"])
    services.decide_account_change(
        change, approve=False, note="Sale fell through", actor=w["board"]
    )
    change.refresh_from_db()
    assert change.state == "declined"


def test_start_the_transfer_fills_in_the_closing_date(client, w):
    _ask(client, w["owner"], w["lot"])
    [change] = _requests()
    client.force_login(w["board"])
    url = reverse("lot_transfer_sale", args=[w["lot"].pk])
    page = client.get(f"{url}?from_request={change.pk}").content.decode()
    assert change.settlement_date.isoformat() in page
    # Another home's request, or a decided one, fills in nothing.
    other = LotFactory()
    other_page = client.get(
        reverse("lot_transfer_sale", args=[other.pk]) + f"?from_request={change.pk}"
    ).content.decode()
    assert change.settlement_date.isoformat() not in other_page


def test_recording_the_transfer_closes_the_request(client, w):
    """Ownership transfer: the sale recorded by a board member closes the
    owners' request as approved by them; the seller's My home is gone."""
    _ask(client, w["owner"], w["lot"])
    buyer = make_member()
    services.transfer_lot(
        w["lot"],
        new_owners=[_person(buyer)],
        transfer_date=TODAY,
        actor=w["board"],
    )
    [change] = _requests()
    assert change.state == "approved" and change.decided_by == w["board"]
    assert change.decision_note == services.TRANSFER_RECORDED_NOTE
    event = AuditEvent.objects.filter(
        action="account.change_decided", metadata__how="transfer_recorded"
    ).get()
    assert event.metadata["change_id"] == change.pk
    # The buyer never sees the seller's request.
    client.force_login(buyer)
    assert "Sale to a new owner" not in client.get(reverse("my_lot")).content.decode()


def test_a_board_member_selling_their_own_home_is_another_board_members_matter(client, w):
    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    _ask(client, board_owner, lot)
    [change] = _requests(account__lot=lot)
    page = client.get(reverse("lot_detail", args=[lot.pk])).content.decode()
    assert 'data-testid="start-transfer"' not in page
    with pytest.raises(services.CommunityError):
        services.decide_account_change(change, approve=False, actor=board_owner)
    with pytest.raises(Exception):  # noqa: B017 - own home: the transfer is refused
        services.transfer_lot(lot, new_owners=[_person(w["member"])], actor=board_owner)
    change.refresh_from_db()
    assert change.state == "pending"
    # Another board member sees it and may start the transfer.
    client.force_login(w["board2"])
    page = client.get(reverse("lot_detail", args=[lot.pk])).content.decode()
    assert 'data-testid="start-transfer"' in page
