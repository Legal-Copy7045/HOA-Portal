"""A resale certificate request reaches whoever prepares it (owner 2026-12-08,
0.88.0: "it doesn't appear in the Board members list of things to do ... It
also doesn't appear for a manager")."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Role, RoleAssignment
from community.tests.factories import LotFactory, make_member
from core.my_items import LEGAL_AREAS, items_for, nav_counts
from core.policy import SYSTEM, invalidate_roles
from core.scoping import system_access
from ledger import services

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(django_capture_on_commit_callbacks):
    board = make_member(board=True, email="b1@example.com")
    board2 = make_member(board=True, email="b2@example.com")
    manager = make_member(roles=[Role.MANAGER], email="mgr@example.com")
    auditor = make_member(roles=[Role.AUDITOR], email="aud@example.com")
    lot = LotFactory()
    owner = make_member(lots=[lot], email="seller@example.com")
    other = make_member(lots=[LotFactory()], email="other@example.com")
    community.set_rule(
        key="resale.deadline_days", value="10", citation="68 Pa.C.S. § 5407(b)", actor=SYSTEM
    )
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "auditor": auditor,
        "owner": owner,
        "other": other,
        "lot": lot,
        "capture": django_capture_on_commit_callbacks,
    }


def _request(w, who="owner", lot=None):
    with w["capture"](execute=True):
        return services.request_resale(
            lot=lot or w["lot"], requester_name="Seller (test)", actor=w[who]
        )


def _resale_items(user):
    return [i for i in items_for(user) if i.area == "Resale certificates"]


def test_the_board_and_the_manager_each_get_it_with_the_deadline(w):
    req = _request(w)
    due = timezone.localdate() + datetime.timedelta(days=10)
    assert req.due_on == due
    for key in ("board", "board2", "manager"):
        (item,) = _resale_items(w[key])
        assert item.url == reverse("resale_detail", args=[req.pk])
        assert item.due == due and "Start preparing it" in item.detail
        assert w["lot"].label in item.title
        assert item.side == "board" and item.nav == "resales"
    for key in ("auditor", "owner", "other"):
        assert _resale_items(w[key]) == []
    assert "Resale certificates" in LEGAL_AREAS  # never left off a shortened list


def test_it_counts_on_the_menu_and_leaves_once_issued(w):
    before = nav_counts(w["manager"]).get("resales", 0)
    req = _request(w)
    assert nav_counts(w["manager"])["resales"] == before + 1
    services.RESALE.apply(req, "start", actor=w["manager"])
    (item,) = _resale_items(w["board"])
    assert "Issue the certificate" in item.detail
    services.RESALE.apply(req, "cancel", actor=w["board"], note="Sale fell through")
    assert _resale_items(w["board"]) == [] and _resale_items(w["manager"]) == []


def test_an_overdue_request_says_so(w):
    req = _request(w)
    from ledger.models import ResaleRequest

    with system_access("test"):
        ResaleRequest.objects.filter(pk=req.pk).update(
            due_on=timezone.localdate() - datetime.timedelta(days=1)
        )
    (item,) = _resale_items(w["manager"])
    assert item.overdue and "Overdue since" in item.detail and item.tone == "danger"


def test_a_board_members_own_home_is_another_board_members(w):
    own_lot = LotFactory()
    seller = make_member(board=True, lots=[own_lot], email="b3@example.com")
    _request({**w, "seller": seller}, who="seller", lot=own_lot)
    assert _resale_items(seller) == []
    assert len(_resale_items(w["board"])) == 1 and len(_resale_items(w["manager"])) == 1


def test_the_preparers_are_emailed_not_the_seller(w):
    mail.outbox.clear()
    req = _request(w)
    to = sorted(a for m in mail.outbox for a in m.to)
    assert to == ["b1@example.com", "b2@example.com", "mgr@example.com"]
    message = mail.outbox[0]
    assert "[Board]" in message.subject and "Resale certificate" in message.subject
    assert reverse("resale_detail", args=[req.pk]) in message.body
    assert "Seller (test)" not in message.subject


def test_with_no_manager_every_board_member_gets_it_and_the_email(w):
    with system_access("test"):
        row = RoleAssignment.objects.active().get(role=Role.MANAGER, person__user=w["manager"])
    community.end_role(
        row, end_date=timezone.localdate() - datetime.timedelta(days=1), actor=SYSTEM
    )
    invalidate_roles()
    w["manager"].__dict__.pop("_roles_cache", None)
    mail.outbox.clear()
    _request(w)
    assert sorted(a for m in mail.outbox for a in m.to) == ["b1@example.com", "b2@example.com"]
    assert len(_resale_items(w["board"])) == len(_resale_items(w["board2"])) == 1
    assert _resale_items(w["manager"]) == []


def test_the_finance_overview_card_counts_it(client, w):
    _request(w)
    client.force_login(w["manager"])
    page = client.get(reverse("finance_overview")).content.decode()
    assert "Resale certificates" in page


def test_the_requester_and_the_update_address_learn_it_was_issued_or_canceled(w):
    with w["capture"](execute=True):
        req = services.request_resale(
            lot=w["lot"],
            requester_name="Seller (test)",
            requester_email="agent@example.com",
            actor=w["owner"],
        )
    mail.outbox.clear()
    from ledger import demo_resale

    demo_resale.ready(w["board"], req, preparer=w["manager"])
    mail.outbox.clear()
    with w["capture"](execute=True):
        services.RESALE.apply(req, "issue", actor=w["manager"])
    to = sorted(a for m in mail.outbox for a in m.to)
    assert to == ["agent@example.com", "seller@example.com"]
    message = mail.outbox[0]
    assert "issued" in message.subject and not message.attachments
    assert reverse("resale_detail", args=[req.pk]) in message.body
    with w["capture"](execute=True):
        other = services.request_resale(lot=w["lot"], requester_name="Again", actor=w["owner"])
    mail.outbox.clear()
    with w["capture"](execute=True):
        services.RESALE.apply(other, "cancel", actor=w["board"], note="Sale fell through")
    assert [m.to for m in mail.outbox] == [["seller@example.com"]]
    assert "canceled" in mail.outbox[0].subject


def test_the_crumb_links_to_the_list_only_for_people_who_may_open_it(w, client):
    """0.110 walk: someone who may read a certificate but not ask for one (a household member,
    the auditor) had a crumb link to the list, which refused them."""
    req = _request(w)
    url = reverse("resale_detail", args=[req.pk])
    link = f'href="{reverse("resales")}"'
    client.force_login(w["owner"])
    assert link in client.get(url).content.decode()
    client.force_login(w["auditor"])
    page = client.get(url)
    assert page.status_code == 200
    assert link not in page.content.decode()
    assert client.get(reverse("resales")).status_code == 403
