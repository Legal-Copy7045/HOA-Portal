"""Charge-backs (0.54.0): a board member proposes charging an association
cost to one home's account under a cited rule; a different board member
approves (alone in initial setup mode); never on a board member's own home;
on approval an other charge posts (4910 by default), the owners are emailed
with the citation and how to dispute it, it is on the statement and My
account; a reversal takes it off; owners never reach another home's."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa, security_level, setup_mode
from core.models import SoloApproval
from core.policy import SYSTEM
from ledger import chargebacks
from ledger import services as ledger
from ledger.accounting import journal_lines
from ledger.chargebacks import ChargeBackError
from ledger.models import EntryKind, LedgerEntry
from ledger.models_adjustments import ChargeBack, Outcome

pytestmark = pytest.mark.django_db

CITE = "§7.3 (damage to common elements)"


def fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


@pytest.fixture
def w():
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Beta Way")
    board_home = LotFactory(street_address="3 Gamma Way")
    return SimpleNamespace(
        lot_a=lot_a,
        lot_b=lot_b,
        board_home=board_home,
        owner_a=make_member(lots=[lot_a], email="owner-a@example.test"),
        owner_b=make_member(lots=[lot_b], email="owner-b@example.test"),
        board=make_member(board=True, lots=[board_home]),
        board2=make_member(board=True),
        manager=make_member(roles=[Role.MANAGER]),
    )


def _propose(w, actor=None, lot=None, cents=12500, **kw):
    return chargebacks.propose(
        lot=lot or w.lot_a,
        amount_cents=cents,
        description="Repair of the entrance sign",
        citation_kind="declaration",
        citation=CITE,
        actor=actor or w.board,
        **kw,
    )


def _entries(lot):
    return list(LedgerEntry.objects.unscoped("t").filter(lot=lot))


@pytest.mark.parametrize("level", security_level.LEVELS)
def test_a_second_board_member_approves_at_every_level(
    w, level, django_capture_on_commit_callbacks
):
    if security_level.current() != level:
        security_level.set_initial(level)
    cb = _propose(w)
    assert chargebacks.status(cb) == "waiting" and not _entries(w.lot_a)
    with pytest.raises(ChargeBackError, match="different board member"):
        chargebacks.approve(cb, actor=w.board)
    with django_capture_on_commit_callbacks(execute=True):
        chargebacks.approve(cb, actor=w.board2)
    (entry,) = _entries(w.lot_a)
    assert entry.kind == EntryKind.OTHER_CHARGE and entry.amount_cents == 12500
    assert CITE in entry.description and entry.description.startswith("Charge-back:")
    assert (
        __import__("core.approval_rules")
        .approval_rules.REGISTRY["ledger.chargeback"]
        .was_always_two
    )


def test_the_manager_and_owners_cannot_propose_or_approve(w):
    for who in (w.manager, w.owner_a):
        with pytest.raises(PermissionDenied):
            _propose(w, actor=who)
    cb = _propose(w)
    for who in (w.manager, w.owner_a):
        with pytest.raises(PermissionDenied):
            chargebacks.approve(cb, actor=who)


def test_never_on_a_board_members_own_home(w):
    with pytest.raises(ChargeBackError, match="own home"):
        _propose(w, actor=w.board, lot=w.board_home)
    cb = _propose(w, actor=w.board2, lot=w.board_home)
    with pytest.raises(ChargeBackError, match="own home"):
        chargebacks.approve(cb, actor=w.board)  # recused: their own home
    with pytest.raises(ChargeBackError, match="own home"):
        chargebacks.refuse(cb, note="not ours", actor=w.board)
    assert not chargebacks.board_items(w.board)
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    assert chargebacks.status(cb) == "waiting"


def test_a_citation_description_and_amount_are_required(w):
    with pytest.raises(ChargeBackError, match="rule"):
        chargebacks.propose(
            lot=w.lot_a,
            amount_cents=100,
            description="Sign",
            citation_kind="declaration",
            citation="",
            actor=w.board,
        )
    with pytest.raises(ChargeBackError, match="amount"):
        _propose(w, cents=0)
    with pytest.raises(ChargeBackError, match="Declaration, bylaws"):
        chargebacks.propose(
            lot=w.lot_a,
            amount_cents=100,
            description="Sign",
            citation_kind="whim",
            citation="x1",
            actor=w.board,
        )
    assert not ChargeBack.objects.unscoped("t").exists()


def test_in_setup_mode_one_board_member_completes_it_alone(w, django_capture_on_commit_callbacks):
    setup_mode.start(reason="fresh install")
    with django_capture_on_commit_callbacks(execute=True):
        cb = _propose(w, request=fresh(w.board))
    assert chargebacks.status(cb) == Outcome.APPROVED and cb.decision.alone
    assert SoloApproval.objects.filter(action=chargebacks.ACTION).exists()
    assert len(_entries(w.lot_a)) == 1
    # Never alone on one's own home, even in setup mode.
    with pytest.raises(ChargeBackError, match="own home"):
        _propose(w, lot=w.board_home, request=fresh(w.board))


def test_the_owner_is_emailed_with_the_citation_and_how_to_dispute(
    w, django_capture_on_commit_callbacks
):
    cb = _propose(w)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        chargebacks.approve(cb, actor=w.board2)
    (msg,) = [m for m in mail.outbox if "A charge on your account" in m.subject]
    assert msg.to == ["owner-a@example.test"]
    assert CITE in msg.body and "$125.00" in msg.body and "1 Alpha Way" in msg.body
    assert reverse("requests") + "?mine=1&about=billing" in msg.body
    assert not any("owner-b@example.test" in m.to for m in mail.outbox)


def test_a_former_owner_s_account_emails_the_people_on_it_or_tells_the_board(
    w, django_capture_on_commit_callbacks
):
    """BUG-006 (0.54.0): a charge-back dated before a sale lands on the
    seller's (closed) account; the people who were on it are emailed, never
    the buyer; when none has an address, the board is told."""
    from community import services as community
    from community.tests.factories import PersonFactory, days_ago

    buyer = make_member(email="buyer@example.test")
    community.transfer_lot(
        w.lot_a, new_owners=[buyer.person], transfer_date=days_ago(10), actor=SYSTEM
    )
    cb = _propose(w, charge_on=days_ago(30))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        chargebacks.approve(cb, actor=w.board2)
    (msg,) = [m for m in mail.outbox if "A charge on your account" in m.subject]
    assert msg.to == ["owner-a@example.test"]
    assert not any("buyer@example.test" in m.to for m in mail.outbox)
    # Nobody on the closed account has an address: the board is told.
    lot = LotFactory(street_address="4 Delta Way")
    gone = PersonFactory(email="")
    community.record_ownership(person=gone, lot=lot, start_date=days_ago(400), actor=SYSTEM)
    community.transfer_lot(
        lot, new_owners=[make_member().person], transfer_date=days_ago(10), actor=SYSTEM
    )
    cb2 = _propose(w, lot=lot, charge_on=days_ago(30))
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        chargebacks.approve(cb2, actor=w.board2)
    assert not [m for m in mail.outbox if "A charge on your account" in m.subject]
    told = [m for m in mail.outbox if "could not be emailed" in m.subject]
    assert told and "4 Delta Way" in told[0].body
    event = AuditEvent.objects.get(action="chargeback.notice_unsent")
    assert event.metadata == {"chargeback_id": cb2.pk, "lot_id": lot.pk}


def test_it_is_on_the_statement_the_journal_and_my_account(client, w):
    cb = _propose(w)
    chargebacks.approve(cb, actor=w.board2)
    statement = ledger.owner_statement(w.lot_a.pk, None)
    rows = ledger.statement_rows(statement)
    assert any(CITE in r.description and r.charge_cents == 12500 for r in rows)
    entry = cb.decision.entry
    lines = journal_lines(entry.posted_on, entry.posted_on)
    assert any(ln.account == "4910 Other owner charges" and ln.credit == 12500 for ln in lines)
    client.force_login(w.owner_a)
    html = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="chargebacks"' in html and CITE in html
    assert "Repair of the entrance sign" in html and "about=billing" in html
    client.force_login(w.owner_b)
    assert CITE not in client.get(reverse("my_account")).content.decode()


def test_refused_and_withdrawn_are_kept_and_post_nothing(w):
    one = _propose(w)
    with pytest.raises(ChargeBackError, match="why"):
        chargebacks.refuse(one, note="", actor=w.board2)
    chargebacks.refuse(one, note="Contractor's fault", actor=w.board2)
    two = _propose(w)
    chargebacks.refuse(two, note="", actor=w.board)
    assert one.decision.outcome == Outcome.REFUSED and two.decision.outcome == Outcome.WITHDRAWN
    assert not _entries(w.lot_a)
    with pytest.raises(ChargeBackError, match="already decided"):
        chargebacks.approve(one, actor=w.board2)


def test_a_reversal_takes_it_off_and_only_a_board_member_reverses(w):
    cb = _propose(w)
    chargebacks.approve(cb, actor=w.board2)
    entry = cb.decision.entry
    with pytest.raises(PermissionDenied):
        ledger.reverse_entry(entry, reason="goodwill", actor=w.manager)
    chargebacks.reverse(cb, reason="Paid by the contractor", actor=w.board2)
    assert ledger.balance(w.lot_a.pk) == 0
    assert ChargeBack.objects.unscoped("t").count() == 1  # the record stays


def test_audit_carries_ids_only(w):
    cb = _propose(w)
    chargebacks.approve(cb, actor=w.board2)
    ev = AuditEvent.objects.get(action="chargeback.proposed")
    assert ev.metadata == {"chargeback_id": cb.pk, "lot_id": w.lot_a.pk, "amount_cents": 12500}
    text = str(AuditEvent.objects.get(action="chargeback.decided").metadata)
    assert "Alpha" not in text and "sign" not in text.lower()


def test_a_waiting_charge_back_is_a_my_item_for_another_board_member(w):
    _propose(w)
    assert chargebacks.board_items(w.board2) and not chargebacks.board_items(w.board)
    assert not chargebacks.board_items(w.manager)


# --- Pages and cross-owner access ---------------------------------------------------------------


def test_the_home_account_page_links_charge_back_a_cost(client, w):
    client.force_login(w.board)
    html = client.get(reverse("lot_ledger", args=[w.lot_a.pk])).content.decode()
    assert reverse("lot_chargeback", args=[w.lot_a.pk]) in html and "Charge back a cost" in html
    page = client.get(reverse("lot_chargeback", args=[w.lot_a.pk])).content.decode()
    assert "<h1>Charge back a cost</h1>" in page and 'data-testid="chargeback-new"' in page
    own = client.get(reverse("lot_chargeback", args=[w.board_home.pk])).content.decode()
    assert 'data-testid="chargeback-new"' not in own and 'data-testid="own-matter"' in own


def test_the_pages_propose_and_approve(client, w):
    client.force_login(w.board)
    response = client.post(
        reverse("lot_chargeback", args=[w.lot_a.pk]),
        {
            "amount": "125.00",
            "description": "Repair of the entrance sign",
            "citation_kind": "declaration",
            "citation": CITE,
        },
    )
    cb = ChargeBack.objects.unscoped("t").get()
    assert response.status_code == 302 and response.url == reverse(
        "chargeback_detail", args=[cb.pk]
    )
    assert ">Approve<" not in client.get(response.url).content.decode()
    client.force_login(w.board2)
    assert ">Approve<" in client.get(response.url).content.decode()
    client.post(response.url, {"action": "approve"})
    assert chargebacks.status(ChargeBack.objects.unscoped("t").get()) == Outcome.APPROVED


def test_owners_reach_no_charge_back_page(client, w):
    cb = _propose(w, lot=w.lot_b)
    chargebacks.approve(cb, actor=w.board2)
    client.force_login(w.owner_a)
    for url in (
        reverse("lot_chargeback", args=[w.lot_b.pk]),
        reverse("lot_chargeback", args=[w.lot_a.pk]),
        reverse("chargeback_detail", args=[cb.pk]),
        reverse("chargeback_file", args=[cb.pk, 1]),
    ):
        assert client.get(url).status_code in (403, 404), url
    assert client.post(
        reverse("chargeback_detail", args=[cb.pk]), {"action": "reverse", "reason": "x"}
    ).status_code in (403, 404)
    # The scoped queryset: owner A sees none of B's, owner B their own once approved.
    assert not ChargeBack.objects.for_user(w.owner_a).exists()
    assert list(ChargeBack.objects.for_user(w.owner_b)) == [cb]


def test_the_supporting_document_is_the_board_s_only(client, w):
    """SEC-002 (0.54.0): the manager and the auditor read a charge-back but
    never download its supporting document; a board member does; owners
    reach nothing."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from documents.attachments import attachments_for

    pdf = SimpleUploadedFile("invoice.pdf", b"%PDF-1.4\n%fictional\n", "application/pdf")
    cb = _propose(w, document=pdf)
    (doc,) = attachments_for(cb)
    url = reverse("chargeback_file", args=[cb.pk, doc.pk])
    detail = reverse("chargeback_detail", args=[cb.pk])
    auditor = make_member(roles=[Role.AUDITOR])
    for who in (w.manager, auditor):
        client.force_login(who)
        assert client.get(detail).status_code == 200
        assert url not in client.get(detail).content.decode()
        assert client.get(url).status_code == 403
    for who in (w.owner_a, w.owner_b):
        client.force_login(who)
        assert client.get(url).status_code in (403, 404)
    client.force_login(w.board2)
    assert url in client.get(detail).content.decode()
    assert client.get(url).status_code == 200


