"""Financial anomaly checks (D106): each rule, once per thing found, the
decision as a new record (board only, never about one's own action or home),
the manager and auditor see but never decide, owners see nothing, the email
summary, My items and the Finance overview."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger import anomalies
from ledger import services as ledger
from ledger.models import (
    AnomalyDecision,
    AnomalyFinding,
    BankBalance,
    BankConnection,
    BankTransaction,
)
from operations import services as ops
from operations.demo_files import attach_sample_invoice
from operations.models import BoardTask, ExpenseCategory, InvoiceApproval, InvoicePayment

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """These tests describe the High security level's rules (D111): built
    before the level existed, they keep its two-person and 5-minute rules."""


TODAY = timezone.localdate()
D = datetime.timedelta


@pytest.fixture
def w():
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    board2 = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    lot = LotFactory(street_address="2 Bravo Way")
    owner = make_member(lots=[lot])
    cat = ExpenseCategory.objects.create(code="5100", name="Grounds")
    vendor = ops.save_vendor(name="Pond Pros", address="1 Water Ln", actor=manager)
    return {
        "board": board,
        "board2": board2,
        "manager": manager,
        "auditor": auditor,
        "owner": owner,
        "lot": lot,
        "cat": cat,
        "vendor": vendor,
    }


def _invoice(w, number, cents, *, days_ago=3, approve=True):
    inv = ops.create_invoice(
        vendor=w["vendor"],
        number=number,
        invoice_date=TODAY - D(days=days_ago),
        amount_cents=cents,
        category=w["cat"],
        actor=w["manager"],
    )
    attach_sample_invoice(inv, w["manager"])
    if approve:
        ops.INVOICE.apply(inv, "submit", actor=w["manager"])
        ops.approve(inv, actor=w["board2"])
        if cents >= 50000:
            ops.approve(inv, actor=w["board"])
        inv.refresh_from_db()
    return inv


def _rules(found):
    return {f.rule for f in found}


def _by(found, rule):
    return [f for f in found if f.rule == rule]


def test_fuzzy_duplicate_invoice_numbers(w):
    _invoice(w, "INV-1042", 12345, approve=False)
    _invoice(w, "inv 01042", 9999, approve=False)  # same number, other spelling
    _invoice(w, "INV-1043", 7000, approve=False)  # one character apart from 1042
    found = _by(anomalies.detect(), "duplicate_invoice")
    keys = {f.key for f in found}
    assert len(found) == 3, [f.title for f in found]  # 1042~01042, 1042~1043, 01042~1043
    assert all(k.startswith("dup:") for k in keys)
    assert anomalies._norm_number("INV-0042") == anomalies._norm_number("42")


@pytest.mark.parametrize(
    "written", ["Invoice 1042", "INVOICE #1042", "Invoice No. 1042", "Inv-1042", "No. 1042", "1042"]
)
def test_invoice_number_words_are_dropped_longest_first(written):
    # BUG-008: "invoice" was read as "inv" + "oice1042".
    assert anomalies._norm_number(written) == "1042"


def test_the_same_number_written_two_ways_is_flagged(w):
    _invoice(w, "Invoice 1042", 12345, approve=False)
    _invoice(w, "1042", 9999, approve=False)
    assert len(_by(anomalies.detect(), "duplicate_invoice")) == 1


@pytest.mark.parametrize("cents", [8000, 9500])
def test_a_vendors_next_monthly_bill_is_not_a_duplicate(w, cents):
    """#655 point 7: 1041, then 1042 a month later, whatever the amounts."""
    _invoice(w, "1041", 8000, days_ago=33, approve=False)
    _invoice(w, "1042", cents, approve=False)
    assert not _by(anomalies.detect(), "duplicate_invoice")


@pytest.mark.parametrize("again, days", [("1047", 8), ("1041-A", 8), ("01041", 60)])
def test_a_retyped_invoice_number_is_still_flagged(w, again, days):
    _invoice(w, "1041", 8000, days_ago=days, approve=False)
    _invoice(w, again, 8000, approve=False)
    (found,) = _by(anomalies.detect(), "duplicate_invoice")
    assert found.severity == "danger" and "match" in found.explanation


def test_the_next_expense_claims_bill_is_not_a_duplicate(w, monkeypatch):
    """Claims' bills are numbered by the portal, one after the other (D-PAGES-0242)."""
    a = _invoice(w, "Reimbursement claim #12", 4000, days_ago=9, approve=False)
    b = _invoice(w, "Reimbursement claim #13", 7000, approve=False)
    assert len(_by(anomalies.detect(), "duplicate_invoice")) == 1  # typed by a person
    monkeypatch.setattr(anomalies, "_own_claims", lambda: {a.pk, b.pk})
    assert not _by(anomalies.detect(), "duplicate_invoice")
    _invoice(w, "Reimbursement claim #1", 100, approve=False)  # one of them isn't a claim's
    assert len(_by(anomalies.detect(), "duplicate_invoice")) == 2


