"""Preview as owner: the board sees exactly what one lot's owner sees, read-only."""

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from community.tests.factories import LotFactory, days_ago, make_member
from core import policy

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot, other = LotFactory(), LotFactory()
    return {
        "lot": lot,
        "other": other,
        "board": make_member(board=True),
        "owner": make_member(lots=[lot]),
        "owner_other": make_member(lots=[other]),
    }


def _start(client, user, lot):
    client.force_login(user)
    return client.post(reverse("owner_preview_start"), {"lot": lot.pk})


def test_board_sees_the_owners_menu_and_scope(client, w):
    _start(client, w["board"], w["lot"])
    page = client.get(reverse("home"))
    # A home with an owner is now viewed as that owner (View as a person).
    assert b"Viewing as " in page.content
    assert b">Association<" not in page.content  # board menu gone
    assert client.get(reverse("board_home")).status_code == 403
    assert client.get(reverse("my_lot")).status_code == 200
    assert client.get(reverse("lot_detail", args=[w["other"].pk])).status_code in (403, 404)
    assert AuditEvent.objects.filter(action="preview.owner_started", actor=w["board"]).exists()


def test_homeowner_view_is_read_only(client, w):
    _start(client, w["board"], w["lot"])
    response = client.post(reverse("my_profile"), {"phone": "x"})
    assert response.status_code == 403


def test_exit_restores_the_board_view(client, w):
    _start(client, w["board"], w["lot"])
    response = client.post(reverse("owner_preview_stop"))
    assert response["Location"] == reverse("lot_detail", args=[w["lot"].pk])  # where it began
    assert client.get(reverse("people")).status_code == 200
    assert AuditEvent.objects.filter(action="preview.owner_stopped").exists()


def test_owners_cannot_use_homeowner_view(client, w):
    assert _start(client, w["owner"], w["other"]).status_code == 403


def test_preview_affects_only_the_viewer(client, w):
    _start(client, w["board"], w["lot"])
    assert policy.can(w["owner_other"], "vote.cast")  # other users unchanged
    assert not policy.roles_for(w["owner_other"]).owned_lot_ids & {w["lot"].pk}


def test_preview_ends_if_the_viewer_loses_the_role(client, w):
    from community.models import BoardSeat
    from core.scoping import system_access

    _start(client, w["board"], w["lot"])
    with system_access("t"):
        BoardSeat.objects.filter(person__user=w["board"]).update(
            ended_on=days_ago(1), end_reason="resigned"
        )
    page = client.get(reverse("home"))
    assert b"Preview as owner:" not in page.content


def test_preview_says_where_the_owners_pay_panel_would_be(client, w, monkeypatch):
    # Owner 2026-11-30: in the preview My account showed no way to pay; the
    # preview cannot pay, so a note stands where Make a payment would be.
    from ledger import services as ledger_services
    from ledger import views as ledger_views

    monkeypatch.setattr(ledger_views, "online_payments_enabled", lambda request=None: True)
    from core.policy import SYSTEM

    ledger_services.post_charge(
        lot=w["lot"], kind="other_charge", amount_cents=4600, description="Test", actor=SYSTEM
    )
    _start(client, w["board"], w["lot"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="preview-pay-note"' in page
    client.post(reverse("owner_preview_stop"))
    client.force_login(w["owner"])
    assert (
        'data-testid="preview-pay-note"' not in client.get(reverse("my_account")).content.decode()
    )
