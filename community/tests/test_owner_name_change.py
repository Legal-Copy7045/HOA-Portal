"""Change name (owner, 2026-12-02; 0.88.0, owner 2026-12-08): "Change my
name" is on My profile, and each owner on the deed asks only for their own
name; a board member who is not the person (nor an owner of that home)
approves it. Nobody asks for a co-owner's name. A new name that looks like a
different person asks "Are you trying to change ownership?" first (0.86.0).
The board changes a name from the person's page with a reason and a fresh
check, never their own or a co-owner's. The old name stays in the
append-only name history; the audit has ids only. Fictional data only."""

from __future__ import annotations

import time

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import name_changes, services
from community.models import (
    Account,
    AccountChangeRequest,
    ContactKind,
    NameChangeHow,
    Ownership,
    Person,
    PersonNameChange,
)
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _ownership(user, lot):
    with system_access("t"):
        return Ownership.objects.get(person__user=user, lot=lot, end_date__isnull=True)


def _fresh(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


@pytest.fixture
def w():
    lot, other_lot = LotFactory(), LotFactory()
    owner = make_member(lots=[lot])
    spouse = make_member(lots=[lot])
    # First names a married-name request keeps (owner 2026-12-08: a name that
    # looks like another person asks about an ownership change first).
    with system_access("t"):
        Person.objects.filter(user=spouse).update(display_name="Sam Single")
        Person.objects.filter(user=owner).update(display_name="Robin Single")
    return {
        "lot": lot,
        "owner": owner,
        "spouse": spouse,
        "other_owner": make_member(lots=[other_lot]),
        "other_lot": other_lot,
        "board": make_member(board=True),
        "board2": make_member(board=True),
    }


def _history(person):
    with system_access("t"):
        return list(PersonNameChange.objects.filter(person=person))


URL = "my_name_change"


def _ask(client, user, name="Robin Married", legal="", reason="Married name", **extra):
    client.force_login(user)
    return client.post(
        reverse(URL), {"display_name": name, "legal_name": legal, "reason": reason, **extra}
    )


def _waiting(user):
    with system_access("t"):
        return AccountChangeRequest.objects.get(
            action="rename_owner", ownership__person__user=user, state="pending"
        )


# --- One's own name: asked from My profile, approved by the board --------------------------


def test_owner_changes_own_name_and_the_old_one_is_kept(
    client, w, django_capture_on_commit_callbacks
):
    me = _person(w["owner"])
    old = me.display_name
    client.force_login(w["owner"])
    profile = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="change-my-name"' in profile and reverse(URL) in profile
    page = client.get(reverse(URL))
    assert page.status_code == 200 and b"Change my name" in page.content
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = _ask(client, w["owner"], legal="Robin A. Married")
    assert response.status_code == 302 and response.url == reverse("my_profile") + "#about"
    assert callbacks  # the board is told after the commit
    me.refresh_from_db()
    assert me.display_name == old and _history(me) == []  # nothing changes before the board
    change = _waiting(w["owner"])
    assert (change.name, change.legal_name, change.reason) == (
        "Robin Married",
        "Robin A. Married",
        "Married name",
    )
    assert change.requested_by == w["owner"] and change.ownership.person == me
    # My profile says it waits; a second request is refused.
    profile = client.get(reverse("my_profile")).content.decode()
    assert 'data-testid="name-waiting"' in profile and "Robin Married" in profile
    assert b'data-testid="name-change-waiting"' in client.get(reverse(URL)).content
    with pytest.raises(services.CommunityError, match="already waiting"):
        name_changes.request_own_name_change(
            me, display_name="Robin Other", reason="r", actor=w["owner"]
        )
    services.decide_account_change(change, approve=True, actor=w["board"])
    me.refresh_from_db()
    assert (me.display_name, me.legal_name) == ("Robin Married", "Robin A. Married")
    (row,) = _history(me)
    assert (row.old_display_name, row.new_display_name, row.reason, row.how) == (
        old,
        "Robin Married",
        "Married name",
        NameChangeHow.REQUEST,
    )
    assert row.changed_by == w["board"] and row.change_request_id == change.pk
    event = AuditEvent.objects.get(action="person.name_changed")
    assert event.metadata == {
        "person_id": me.pk,
        "how": "request",
        "name_change_id": row.pk,
        "change_request_id": change.pk,
    }
    assert "Robin" not in str(event.metadata)
    requested = AuditEvent.objects.get(action="account.change_requested")
    assert "Robin" not in str(requested.metadata)
    # My home, My profile and the person's own history show the new name.
    assert b"Robin Married" in client.get(reverse("my_lot")).content
    assert b"Married name" in client.get(reverse(URL)).content


def test_a_name_needs_a_reason_and_plain_text(w):
    me = _person(w["owner"])
    with pytest.raises(services.CommunityError, match="why"):
        name_changes.request_own_name_change(
            me, display_name="Robin New", reason=" ", actor=w["owner"]
        )
    with pytest.raises(services.CommunityError, match="<"):
        name_changes.request_own_name_change(
            me, display_name="<b>x</b>", reason="typo", actor=w["owner"]
        )
    with pytest.raises(services.CommunityError, match="already"):
        name_changes.request_own_name_change(
            me, display_name=me.display_name, reason="typo", actor=w["owner"]
        )
    with system_access("t"):
        assert not AccountChangeRequest.objects.filter(action="rename_owner").exists()


def test_nobody_changes_someone_else_directly_as_themselves(w):
    with pytest.raises(PermissionDenied):
        name_changes.request_own_name_change(
            _person(w["spouse"]), display_name="Sam Y", reason="r", actor=w["owner"]
        )
    with pytest.raises(PermissionDenied):
        name_changes.request_own_name_change(
            _person(w["owner"]), display_name="Robin Y", reason="r", actor=SYSTEM
        )


def test_nobody_asks_for_a_co_owners_name(client, w):
    """Owner 2026-12-08: "only allow individuals to request a change to their
    own name". The service refuses a co-owner's rename and My home offers no
    Change name button."""
    with system_access("t"):
        account = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
    with pytest.raises(services.CommunityError, match="only your own name"):
        services.request_account_change(
            account,
            action="rename_owner",
            ownership=_ownership(w["spouse"], w["lot"]),
            name="Sam Married",
            reason="Married name",
            actor=w["owner"],
        )
    client.force_login(w["owner"])
    page = client.get(reverse("my_lot")).content.decode()
    assert 'data-testid="change-name"' not in page and "Change name</a>" not in page
    assert reverse(URL) in page  # pointed to Change my name instead
    with system_access("t"):
        assert not AccountChangeRequest.objects.filter(action="rename_owner").exists()


def test_the_history_is_append_only(w):
    me = _person(w["owner"])
    change = name_changes.request_own_name_change(
        me, display_name="Robin New", reason="r", actor=w["owner"]
    )
    services.decide_account_change(change, approve=True, actor=w["board"])
    (row,) = _history(me)
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(Exception), transaction.atomic(), connection.cursor() as cur:  # noqa: B017
        cur.execute("UPDATE community_personnamechange SET reason = 'x' WHERE id = %s", [row.pk])


def test_a_board_member_on_the_home_does_not_approve_a_rename_there(w):
    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    co = make_member(lots=[lot])
    change = name_changes.request_own_name_change(
        _person(co), display_name=_person(co).display_name + " Jr", reason="r", actor=co
    )
    with pytest.raises(services.CommunityError):
        services.decide_account_change(change, approve=True, actor=board_owner)
    # A board member asking for their own name never approves it either.
    own = name_changes.request_own_name_change(
        _person(board_owner),
        display_name=_person(board_owner).display_name + " Sr",
        reason="r",
        actor=board_owner,
    )
    with pytest.raises(services.CommunityError):
        services.decide_account_change(own, approve=True, actor=board_owner)
    assert _history(_person(co)) == [] and _history(_person(board_owner)) == []


def test_ones_own_name_is_a_request_the_board_approves(w):
    """Until 0.88.0 one's own name changed at once; now the board approves
    it, and the requester cannot decide it."""
    me = _person(w["owner"])
    change = name_changes.request_own_name_change(
        me, display_name="Robin Married", reason="Married name", actor=w["owner"]
    )
    assert change.state == "pending" and change.requested_by == w["owner"]
    with pytest.raises(PermissionDenied):
        services.decide_account_change(change, approve=True, actor=w["owner"])
    services.decide_account_change(change, approve=False, note="Send the license", actor=w["board"])
    me.refresh_from_db()
    assert me.display_name == "Robin Single" and _history(me) == []
    assert not hasattr(name_changes, "change_own_name")


# --- "Are you trying to change ownership?" on one's own name (0.86.0, kept) --------------


def test_a_different_person_name_asks_first_and_sends_nothing(client, w):
    response = _ask(client, w["owner"], name="Pat Buyer", reason="New owner")
    page = response.content.decode()
    assert response.status_code == 200 and 'data-testid="ownership-prompt"' in page
    assert 'data-testid="prompt-transfer"' in page and 'data-testid="prompt-same"' in page
    with system_access("t"):
        assert not AccountChangeRequest.objects.exists()


def test_yes_the_home_is_sold_opens_the_transfer_request_with_the_buyer(client, w):
    response = _ask(client, w["owner"], name="Pat Buyer", reason="Sold", different="transfer")
    account_id = _ownership(w["owner"], w["lot"]).account_id
    assert response.status_code == 302
    assert response.url == reverse("my_lot") + f"#transfer-{account_id}"
    page = client.get(reverse("my_lot")).content.decode()
    assert 'data-testid="transfer-prefilled"' in page and 'value="Pat Buyer"' in page
    assert AuditEvent.objects.filter(
        action="account.rename_prompted", metadata__choice="transfer"
    ).exists()
    with system_access("t"):
        assert not AccountChangeRequest.objects.exists()  # nothing sent yet


def test_yes_an_owner_joins_opens_the_deed_change(client, w):
    response = _ask(client, w["owner"], name="Pat Partner", reason="Joined", different="deed")
    account_id = _ownership(w["owner"], w["lot"]).account_id
    assert response.url == reverse("my_lot") + f"#deed-change-{account_id}"
    page = client.get(reverse("my_lot")).content.decode()
    assert 'data-testid="ownership-change-prefilled"' in page and 'value="Pat Partner"' in page


def test_no_its_my_name_sends_it_flagged_for_the_board(client, w):
    response = _ask(client, w["owner"], name="Jordan Newname", reason="Changed", different="same")
    assert response.status_code == 302
    change = _waiting(w["owner"])
    assert change.name_looks_different is True
    assert AuditEvent.objects.filter(
        action="account.rename_prompted", metadata__choice="rename"
    ).exists()


# --- Who may ask --------------------------------------------------------------------------


def test_another_homes_owner_gets_404(client, w):
    """The page has no person in its address: each login reaches only its
    own name. The old My home address (by ownership id) is gone."""
    client.force_login(w["other_owner"])
    old = f"/my-home/owners/{_ownership(w['owner'], w['lot']).pk}/name/"
    assert client.get(old).status_code == 404
    assert client.post(old, {"display_name": "Hijack", "reason": "x"}).status_code == 404
    page = client.get(reverse(URL)).content.decode()
    assert _person(w["other_owner"]).display_name in page
    assert _person(w["owner"]).display_name not in page
    assert _history(_person(w["owner"])) == []
    # Owners never open the board's page.
    assert client.get(reverse("person_name_change", args=[_person(w["owner"]).pk])).status_code in (
        403,
        404,
    )


def test_a_household_member_is_pointed_to_the_board(client, w):
    member = make_member()
    with system_access("t"):
        account = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
    services.add_account_contact(
        account, person=_person(member), kind=ContactKind.AUTHORIZED, actor=SYSTEM
    )
    client.force_login(member)
    page = client.get(reverse(URL)).content.decode()
    assert 'data-testid="name-change-not-owner"' in page
    response = _ask(client, member, name=_person(member).display_name + " Jr")
    assert response.status_code == 200
    with system_access("t"):
        assert not AccountChangeRequest.objects.exists()
    with pytest.raises(services.CommunityError, match="owner on the deed"):
        name_changes.request_own_name_change(
            _person(member), display_name="X Y", reason="r", actor=member
        )


def test_a_sold_owners_waiting_rename_is_not_applied_after_the_transfer(w):
    """Ownership transfer: the seller's own request waits; once the home is
    sold the ownership has ended, so the request closed with it (#706)."""
    me = _person(w["owner"])
    change = name_changes.request_own_name_change(
        me, display_name="Robin Married", reason="Married name", actor=w["owner"]
    )
    buyer = make_member()
    services.transfer_lot(w["lot"], new_owners=[_person(buyer)], actor=w["board"])
    with pytest.raises(services.CommunityError, match="already been decided"):
        services.decide_account_change(change, approve=True, actor=w["board2"])
    change.refresh_from_db()
    assert (change.state, change.decision_note) == ("declined", services.HOME_SOLD_NOTE)
    me.refresh_from_db()
    assert me.display_name == "Robin Single"


# --- The board side -------------------------------------------------------------------------


def test_the_board_changes_a_name_with_a_reason_and_a_fresh_check(client, w):
    person = _person(w["owner"])
    url = reverse("person_name_change", args=[person.pk])
    client.force_login(w["board"])
    response = client.post(url, {"display_name": "Robin Board", "reason": "Deed spelling"})
    assert response.status_code == 302 and _history(person) == []  # asks for a fresh check first
    assert AuditEvent.objects.filter(action="contact.staff_change_refused").exists()
    _fresh(client, w["board"])
    mail.outbox.clear()
    response = client.post(url, {"display_name": "Robin Board", "reason": "Deed spelling"})
    assert response.status_code == 302
    person.refresh_from_db()
    assert person.display_name == "Robin Board"
    (row,) = _history(person)
    assert row.how == NameChangeHow.BOARD and row.changed_by == w["board"]
    assert any("Your contact details were changed" in m.subject for m in mail.outbox) or (
        AuditEvent.objects.filter(action="contact.staff_change_notice").exists()
    )
    # The person's page shows the history.
    assert b"Deed spelling" in client.get(url).content


def test_the_board_never_changes_its_own_or_a_co_owners_name(client, w):
    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    co = make_member(lots=[lot])
    _fresh(client, board_owner)
    for target in (board_owner, co):
        person = _person(target)
        url = reverse("person_name_change", args=[person.pk])
        page = client.get(url)
        assert b'data-testid="name-change-refusal"' in page.content
        with pytest.raises(services.CommunityError):
            name_changes.board_change_name(
                person, display_name="Not Allowed", reason="r", actor=board_owner
            )
        assert _history(person) == []
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_the_manager_does_not_change_names(client, w):
    from community.models import Role

    manager = make_member(roles=[Role.MANAGER])
    client.force_login(manager)
    url = reverse("person_name_change", args=[_person(w["owner"]).pk])
    assert client.get(url).status_code == 403
    with pytest.raises(Exception):  # noqa: B017
        name_changes.board_change_name(
            _person(w["owner"]), display_name="Mgr Change", reason="r", actor=manager
        )


def test_letters_read_the_current_name(w):
    """Statements, letters and the directory read Person.display_name when
    they are made, so they show the new name from then on."""
    me = _person(w["owner"])
    change = name_changes.request_own_name_change(
        me, display_name="Robin Current", reason="r", actor=w["owner"]
    )
    services.decide_account_change(change, approve=True, actor=w["board"])
    with system_access("t"):
        names = list(
            Ownership.objects.filter(lot=w["lot"], end_date__isnull=True).values_list(
                "person__display_name", flat=True
            )
        )
    assert "Robin Current" in names


def test_system_may_record_for_the_import(w):
    person = _person(w["spouse"])
    row = name_changes.apply(
        person,
        display_name="Imported Name",
        legal_name="",
        reason="Register import",
        how=NameChangeHow.BOARD,
        actor=SYSTEM,
    )
    assert row.changed_by is None


def test_the_boards_card_shows_the_reason_once_and_lines_up_approve_and_decline(client, w):
    """UI wording 0.86.0: the owner's reason is on the "Asked" line only, and
    Approve, the reason box and Decline sit in one row."""
    assert _ask(client, w["owner"]).status_code == 302
    with system_access("t"):
        change = AccountChangeRequest.objects.get(action="rename_owner")
    client.force_login(w["board"])
    page = client.get(reverse("lot_detail", args=[w["lot"].pk])).content.decode()
    card = page.split("Changes requested by the owners")[1].split("</section>")[0]
    assert card.count("Married name") == 1
    assert "· Married name" in card
    row = card.split('class="decide-row"')[1]
    approve = reverse("account_change_decide", args=[change.pk, "approve"])
    decline = reverse("account_change_decide", args=[change.pk, "decline"])
    assert row.index(approve) < row.index(decline) < row.index('for="decline-note-')


def test_an_owner_asks_until_the_closing_day_of_a_recorded_sale(client, w, monkeypatch):
    """#510: with the sale recorded for a later day they still own the home."""
    import datetime

    from community.services import CommunityError

    ownership = _ownership(w["owner"], w["lot"])
    closing = timezone.localdate() + datetime.timedelta(days=10)
    services.transfer_lot(
        w["lot"], new_owners=[_person(w["other_owner"])], transfer_date=closing, actor=SYSTEM
    )
    ownership.refresh_from_db()
    assert ownership.end_date is not None
    _ask(client, w["owner"])
    change = _waiting(w["owner"])
    late = _ask_service(w, ownership, w["spouse"])
    services.decide_account_change(change, approve=True, actor=w["board"])
    assert _person(w["owner"]).display_name == "Robin Married"
    # From the closing day on there is no ownership left to rename.
    monkeypatch.setattr(Ownership, "is_active", lambda self, on=None: False)
    with pytest.raises(CommunityError, match="already ended"):
        services.decide_account_change(late, approve=True, actor=w["board"])
    with pytest.raises(CommunityError, match="Choose a current owner"):
        _ask_service(w, ownership, w["owner"])


def _ask_service(w, ownership, user):
    with system_access("t"):
        mine = Ownership.objects.get(person__user=user, lot=w["lot"])
    return services.request_account_change(
        mine.account,
        action="rename_owner",
        ownership=mine,
        name="Sam Married",
        reason="Married name",
        actor=user,
    )