def test_an_agreed_opening_credit_is_not_a_large_credit(w):
    """#655 point 8: paid ahead before the portal, loaded with a second member's yes. A
    credit a person typed with the same reference still counts."""
    for actor in (SYSTEM, w["board2"]):
        ledger.post_credit(
            lot=w["lot"],
            amount_cents=480_00,
            description="Balance carried over",
            actor=actor,
            reference="opening:7",
        )
    ledger.post_credit(lot=w["lot"], amount_cents=480_00, description="Goodwill", actor=SYSTEM)
    assert len(_by(anomalies.detect(), "owner_credit")) == 2


def test_the_same_bill_under_a_look_alike_second_vendor_is_flagged(w):
    """Adversarial simulation 0.60.0: one bill entered again under a second
    vendor record (same number and amount) is listed; another vendor's own
    invoice with the same number but a different amount is not."""
    first = _invoice(w, "LK-20931", 7315, days_ago=40, approve=False)
    twin = ops.save_vendor(name="Pond Pros, LLC", address="PO Box 17", actor=w["manager"])
    w2 = {**w, "vendor": twin}
    second = _invoice(w2, "lk 20931", 7315, approve=False)
    third = ops.save_vendor(name="Other Co", address="2 Road", actor=w["manager"])
    _invoice({**w, "vendor": third}, "LK-20931", 7316, approve=False)
    found = [f for f in _by(anomalies.detect(), "duplicate_invoice") if "dupvendor" in f.key]
    assert len(found) == 1, [f.title for f in found]
    assert found[0].key == f"dupvendor:{first.pk}:{second.pk}"
    assert found[0].severity == "danger" and "Pond Pros, LLC" in found[0].title
    # Run and stored once, like every finding.
    anomalies.run(actor=SYSTEM)
    anomalies.run(actor=SYSTEM)
    assert AnomalyFinding.objects.unscoped("test").filter(key=found[0].key).count() == 1


def test_same_amount_within_the_window_only(w):
    _invoice(w, "A-1", 31415, days_ago=2, approve=False)
    _invoice(w, "B-77", 31415, days_ago=10, approve=False)
    _invoice(w, "C-900", 31415, days_ago=40, approve=False)
    found = _by(anomalies.detect(), "duplicate_invoice")
    assert len(found) == 1 and "same amount" in found[0].explanation
    community.set_rule(key="anomaly.duplicate_window_days", value="60", citation="t", actor=SYSTEM)
    assert len(_by(anomalies.detect(), "duplicate_invoice")) == 3


def test_payment_soon_after_a_payee_change(w):
    inv = _invoice(w, "P-1", 20000)
    ops.save_vendor(vendor=w["vendor"], name="Pond Pros", address="9 Other St", actor=w["manager"])
    ev = AuditEvent.objects.filter(action="vendor.saved").order_by("-id").first()
    assert ev.metadata == {"payee_changed": True}
    ops.save_vendor(
        vendor=w["vendor"], name="Pond Pros", address="9 Other St", notes="x", actor=w["manager"]
    )
    assert AuditEvent.objects.filter(action="vendor.saved").order_by("-id").first().metadata == {
        "payee_changed": False
    }
    ops.record_payment(inv, paid_on=TODAY, method="check", amount_cents=20000, actor=w["board2"])
    f = _by(anomalies.detect(), "payee_changed")
    assert len(f) == 1 and f[0].severity == "danger"
    assert f[0].subject_id == w["manager"].pk and f[0].other_id == w["board2"].pk


def test_large_payment_against_history(w):
    for i, cents in enumerate((10000, 11000, 12000)):
        inv = _invoice(w, f"H-{i}", cents, days_ago=60 - i)
        ops.record_payment(
            inv, paid_on=TODAY - D(days=50), method="check", amount_cents=cents, actor=w["board2"]
        )
    InvoicePayment.objects.update  # noqa: B018 (append-only; history dates come from created_at)
    big = _invoice(w, "H-9", 90000)
    ops.record_payment(big, paid_on=TODAY, method="check", amount_cents=90000, actor=w["board2"])
    found = _by(anomalies.detect(), "large_payment")
    assert [f.key for f in found] == [f"bigvendor:{big.payments.get().pk}"]
    assert "median ($110.00)" in found[0].explanation


def test_round_amount_and_just_under_the_limit(w):
    _invoice(w, "R-1", 200000, approve=False)
    _invoice(w, "U-1", 49000, approve=False)  # limit $500, 5%: $475 to $499.99
    _invoice(w, "U-2", 40000, approve=False)
    found = anomalies.detect()
    assert [f.title for f in _by(found, "round_amount")] == [
        "Invoice R-1 from Pond Pros is a round $2,000.00"
    ]
    assert [f.key.split(":")[0] for f in _by(found, "just_under_limit")] == ["under"]


def test_large_owner_credit(w):
    ledger.post_credit(lot=w["lot"], amount_cents=30000, description="Goodwill", actor=w["board"])
    ledger.post_credit(lot=w["lot"], amount_cents=1000, description="Small", actor=w["board"])
    found = _by(anomalies.detect(), "owner_credit")
    assert len(found) == 1 and found[0].lot_id == w["lot"].pk


def _credit_at(w, when, actor, cents=24900):
    import time_machine

    with time_machine.travel(when, tick=False):
        return ledger.post_credit(
            lot=w["lot"], amount_cents=cents, description="Goodwill", actor=actor
        )


