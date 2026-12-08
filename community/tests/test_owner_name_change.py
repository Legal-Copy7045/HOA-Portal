"""Change name (owner, 2026-12-02): an owner corrects their own name from My
home at once (the board told); a co-owner's name is a request a board member
approves; the board changes a name from the person's page with a reason and
a fresh check, never their own or a co-owner's. The old name stays in the
append-only name history; the audit has ids only; another home's owner gets
404. Fictional data only."""

from __future__ import annotations

import time

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.urls import reverse

from audit.models import AuditEvent
from community import name_changes, services
from community.models import (
    Account,
    AccountChangeRequest,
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
    # A first name the married-name request keeps (owner 2026-12-08: a name
    # that looks like another person asks about an ownership change first).
    with system_access("t"):
        Person.objects.filter(user=spouse).update(display_name="Sam Single")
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


# --- One's own name ------------------------------------------------------------------------


def test_owner_changes_own_name_and_the_old_one_is_kept(
    client, w, django_capture_on_commit_callbacks
):
    me = _person(w["owner"])
    old = me.display_name
    client.force_login(w["owner"])
    url = reverse("owner_name_change", args=[_ownership(w["owner"], w["lot"]).pk])
    page = client.get(url)
    assert page.status_code == 200 and b"Change name" in page.content
    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = client.post(
            url,
            {
                "display_name": "Robin Married",
                "legal_name": "Robin A. Married",
                "reason": "Married name",
            },
        )
    assert response.status_code == 302 and response.url == reverse("my_lot")
    me.refresh_from_db()
    assert (me.display_name, me.legal_name) == ("Robin Married", "Robin A. Married")
    (row,) = _history(me)
    assert (row.old_display_name, row.new_display_name, row.reason, row.how) == (
        old,
        "Robin Married",
        "Married name",
        NameChangeHow.SELF,
    )
    assert callbacks  # the board notice is queued after the commit
    event = AuditEvent.objects.get(action="person.name_changed")
    assert event.metadata == {"person_id": me.pk, "how": "self", "name_change_id": row.pk}
    assert "Robin" not in str(event.metadata)
    # My home and the person's own history show the new name.
    assert b"Robin Married" in client.get(reverse("my_lot")).content
    assert b"Married name" in client.get(url).content


def test_a_name_needs_a_reason_and_plain_text(w):
    me = _person(w["owner"])
    with pytest.raises(services.CommunityError, match="why"):
        name_changes.change_own_name(me, display_name="New Name", reason=" ", actor=w["owner"])
    with pytest.raises(services.CommunityError, match="<"):
        name_changes.change_own_name(me, display_name="<b>x</b>", reason="typo", actor=w["owner"])
    with pytest.raises(services.CommunityError, match="already"):
        name_changes.change_own_name(
            me, display_name=me.display_name, reason="typo", actor=w["owner"]
        )
    assert _history(me) == []


def test_nobody_changes_someone_else_directly_as_themselves(w):
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        name_changes.change_own_name(
            _person(w["spouse"]), display_name="X Y", reason="r", actor=w["owner"]
        )


def test_the_history_is_append_only(w):
    me = _person(w["owner"])
    row = name_changes.change_own_name(me, display_name="Robin New", reason="r", actor=w["owner"])
    with pytest.raises(AppendOnlyError):
        row.delete()
    with pytest.raises(Exception), transaction.atomic(), connection.cursor() as cur:  # noqa: B017
        cur.execute("UPDATE community_personnamechange SET reason = 'x' WHERE id = %s", [row.pk])


# --- A co-owner's name: a request the board decides --------------------------------------


def _ask(client, w, name="Sam Married"):
    client.force_login(w["owner"])
    url = reverse("owner_name_change", args=[_ownership(w["spouse"], w["lot"]).pk])
    assert b"Send to the board" in client.get(url).content
    return client.post(url, {"display_name": name, "legal_name": "", "reason": "Married name"})


def test_a_co_owners_name_is_a_request_the_board_approves(client, w):
    spouse = _person(w["spouse"])
    old = spouse.display_name
    assert _ask(client, w).status_code == 302
    spouse.refresh_from_db()
    assert spouse.display_name == old  # nothing changes before the board decides
    with system_access("t"):
        change = AccountChangeRequest.objects.get(action="rename_owner")
    assert change.name == "Sam Married" and change.reason == "Married name"
    # Neither the requester's household nor the person renamed decides it.
    with pytest.raises(PermissionDenied):
        services.decide_account_change(change, approve=True, actor=w["owner"])
    services.decide_account_change(change, approve=True, actor=w["board"])
    spouse.refresh_from_db()
    assert spouse.display_name == "Sam Married"
    (row,) = _history(spouse)
    assert row.how == NameChangeHow.REQUEST and row.change_request_id == change.pk
    assert row.changed_by == w["board"] and row.old_display_name == old


def test_a_board_member_on_the_home_does_not_approve_a_rename_there(w):
    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    co = make_member(lots=[lot])
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    change = services.request_account_change(
        account,
        action="rename_owner",
        ownership=_ownership(board_owner, lot),
        name="Board New",
        reason="Married name",
        actor=co,
    )
    with pytest.raises(services.CommunityError):
        services.decide_account_change(change, approve=True, actor=board_owner)


def test_ones_own_name_is_not_a_request(w):
    with system_access("t"):
        account = Account.objects.get(lot=w["lot"], closed_on__isnull=True)
    with pytest.raises(services.CommunityError, match="directly"):
        services.request_account_change(
            account,
            action="rename_owner",
            ownership=_ownership(w["owner"], w["lot"]),
            name="Me Again",
            reason="r",
            actor=w["owner"],
        )


# --- Another home's owner -----------------------------------------------------------------


def test_another_homes_owner_gets_404(client, w):
    client.force_login(w["other_owner"])
    for target in (w["owner"], w["spouse"]):
        url = reverse("owner_name_change", args=[_ownership(target, w["lot"]).pk])
        assert client.get(url).status_code == 404
        assert client.post(url, {"display_name": "Hijack", "reason": "x"}).status_code == 404
    assert _history(_person(w["owner"])) == []
    # Owners never open the board's page.
    assert client.get(reverse("person_name_change", args=[_person(w["owner"]).pk])).status_code in (
        403,
        404,
    )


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
    name_changes.change_own_name(me, display_name="Robin Current", reason="r", actor=w["owner"])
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
    assert _ask(client, w).status_code == 302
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