def test_an_owner_never_sees_a_proposal_on_their_own_home(w):
    _propose(w)
    assert not ChargeBack.objects.for_user(w.owner_a).exists()


def test_the_buyer_does_not_see_the_sellers_charge_back(w):
    from community import services as community
    from community.tests.factories import PersonFactory, UserFactory

    cb = _propose(w)
    chargebacks.approve(cb, actor=w.board2)
    buyer = UserFactory()
    community.transfer_lot(w.lot_a, new_owners=[PersonFactory(user=buyer)], actor=SYSTEM)
    assert not ChargeBack.objects.for_user(buyer).exists()


def test_the_second_approver_needs_the_rules_fresh_check_when_it_is_on(w, monkeypatch):
    """CodeRabbit sweep (payments): when the board turns on the fresh check
    for charge-backs, the approving board member must have checked their
    second factor recently, not only the one completing it alone."""
    from core import approval_rules

    monkeypatch.setattr(approval_rules, "fresh_on", lambda key: key == "ledger.chargeback")
    cb = _propose(w)
    stale = fresh(w.board2)
    stale.session[fresh_mfa.SESSION_KEY][0]["at"] = time.time() - 86_400
    with pytest.raises(ChargeBackError):
        chargebacks.approve(cb, actor=w.board2, request=stale)
    assert not _entries(w.lot_a)
    chargebacks.approve(cb, actor=w.board2, request=fresh(w.board2))
    assert len(_entries(w.lot_a)) == 1