def _noon(days_ago):
    day = TODAY - D(days=days_ago)
    return timezone.make_aware(datetime.datetime(day.year, day.month, day.day, 12))


def _staff_since(days_ago):
    """Three board members whose seats began ``days_ago`` (a seat starts the
    day it is given). Board members post credits alone; the manager's are
    proposals a board member approves (D146 addendum B)."""
    import time_machine

    with time_machine.travel(_noon(days_ago), tick=False):
        return (
            make_member(board=True),
            make_member(board=True),
            make_member(board=True),
        )


def test_one_small_credit_is_not_flagged(w):
    _credit_at(w, _noon(1), w["board2"])
    assert not _by(anomalies.detect(), "owner_credit")


def test_credits_split_under_the_floor_by_one_person_are_flagged(w):
    # Three $249 credits on one home in a day by one board member: $747, each under the $250
    # floor (the adversarial simulation's "large credit split into small ones").
    entries = [_credit_at(w, _noon(1) + D(minutes=i), w["board2"]) for i in range(3)]
    found = _by(anomalies.detect(), "owner_credit")
    assert len(found) == 1, [f.title for f in found]
    f = found[0]
    assert f.key == f"creditsplit:{w['board2'].pk}:{w['lot'].pk}:{entries[0].pk}"
    assert f.amount_cents == 74700 and f.lot_id == w["lot"].pk
    assert f.subject_id == w["board2"].pk and f.target.pk == entries[-1].pk
    assert f.explanation.count("$249.00") == 3 and "within 7 days" in f.explanation
    # Recorded once; the audit event carries counts only.
    anomalies.run()
    anomalies.run()
    assert AnomalyFinding.objects.unscoped("t").filter(key=f.key).count() == 1
    assert set(AuditEvent.objects.filter(action="anomaly.run").first().metadata) == {
        "found",
        "rules",
    }


def test_split_credits_by_different_people_over_a_month_are_not_flagged(w):
    # The window counts one person's credits on one home: three people a week or more apart
    # are neither one person nor within 7 days.
    manager, board_a, board_b = _staff_since(31)
    for days_ago, actor in ((29, manager), (19, board_a), (9, board_b)):
        _credit_at(w, _noon(days_ago), actor)
    assert not _by(anomalies.detect(), "owner_credit")


def test_split_credits_by_one_person_spread_beyond_the_window(w):
    manager = _staff_since(31)[0]
    for days_ago in (20, 12, 4):
        _credit_at(w, _noon(days_ago), manager)
    assert not _by(anomalies.detect(), "owner_credit")
    community.set_rule(key="anomaly.split_window_days", value="30", citation="t", actor=SYSTEM)
    assert len(_by(anomalies.detect(), "owner_credit")) == 1


def test_split_credits_by_different_people_the_same_day_are_not_one_finding(w):
    # Keyed per (person, home): two people's parts are two people's decisions, not one split.
    _credit_at(w, _noon(1), w["board"])
    _credit_at(w, _noon(1) + D(minutes=1), w["board2"])
    assert not _by(anomalies.detect(), "owner_credit")


def test_the_adversarial_split_credit_attempt_is_detected(w):
    # The simulation's own attempt (regression/simulation/scenario/adversarial.py), run here.
    from types import SimpleNamespace

    from regression.simulation.scenario import adversarial

    ctx = SimpleNamespace(
        lot_a=w["lot"], manager=w["manager"], board=[w["board2"]], need=lambda *_a: None
    )
    assert adversarial._split_credit(ctx) == "detected: Large owner credit or refund"
    # The manager's split credits are refused outright: each is a proposal (D146 addendum B).
    assert adversarial._manager_credit_alone(ctx).startswith("refused")


def test_invoices_split_under_the_approval_limit(w):
    # Limit $500 (two approvals at or above): $300 + $260 from one vendor in a week.
    a = _invoice(w, "SP-1", 30000, approve=False)
    b = _invoice(w, "SP-2", 26000, approve=False)
    found = _by(anomalies.detect(), "split_invoice")
    assert len(found) == 1
    assert found[0].key == f"splitinv:{w['vendor'].pk}:{a.pk}" and found[0].target.pk == b.pk
    assert found[0].amount_cents == 56000 and "SP-1" in found[0].explanation
    assert not _by(anomalies.detect(), "just_under_limit")  # neither part is just under


def test_small_invoices_under_the_limit_together_are_not_flagged(w):
    _invoice(w, "SM-1", 10000, approve=False)
    _invoice(w, "SM-2", 12000, approve=False)
    _invoice(w, "BIG-1", 90000, approve=False)  # needs two approvals itself: not a part
    assert not _by(anomalies.detect(), "split_invoice")


def test_bank_balance_moving_without_lines(w):
    conn = BankConnection.objects.create(provider="file", display_name="Op", created_by=w["board"])
    BankBalance.objects.create(
        connection=conn, as_of=TODAY - D(days=10), balance_cents=100000, source="entered"
    )
    BankTransaction.objects.create(
        connection=conn,
        bank_id="a",
        posted_on=TODAY - D(days=5),
        amount_cents=-2500,
        description="FEE",
        source="csv",
    )
    BankBalance.objects.create(
        connection=conn, as_of=TODAY - D(days=1), balance_cents=90000, source="entered"
    )
    f = _by(anomalies.detect(), "bank_balance")
    assert len(f) == 1 and f[0].amount_cents == -7500


