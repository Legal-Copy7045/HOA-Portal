"""The Treasurer's monthly disbursement register (G-11, owner 2026-12-12):
every payment out in a month; the Treasurer signs it (another officer as
acting Treasurer while the office is empty, or when it pays the Treasurer);
nobody signs a register that pays themselves (D65); a signature covers
exactly the payments given and is append-only; a change after signing shows;
audited; who may see the page. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Office, OfficeHolding, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from operations import register
from operations.models import (
    DisbursementRegisterSignature,
    ExpenseCategory,
    Invoice,
    InvoicePayment,
    Vendor,
)

pytestmark = pytest.mark.django_db
MONTH = "2026-10"


def _office(user, office):
    with system_access("test"):
        OfficeHolding.objects.create(
            person=user.person, office=office, start_date=datetime.date(2026, 1, 1)
        )


def _pay(w, cents, day=5, number=None):
    inv = Invoice.objects.create(
        vendor=w["vendor"],
        number=number or f"N{cents}-{day}",
        invoice_date=datetime.date(2026, 10, 1),
        amount_cents=abs(cents),
        category=w["cat"],
        entered_by=w["manager"],
        state="paid",
    )
    return InvoicePayment.objects.create(
        invoice=inv,
        paid_on=datetime.date(2026, 10, day),
        method="check",
        reference="1042",
        amount_cents=cents,
        recorded_by=w["manager"],
    )


@pytest.fixture
def w():
    out = {
        "manager": make_member(roles=[Role.MANAGER]),
        "treasurer": make_member(board=True),
        "president": make_member(board=True),
        "director": make_member(board=True),
        "owner": make_member(lots=[LotFactory()]),
        "vendor": Vendor.objects.create(name="Pond Pros (demo)"),
        "cat": ExpenseCategory.objects.create(code="5100", name="Pond maintenance"),
    }
    _office(out["treasurer"], Office.TREASURER)
    _office(out["president"], Office.PRESIDENT)
    return out


def test_the_register_lists_the_months_payments(w):
    _pay(w, 12_500)
    _pay(w, 30_000, day=20)
    _pay(w, 9_900, day=3)
    r = register.register(MONTH, actor=w["manager"])
    assert len(r["payments"]) == 3
    assert r["total_cents"] == 52_400
    assert r["signed"] is None and not r["changed_since"]


def test_the_treasurer_signs_and_it_is_audited(w):
    _pay(w, 12_500)
    sig = register.sign(MONTH, actor=w["treasurer"], note="Checked against the bank")
    assert (sig.capacity, sig.payments, sig.total_cents) == ("treasurer", 1, 12_500)
    ev = AuditEvent.objects.get(action="finance.register_signed")
    assert ev.metadata["month"] == MONTH
    with pytest.raises(register.RegisterError, match="already signed"):
        register.sign(MONTH, actor=w["treasurer"])
    with pytest.raises(AppendOnlyError):
        sig.note = "changed"
        sig.save()


def test_a_director_without_an_office_cannot_sign(w):
    _pay(w, 12_500)
    with pytest.raises(register.RegisterError, match="Only the Treasurer"):
        register.sign(MONTH, actor=w["director"])


def test_another_officer_signs_while_no_treasurer_holds_office(w, monkeypatch):
    _pay(w, 12_500)
    monkeypatch.setattr(register, "waited", lambda month, today=None: False)
    with pytest.raises(register.RegisterError):
        register.sign(MONTH, actor=w["president"])
    with system_access("test"):
        OfficeHolding.objects.filter(office=Office.TREASURER).update(
            end_date=datetime.date(2026, 6, 1)
        )
    assert register.sign(MONTH, actor=w["president"]).capacity == "acting"


@pytest.mark.parametrize("who", ["manager", "owner"])
def test_only_the_board_signs(w, who):
    _pay(w, 12_500)
    with pytest.raises(PermissionDenied):
        register.sign(MONTH, actor=w[who])


def test_owners_do_not_see_the_register(w):
    with pytest.raises(PermissionDenied):
        register.register(MONTH, actor=w["owner"])


def test_a_payment_after_signing_shows_the_register_changed(w):
    _pay(w, 12_500)
    register.sign(MONTH, actor=w["treasurer"])
    _pay(w, -12_500, day=28, number="R1")  # a reversal
    r = register.register(MONTH, actor=w["manager"])
    assert r["changed_since"] and r["signed"] is None
    register.sign(MONTH, actor=w["treasurer"])
    assert DisbursementRegisterSignature.objects.filter(month=MONTH).count() == 2


def test_the_signature_covers_only_the_list_the_page_showed(w):
    _pay(w, 12_500)
    shown = register.register(MONTH, actor=w["treasurer"])["digest"]
    _pay(w, 90_000, day=9)
    with pytest.raises(register.RegisterError, match="changed while this page was open"):
        register.sign(MONTH, actor=w["treasurer"], shown=shown)
    assert not DisbursementRegisterSignature.objects.exists()
    now = register.register(MONTH, actor=w["treasurer"])["digest"]
    assert register.sign(MONTH, actor=w["treasurer"], shown=now).payments == 2


def test_an_empty_month_is_not_signed(w):
    with pytest.raises(register.RegisterError, match="nothing to sign"):
        register.sign(MONTH, actor=w["treasurer"])


def test_nobody_signs_a_register_that_pays_themselves(w, monkeypatch):
    _pay(w, 12_500)
    monkeypatch.setattr(register, "_pays_signer", lambda rows, user: user.pk == w["treasurer"].pk)
    with pytest.raises(register.RegisterError, match="payment to you"):
        register.sign(MONTH, actor=w["treasurer"])
    # Another officer signs it as acting Treasurer.
    assert register.sign(MONTH, actor=w["president"]).capacity == "acting"


def test_an_acting_treasurer_paid_in_the_month_does_not_sign_it(w, monkeypatch):
    """0.103.0 review BUG-002: the refusal held only for the Treasurer."""
    _pay(w, 12_500)
    paid = {w["treasurer"].pk, w["president"].pk}
    monkeypatch.setattr(register, "_pays_signer", lambda rows, user: user.pk in paid)
    with pytest.raises(register.RegisterError, match="payment to you"):
        register.sign(MONTH, actor=w["president"])
    assert not DisbursementRegisterSignature.objects.filter(month=MONTH).exists()


def test_the_page(client, w):
    _pay(w, 12_500)
    url = reverse("treasurer_register") + f"?month={MONTH}"
    client.force_login(w["owner"])
    assert client.get(url).status_code == 403
    client.force_login(w["manager"])
    page = client.get(url)
    assert page.status_code == 200
    assert b'data-testid="register-table"' in page.content
    assert b'data-testid="register-sign"' not in page.content
    client.force_login(w["treasurer"])
    assert b'data-testid="register-sign"' in client.get(url).content
    client.post(reverse("treasurer_register"), {"month": MONTH})  # says not what it showed
    assert not DisbursementRegisterSignature.objects.filter(month=MONTH).exists()
    shown = register.register(MONTH, actor=w["treasurer"])["digest"]
    assert f'name="shown" value="{shown}"' in client.get(url).content.decode()
    posted = client.post(reverse("treasurer_register"), {"month": MONTH, "shown": shown})
    assert posted.status_code == 302
    assert DisbursementRegisterSignature.objects.filter(month=MONTH).exists()
    assert client.get(reverse("treasurer_register") + "?month=bad").status_code == 404


# --- 0.103 review SEC-003 (0.104.0) -------------------------------------------------------


def test_another_officer_signs_once_the_register_has_waited(w):
    """Two people can always sign: once the month has been over longer than
    the board's fallback days, another officer signs as acting Treasurer; a
    director holding no office still cannot."""
    import time_machine

    with time_machine.travel(datetime.datetime(2026, 10, 5, 12), tick=False):
        _pay(w, 12_500)  # recorded soon after the month ended
    _start, end = register.month_bounds(MONTH)
    days = register._fallback_days()
    assert not register.waited(MONTH, today=end + datetime.timedelta(days=days))
    assert register.waited(MONTH, today=end + datetime.timedelta(days=days + 1))
    with pytest.raises(register.RegisterError, match="Only the Treasurer"):
        register.sign(MONTH, actor=w["director"])
    assert register.sign(MONTH, actor=w["president"]).capacity == "acting"


def test_register_signing_is_counted_by_coverage_and_shown_on_board_permissions(w):
    """SEC-003: the office rule is on the Board permissions page (locked, with
    its words) and coverage counts the officers only, never a director
    holding no office."""
    from core import board_matrix, policy

    assert "register.sign" in board_matrix.LOCKED
    assert "register.sign" not in board_matrix.narrowable()
    able = policy.people_able_to("register.sign")
    assert w["treasurer"].person.pk in able and w["president"].person.pk in able
    assert w["director"].person.pk not in able


def test_a_late_payment_gives_the_treasurer_the_whole_wait_again(w):
    """0.104.0 review BUG-004: the wait runs from the newest payment recorded
    in the month, not only from the month's end."""
    import time_machine

    _start, end = register.month_bounds(MONTH)
    days = register._fallback_days()
    later = end + datetime.timedelta(days=days + 30)
    with time_machine.travel(datetime.datetime.combine(later, datetime.time(12)), tick=False):
        _pay(w, 12_500)  # recorded today, dated in the month
        assert not register.waited(MONTH)
        with pytest.raises(register.RegisterError, match="Only the Treasurer"):
            register.sign(MONTH, actor=w["president"])
    assert register.waited(MONTH, today=later + datetime.timedelta(days=days + 1))