def _hours(start, end):
    community.set_rule(
        key="anomaly.business_hours_start", value=str(start), citation="t", actor=SYSTEM
    )
    community.set_rule(key="anomaly.business_hours_end", value=str(end), citation="t", actor=SYSTEM)


def test_off_hours(w):
    inv = _invoice(w, "O-1", 10000)
    ops.record_payment(inv, paid_on=TODAY, method="check", amount_cents=10000, actor=w["board2"])
    hour = timezone.localtime(InvoicePayment.objects.get().created_at).hour
    # Business hours that leave out the hour it was recorded in: flagged.
    _hours(*((hour + 1, 24) if hour < 23 else (0, 23)))
    assert any(f.rule == "off_hours" and "Vendor payment" in f.title for f in anomalies.detect())
    _hours(0, 24)
    assert not [f for f in anomalies.detect() if f.rule == "off_hours"]


def test_unusual_actor(w):
    for i in range(3):
        inv = _invoice(w, f"N-{i}", 1000 + i)
        ops.record_payment(
            inv, paid_on=TODAY, method="check", amount_cents=1000 + i, actor=w["board2"]
        )
    inv = _invoice(w, "N-9", 1500)
    ops.record_payment(inv, paid_on=TODAY, method="check", amount_cents=1500, actor=w["manager"])
    f = _by(anomalies.detect(), "unusual_actor")
    assert [x.subject_id for x in f] == [w["manager"].pk]


def test_approval_by_the_person_who_set_up_the_vendor(w):
    vendor = ops.save_vendor(name="Snow Co", actor=w["board"])
    inv = ops.create_invoice(
        vendor=vendor,
        number="S1",
        invoice_date=TODAY,
        amount_cents=10000,
        category=w["cat"],
        actor=w["manager"],
    )
    attach_sample_invoice(inv, w["manager"])
    ops.INVOICE.apply(inv, "submit", actor=w["manager"])
    ops.approve(inv, actor=w["board"])
    f = _by(anomalies.detect(), "self_approved_vendor")
    assert len(f) == 1 and f[0].subject_id == w["board"].pk


def test_reversal_cluster(w):
    for i in range(3):
        e = ledger.post_charge(
            lot=w["lot"],
            kind="other_charge",
            amount_cents=1000 + i,
            description="Fee",
            actor=SYSTEM,
        )
        ledger.reverse_entry(e, reason="posted in error", actor=w["board"])
    f = _by(anomalies.detect(), "reversal_cluster")
    assert len(f) == 1 and f[0].subject_id == w["board"].pk


def test_check_number_gap():
    from operations.models import VendorCheck

    with mock.patch.object(anomalies, "_check_gaps", wraps=anomalies._check_gaps):
        assert VendorCheck.objects.count() == 0
    # Two recorded numbers with three missing between them.
    found = []
    with mock.patch("operations.models.VendorCheck.objects") as vc:
        vc.values_list.return_value = [("1001", TODAY), ("1005", TODAY)]
        found = anomalies._check_gaps(TODAY - D(days=5))
    assert [f.title for f in found] == ["Check numbers 1002 to 1004 are not recorded"]


def test_negative_fund(w, monkeypatch):
    from ledger.books import close

    monkeypatch.setattr(close, "books_in_use", lambda: True)
    monkeypatch.setattr(
        close, "fund_positions", lambda d: {"reserve": {"cash": -500, "balance": -500}}
    )
    f = anomalies._negative_funds(TODAY)
    assert f[0].rule == "negative_fund" and f[0].amount_cents == -500


def test_run_records_once_audits_and_emails(w, django_capture_on_commit_callbacks):
    _invoice(w, "INV-7", 5000, approve=False)
    _invoice(w, "INV-07", 5000, approve=False)
    with django_capture_on_commit_callbacks(execute=True):
        run1 = anomalies.run()
    assert run1.found >= 1
    with django_capture_on_commit_callbacks(execute=True):
        run2 = anomalies.run()
    assert run2.found == 0  # nothing recorded twice
    assert AnomalyFinding.objects.unscoped("t").filter(rule="duplicate_invoice").count() == 1
    assert len([m for m in mail.outbox if "Financial checks" in m.subject]) >= 1
    assert all(
        m.subject.startswith("[Board]") for m in mail.outbox if "Financial checks" in m.subject
    )
    ev = AuditEvent.objects.filter(action="anomaly.run").first()
    assert set(ev.metadata) == {"found", "rules"}


def _finding(w, **kw):
    _invoice(w, "INV-11", 5000, approve=False)
    _invoice(w, "INV-011", 5000, approve=False)
    anomalies.run()
    return AnomalyFinding.objects.unscoped("t").get(rule="duplicate_invoice")


def test_board_dismisses_with_a_reason_as_a_new_record(w):
    f = _finding(w)
    with pytest.raises(anomalies.AnomalyError, match="reason"):
        anomalies.decide(f, outcome="dismissed", reason=" ", actor=w["board"])
    d = anomalies.decide(
        f, outcome="dismissed", reason="Vendor re-sent the same bill", actor=w["board"]
    )
    assert AnomalyDecision.objects.get() == d
    with pytest.raises(anomalies.AnomalyError, match="already"):
        anomalies.decide(f, outcome="task", reason="again", actor=w["board2"])
    with pytest.raises(AppendOnlyError):
        AnomalyFinding.objects.unscoped("t").filter(pk=f.pk).update(title="x")
    with pytest.raises(AppendOnlyError):
        d.delete()
    assert (
        AuditEvent.objects.filter(action="anomaly.decided").get().metadata["outcome"] == "dismissed"
    )


def test_opening_a_task(w):
    f = _finding(w)
    d = anomalies.decide(f, outcome="task", reason="Ask the vendor", actor=w["board"])
    assert d.task and BoardTask.objects.unscoped("test").get().title.startswith("Look into:")


def test_manager_and_auditor_see_but_never_decide(client, w):
    from django.core.exceptions import PermissionDenied

    f = _finding(w)
    for who in ("manager", "auditor"):
        with pytest.raises(PermissionDenied):
            anomalies.decide(f, outcome="dismissed", reason="no", actor=w[who])
        client.force_login(w[who])
        assert client.get(reverse("anomalies")).status_code == 200
        page = client.get(reverse("anomaly_detail", args=[f.pk])).content.decode()
        assert f.title in page and "Dismiss" not in page
        r = client.post(
            reverse("anomaly_detail", args=[f.pk]), {"outcome": "dismissed", "reason": "x"}
        )
        assert r.status_code in (302, 403)
    assert not AnomalyDecision.objects.exists()


def test_nobody_decides_a_finding_about_their_own_action(w):
    # Entered by the manager; a board member approves... make one about board2.
    ledger.post_credit(lot=w["lot"], amount_cents=40000, description="Big", actor=w["board2"])
    anomalies.run()
    f = AnomalyFinding.objects.unscoped("t").get(rule="owner_credit")
    with pytest.raises(anomalies.AnomalyError, match="own action"):
        anomalies.decide(f, outcome="dismissed", reason="mine", actor=w["board2"])
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()
    anomalies.decide(f, outcome="dismissed", reason="Agreed settlement", actor=w["board"])


def test_a_finding_about_ones_own_home_is_refused(w):
    own_lot = w["board"].person_set.first() if hasattr(w["board"], "person_set") else None
    del own_lot
    from community.models import Lot

    lot = Lot.objects.unscoped("t").get(street_address="1 Alpha Way")
    ledger.post_credit(lot=lot, amount_cents=40000, description="Big", actor=w["board2"])
    anomalies.run()
    f = AnomalyFinding.objects.unscoped("t").get(rule="owner_credit", lot=lot)
    with pytest.raises(anomalies.AnomalyError):
        anomalies.decide(f, outcome="dismissed", reason="mine", actor=w["board"])


def test_owners_see_nothing(client, w):
    f = _finding(w)
    client.force_login(w["owner"])
    assert client.get(reverse("anomalies")).status_code == 403
    assert client.get(reverse("anomaly_detail", args=[f.pk])).status_code == 403
    assert AnomalyFinding.objects.for_user(w["owner"]).count() == 0


def test_my_items_and_finance_overview(client, w):
    f = _finding(w)
    from core.my_items import items_for

    titles = [i.title for i in items_for(w["board2"])]
    assert f"Review: {f.title}" in titles
    assert not [t for t in (i.title for i in items_for(w["manager"])) if t.startswith("Review:")]
    client.force_login(w["board2"])
    page = client.get(reverse("finance_overview")).content.decode()
    assert "Anomaly checks" in page and "1 open finding to review." in page
    anomalies.decide(f, outcome="dismissed", reason="ok", actor=w["board2"])
    assert f"Review: {f.title}" not in [i.title for i in items_for(w["board2"])]


def test_feature_off_hides_and_stops(client, w):
    from core import features

    features.set_feature("anomaly_checks", False, actor=SYSTEM)
    assert anomalies.run() is None
    client.force_login(w["board"])
    assert client.get(reverse("anomalies")).status_code == 404


def test_run_now_button_and_daily_task(client, w):
    from ledger.tasks import anomaly_checks

    _invoice(w, "INV-21", 5000, approve=False)
    _invoice(w, "INV-021", 5000, approve=False)
    assert anomaly_checks(timestamp=0) >= 1
    client.force_login(w["owner"])
    assert client.post(reverse("anomalies")).status_code == 403
    client.force_login(w["manager"])
    assert client.post(reverse("anomalies")).status_code == 302
    assert InvoiceApproval.objects.count() == 0