def test_the_register_lists_top_ups_and_refunds(w, client, monkeypatch):
    """D-SERVICE-TOPUPS: money to a prepaid service has no invoice, and still is on it."""
    from types import SimpleNamespace

    from operations import service_topups

    _pay(w, 12_500)
    before = register.register(MONTH, actor=w["manager"])["digest"]
    register.sign(MONTH, actor=w["treasurer"])

    def row(pk, cents, refund=False):
        return SimpleNamespace(
            pk=pk,
            cents=cents,
            refund=refund,
            at=timezone.now(),
            entry=SimpleNamespace(posted_on=datetime.date(2026, 10, 7)),
            rule=SimpleNamespace(service="twilio", category=w["cat"]),
        )

    monkeypatch.setattr(
        service_topups, "booked", lambda start, end: [row(1, 2_000), row(2, 500, refund=True)]
    )
    r = register.register(MONTH, actor=w["manager"])
    assert (r["count"], r["total_cents"]) == (3, 14_000)
    assert r["changed_since"] and r["digest"] != before
    client.force_login(w["treasurer"])
    page = client.get(reverse("treasurer_register") + f"?month={MONTH}").content.decode()
    assert "Twilio" in page and "Top-up, no invoice" in page and "Money back, no invoice" in page
    sig = register.sign(MONTH, actor=w["treasurer"], shown=r["digest"])
    assert (sig.payments, sig.total_cents) == (3, 14_000)