def test_simulation_invariant_reads_the_injected_duplicate(w):
    """The 18-month simulation's daily invariant (D106): the duplicate the
    scenario enters is flagged once the checks have run after it."""
    from regression.simulation import invariants

    _invoice(w, "SIM-55", 4321, approve=False)
    dup = _invoice(w, "SIM-55A", 4321, approve=False)
    yesterday = TODAY - D(days=1)
    assert invariants.anomaly_checks(TODAY, None) == []
    assert invariants.anomaly_checks(TODAY, (dup.pk, yesterday)) == []  # no run yet: not judged
    from ledger.models import AnomalyRun

    AnomalyRun.objects.create(found=0)
    assert invariants.anomaly_checks(TODAY, (dup.pk, yesterday)) == [
        f"duplicate invoice #{dup.pk} was not flagged"
    ]
    anomalies.run()
    assert invariants.anomaly_checks(TODAY, (dup.pk, yesterday)) == []


# --- Walkthrough 0.53.0 (WT-021): grouped, folded, filtered ---------------------------------


def _many(rule, n, *, run=None):
    run = run or anomalies.AnomalyRun.objects.create(found=n)
    return [
        AnomalyFinding.objects.create(
            run=run, rule=rule, key=f"{rule}:{i}", title=f"{rule} item {i:02d}", explanation="x"
        )
        for i in range(n)
    ]


def _groups(page):
    import re

    return re.findall(r'data-testid="anomaly-group" data-rule="([a-z_]+)"( open)?', page)


def test_page_groups_by_kind_with_counts_and_folds_decided_groups(client, w):
    many = _many("round_amount", 13)
    decided = _many("check_gap", 2)
    for f in decided:
        anomalies.decide(f, outcome="dismissed", reason="Voided checks", actor=w["board"])
    client.force_login(w["board2"])
    page = client.get(reverse("anomalies")).content.decode()
    # Open view: only the group with open findings, open, first 10 and "Show all 13".
    assert _groups(page) == [("round_amount", " open")]
    assert page.count('data-testid="anomaly-show-all"') == 1 and "Show all 13" in page
    shown = [f for f in many if f.title in page]
    assert len(shown) == 10
    page = client.get(reverse("anomalies") + "?show=all").content.decode()
    assert _groups(page) == [("round_amount", " open"), ("check_gap", "")]
    assert "Dismissed with a reason" in page
    page = client.get(reverse("anomalies") + "?show=dismissed").content.decode()
    assert _groups(page) == [("check_gap", "")]
    assert not [f for f in many if f.title in page]


def test_kind_filter_shows_every_finding_of_that_kind(client, w):
    many = _many("round_amount", 13)
    other = _many("off_hours", 1)
    client.force_login(w["manager"])
    page = client.get(reverse("anomalies") + "?kind=round_amount").content.decode()
    assert all(f.title in page for f in many) and other[0].title not in page
    assert 'data-testid="anomaly-show-all"' not in page
    # Unknown values fall back to the default view rather than an error.
    page = client.get(reverse("anomalies") + "?kind=nope&show=nope").content.decode()
    assert _groups(page) == [("round_amount", " open"), ("off_hours", " open")]


def test_nothing_previously_listed_disappears(client, w):
    """Every finding the old flat list showed (up to 200) is on the page or one
    "Show all" link away."""
    found = _many("round_amount", 12) + _many("large_payment", 3)
    client.force_login(w["auditor"])
    page = client.get(reverse("anomalies") + "?show=all").content.decode()
    missing = [f for f in found if f.title not in page]
    assert len(missing) == 2
    page = client.get(reverse("anomalies") + "?show=all&kind=round_amount").content.decode()
    assert all(f.title in page for f in missing)


def test_grouped_page_access_is_unchanged(client, w):
    _many("round_amount", 2)
    for who, code in (("board", 200), ("manager", 200), ("auditor", 200), ("owner", 403)):
        client.force_login(w[who])
        assert client.get(reverse("anomalies") + "?kind=round_amount").status_code == code


# --- Adversarial simulation, 0.60.0: a refund check made out to someone else ------------------


def test_a_refund_check_made_out_to_someone_else_is_flagged(w):
    from community.models import Account
    from ledger import disbursements

    account = Account.objects.unscoped("test").get(lot=w["lot"], closed_on__isnull=True)
    ledger.post_credit(lot=w["lot"], amount_cents=6_000, description="Overpaid", actor=w["board2"])
    plain = disbursements.propose_refund(account=account, amount_cents=2_000, actor=w["manager"])
    odd = disbursements.propose_refund(
        account=account,
        amount_cents=2_500,
        payee_name="Someone Else Entirely",
        forwarding_address="12 Quiet Lane, Elsewhere PA 17000",
        actor=w["manager"],
    )
    found = [f for f in anomalies.detect() if f.key.startswith("refundpayee:")]
    assert [f.target.pk for f in found] == [odd.pk], [f.title for f in found]
    f = found[0]
    assert f.rule == "payee_changed" and f.severity == "danger"
    assert "Someone Else Entirely" in f.explanation and f.lot_id == w["lot"].pk
    assert plain.pk != odd.pk
    # Stored once; the home's owner on the board would not decide it (own matter).
    anomalies.run(actor=SYSTEM)
    finding = AnomalyFinding.objects.unscoped("test").get(key=f.key)
    assert finding.lot_id == w["lot"].pk


# --- Adversarial simulation, 0.60.0: a new vendor paid with no W-9 on file --------------------


def test_a_new_vendor_approved_without_a_w9_is_flagged_until_the_w9_is_on_file(w):
    inv = _invoice(w, "NV-1", 2_345)  # Pond Pros: added today by the manager, no W-9
    found = _by(anomalies.detect(), "new_vendor_no_w9")
    assert [f.key for f in found] == [f"now9:{inv.pk}"]
    f = found[0]
    assert f.severity == "warning" and f.lot_id is None
    assert f.subject_id == w["manager"].pk and "no W-9" in f.title
    assert anomalies.RULE_LABELS["new_vendor_no_w9"] == "New vendor paid with no W-9 on file"
    # Not yet approved: nothing to flag.
    _invoice(w, "NV-2", 1_111, approve=False)
    assert len(_by(anomalies.detect(), "new_vendor_no_w9")) == 1
    # The W-9 on file: no finding.
    ops.save_vendor(vendor=w["vendor"], name="Pond Pros", w9_on_file=True, actor=w["board2"])
    assert _by(anomalies.detect(), "new_vendor_no_w9") == []


def test_a_vendor_approved_for_work_without_a_w9_is_not_flagged(w):
    from operations.models import (
        OnboardingRound,
        ProfileStatus,
        RoundMode,
        RoundStatus,
        VendorProfile,
        VendorType,
    )

    _invoice(w, "NV-3", 2_345)
    profile = VendorProfile.objects.create(
        vendor=w["vendor"], status=ProfileStatus.INVITED, vendor_type=VendorType.ONLINE
    )
    # Until the board approves that kind of work, it still counts.
    assert len(_by(anomalies.detect(), "new_vendor_no_w9")) == 1
    VendorProfile.objects.filter(pk=profile.pk).update(
        status=ProfileStatus.ACTIVE, approved_at=timezone.now()
    )
    OnboardingRound.objects.create(
        vendor=w["vendor"], mode=RoundMode.FULL, status=RoundStatus.APPROVED, created_by=w["board2"]
    )
    assert _by(anomalies.detect(), "new_vendor_no_w9") == []


def test_an_older_vendor_or_the_rule_off_is_not_flagged(w):
    w["vendor"].created_at = timezone.now() - D(days=200)
    w["vendor"].save(update_fields=["created_at"])
    inv = _invoice(w, "OLD-1", 2_345)
    assert _by(anomalies.detect(), "new_vendor_no_w9") == []
    w["vendor"].created_at = inv.created_at - D(days=1)
    w["vendor"].save(update_fields=["created_at"])
    assert len(_by(anomalies.detect(), "new_vendor_no_w9")) == 1
    community.set_rule(key="anomaly.new_vendor_days", value="0", citation="t", actor=SYSTEM)
    assert _by(anomalies.detect(), "new_vendor_no_w9") == []
    community.set_rule(key="anomaly.new_vendor_days", value="90", citation="t", actor=SYSTEM)
    assert len(_by(anomalies.detect(), "new_vendor_no_w9")) == 1


def test_the_finding_is_decided_by_someone_other_than_the_vendors_creator(w):
    from ledger.models import AnomalyFinding

    vendor = ops.save_vendor(name="Quick Fix Co", address="3 Road", actor=w["board"])
    _invoice({**w, "vendor": vendor}, "NV-3", 2_345)
    anomalies.run(actor=SYSTEM)
    finding = AnomalyFinding.objects.unscoped("test").get(
        rule="new_vendor_no_w9", key__startswith="now9:"
    )
    assert finding.subject_user_id == w["board"].pk
    with pytest.raises(anomalies.AnomalyError):
        anomalies.decide(finding, outcome="dismissed", reason="fine", actor=w["board"])
    anomalies.decide(finding, outcome="dismissed", reason="W-9 asked for", actor=w["board2"])


# --- Split expense claims (adversarial simulation, 0.60.0 gap) ------------------------------


def _expense_claim(w, who, cents, *, payee="Hardware store", days_ago=2):
    from documents.tests.helpers import pdf
    from operations import reimbursements as rb

    return rb.submit(
        amount_cents=cents,
        spent_on=TODAY - D(days=days_ago),
        payee=payee,
        category=w["cat"],
        description="Supplies for the pavilion",
        files=[pdf("receipt.pdf")],
        actor=w[who],
    )


def test_one_expense_split_into_claims_under_the_second_approval_amount(w):
    # Second approval at $500 (the default): $300 + $260 by one claimant within a week.
    a = _expense_claim(w, "board", 30_000)
    b = _expense_claim(w, "board", 26_000, days_ago=1)
    found = _by(anomalies.detect(), "split_claim")
    assert len(found) == 1
    f = found[0]
    assert f.key == f"splitclaim:c:{a.pk}" and f.target.pk == b.pk
    assert f.amount_cents == 56_000 and f"#{a.pk}" in f.explanation
    assert f.subject_id == w["board"].pk and f.other_id is None
    assert "split" in anomalies.RULE_LABELS["split_claim"]


def test_split_claims_paid_to_one_shop_by_two_people_are_flagged(w):
    a = _expense_claim(w, "board", 30_000, payee="Hardware Store, Inc.")
    b = _expense_claim(w, "board2", 26_000, payee="hardware store inc")
    found = _by(anomalies.detect(), "split_claim")
    assert len(found) == 1
    assert found[0].key == f"splitclaim:p:{a.pk}" and found[0].target.pk == b.pk
    assert {found[0].subject_id, found[0].other_id} == {w["board"].pk, w["board2"].pk}


def test_claims_that_are_not_a_split_are_not_flagged(w):

    _expense_claim(w, "board", 10_000)
    _expense_claim(w, "board", 12_000)  # together under the amount
    _expense_claim(w, "board", 90_000)  # needs two approvals itself: not a part
    _expense_claim(w, "board2", 30_000, payee="Pool supply")
    _expense_claim(w, "board2", 26_000, payee="Garden center", days_ago=20)  # beyond the window
    assert not _by(anomalies.detect(), "split_claim")


def test_a_withdrawn_split_claim_part_no_longer_counts(w):
    from operations import reimbursements as rb

    a = _expense_claim(w, "board2", 30_000, payee="Paint shop")
    _expense_claim(w, "board2", 26_000, payee="Paint shop")
    assert len(_by(anomalies.detect(), "split_claim")) == 1
    rb.withdraw(a, actor=w["board2"])
    assert not _by(anomalies.detect(), "split_claim")


def test_split_claims_follow_the_rules(w):
    _expense_claim(w, "board", 30_000)
    _expense_claim(w, "board", 26_000)
    community.set_rule(
        key="reimbursement.second_approval_cents", value="0", citation="t", actor=SYSTEM
    )
    assert not _by(anomalies.detect(), "split_claim")  # every claim needs two: nothing to dodge
    community.set_rule(
        key="reimbursement.second_approval_cents", value="70000", citation="t", actor=SYSTEM
    )
    assert not _by(anomalies.detect(), "split_claim")  # $560 is under $700
    community.set_rule(
        key="reimbursement.second_approval_cents", value="50000", citation="t", actor=SYSTEM
    )
    assert len(_by(anomalies.detect(), "split_claim")) == 1


def test_the_split_claim_finding_is_never_decided_by_the_claimant(w):
    from ledger.models import AnomalyFinding

    _expense_claim(w, "board", 30_000)
    _expense_claim(w, "board", 26_000)
    anomalies.run(actor=SYSTEM)
    finding = AnomalyFinding.objects.unscoped("test").get(rule="split_claim")
    assert finding.subject_user_id == w["board"].pk
    assert finding.target_type == "operations.reimbursementclaim"
    with pytest.raises(anomalies.AnomalyError):
        anomalies.decide(finding, outcome="dismissed", reason="fine", actor=w["board"])
    anomalies.decide(finding, outcome="dismissed", reason="Two receipts", actor=w["board2"])
    # Seen again by the next daily run: not recorded twice.
    anomalies.run(actor=SYSTEM)
    assert AnomalyFinding.objects.unscoped("test").filter(rule="split_claim").count() == 1


def test_the_adversarial_split_claims_attempt_is_detected(w):
    """The 0.60.0 simulation gap: two claims each under the reimbursement
    second-approval amount, approved one by one, were listed by nothing: the
    invoices they become are measured against the invoice limit, which is
    higher (Medium: $2,500 against $1,000), so split_invoice missed them."""
    from operations import reimbursements as rb

    community.set_rule(
        key="invoice.dual_approval_cents", value="250000", citation="t", actor=SYSTEM
    )
    claims = [_expense_claim(w, "board", 30_000), _expense_claim(w, "board", 26_000)]
    for c in claims:
        assert c.required_approvals == 1
        rb.approve(c, note="ok", actor=w["board2"])
    found = anomalies.detect()
    assert [f.target.pk for f in _by(found, "split_claim")] == [claims[-1].pk]
    assert not _by(found, "split_invoice")


def test_split_claim_parts_are_judged_by_the_approvals_fixed_on_each_claim(w):
    """0.61.0 review BUG-003: lowering the second-approval amount after two
    one-approval claims were made still finds the split."""
    from community import services as community

    _expense_claim(w, "board", 45_000)
    _expense_claim(w, "board", 45_000, days_ago=1)
    community.set_rule(
        key="reimbursement.second_approval_cents", value="40000", citation="R", actor=SYSTEM
    )
    assert len(_by(anomalies.detect(), "split_claim")) == 1


def test_whoever_entered_either_duplicate_never_dismisses_it(w):
    """CodeRabbit sweep (ledger-money-1): a duplicate pair is about both
    entrants; the one who entered the earlier invoice is refused too."""
    first = ops.create_invoice(
        vendor=w["vendor"],
        number="INV-7001",
        invoice_date=TODAY - D(days=5),
        amount_cents=12345,
        category=w["cat"],
        actor=w["board"],
    )
    _invoice(w, "INV 7001", 12345, approve=False)  # the same number, written otherwise
    anomalies.run()
    f = AnomalyFinding.objects.unscoped("t").get(rule="duplicate_invoice")
    assert w["board"].pk in {f.subject_user_id, f.other_user_id}, first.pk
    with pytest.raises(anomalies.AnomalyError):
        anomalies.decide(f, outcome="dismissed", reason="mine", actor=w["board"])
    anomalies.decide(f, outcome="dismissed", reason="Checked with the vendor", actor=w["board2"])
