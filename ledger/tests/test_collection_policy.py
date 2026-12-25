"""The collection policy timeline (0.55.0): the board's policy as rules with
citations drives each home's next step and its date; the Collections table
shows the case status and the next step; My items says when a step is due;
the notice letter (logged, paper copy prepared) is one click; a payment plan
in good standing pauses the timeline; referral hands counsel a packet;
nothing is sent or charged without a person; owners never reach it."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.my_items import items_for
from core.policy import SYSTEM
from ledger import collection_policy as cp
from ledger import services, views
from ledger.models import (
    CollectionCase,
    CollectionLetter,
    CourtesyReminder,
    EntryKind,
    LedgerEntry,
    LetterKind,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
CITE = "Collection policy, Board resolution 2027-02 (demo)"
TODAY = timezone.localdate


def ago(days):
    return TODAY() - datetime.timedelta(days=days)


def _policy(board, **days):
    values = {
        "reminder": 15,
        "first_notice": 30,
        "second_notice": 60,
        "final_notice": 90,
        "refer": 120,
    }
    values.update(days)
    for key, value in values.items():
        community.set_rule(
            key=f"collections.{key}_days",
            value="" if value is None else str(value),
            citation=CITE,
            actor=board,
        )


@pytest.fixture
def w():
    board = make_member(board=True)
    board2 = make_member(board=True)
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Beta Way")
    owner_a = make_member(lots=[lot_a], email="owner-a@example.test")
    owner_b = make_member(lots=[lot_b], email="owner-b@example.test")
    return {
        "board": board,
        "board2": board2,
        "manager": make_member(roles=[Role.MANAGER]),
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
    }


def _owe(w, lot, days, cents=15000):
    return services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=cents,
        description="Assessment share (test)",
        posted_on=ago(days),
        actor=SYSTEM,  # free-form charges: the system or a charge-back (D146)
    )


def _letter(case, kind, days_ago, user):
    return CollectionLetter.objects.create(
        case=case, kind=kind, amount_cents=15000, generated_by=user, generated_on=ago(days_ago)
    )


# --- Steps by days -----------------------------------------------------------------------------


def test_no_policy_no_timeline(w):
    _owe(w, w["lot_a"], 45)
    assert not cp.active()
    t = cp.timeline(w["lot_a"])
    assert t.past_due_cents == 15000 and t.next_key == ""


@pytest.mark.parametrize(
    ("days", "step", "due_in"),
    [
        (5, cp.REMINDER, 10),  # reminder at 15 days: 10 days from now
        (20, cp.REMINDER, -5),  # overdue reminder
        (35, cp.REMINDER, -20),  # a reminder never sent is still the next step
    ],
)
def test_the_next_step_and_its_date_follow_the_days(w, days, step, due_in):
    _policy(w["board"])
    _owe(w, w["lot_a"], days)
    t = cp.timeline(w["lot_a"])
    assert t.days_past_due == days
    assert t.next_key == step and t.due_on == TODAY() + datetime.timedelta(days=due_in)
    assert t.due == (due_in <= 0)


def test_after_the_reminder_the_first_notice_and_then_each_letter_waits(w):
    _policy(w["board"])
    _owe(w, w["lot_a"], 40)
    CourtesyReminder.objects.create(
        lot=w["lot_a"], period=ago(20).strftime("%Y-%m"), amount_cents=15000
    )
    t = cp.timeline(w["lot_a"])
    assert t.next_key == cp.FIRST and t.due_on == ago(10) and t.due
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    _letter(case, LetterKind.FIRST, 3, w["board"])
    t = cp.timeline(w["lot_a"])
    # Second notice at 60 days past due (20 days from now), not sooner.
    assert t.next_key == cp.SECOND and t.due_on == TODAY() + datetime.timedelta(days=20)
    assert t.status == "Case open"


def test_a_letter_never_comes_before_the_notice_period(w):
    _policy(w["board"], second_notice=None)
    _owe(w, w["lot_a"], 100)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    _letter(case, LetterKind.FIRST, 4, w["board"])
    t = cp.timeline(w["lot_a"])
    # 100 days past due, but the 10-day notice period from the first notice rules.
    assert t.next_key == cp.SECOND and t.due_on == TODAY() + datetime.timedelta(days=6)


def test_referral_after_the_final_notice_is_the_boards(w):
    _policy(w["board"])
    _owe(w, w["lot_a"], 130)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    for kind, d in ((LetterKind.FIRST, 60), (LetterKind.SECOND, 40), (LetterKind.FINAL, 20)):
        _letter(case, kind, d, w["board"])
    t = cp.timeline(w["lot_a"])
    assert t.next_key == cp.REFER and t.due
    assert not cp.may_take(w["board"], t)  # decided on the case page, not one click
    with pytest.raises(cp.CollectionPolicyError):
        cp.take_step(w["lot_a"], cp.REFER, actor=w["board"])


def test_below_the_minimum_no_step(w):
    _policy(w["board"])
    community.set_rule(
        key="collections.min_balance_cents", value="20000", citation=CITE, actor=w["board"]
    )
    _owe(w, w["lot_a"], 40)
    t = cp.timeline(w["lot_a"])
    assert t.next_key == "" and "minimum" in t.status


def test_a_payment_plan_in_good_standing_pauses(w, monkeypatch):
    _policy(w["board"])
    _owe(w, w["lot_a"], 70)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    monkeypatch.setattr(cp, "_plan_kept", lambda lot_id, c, today: True)
    t = cp.timeline(w["lot_a"])
    assert t.paused and t.next_key == "" and "payment plan" in t.status.lower()
    assert case.pk == t.case.pk
    assert not cp.my_items(w["board"])
    monkeypatch.setattr(cp, "_plan_kept", lambda lot_id, c, today: False)
    assert cp.timeline(w["lot_a"]).next_key == cp.REMINDER


def test_referred_case_is_with_counsel(w):
    _policy(w["board"])
    _owe(w, w["lot_a"], 200)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    CollectionCase.objects.unscoped("t").filter(pk=case.pk).update(state="referred")
    t = cp.timeline(w["lot_a"])
    assert t.status == "With counsel" and t.next_key == ""


# --- One click ---------------------------------------------------------------------------------


def test_reminder_is_one_click_and_once_a_month(w, client, django_capture_on_commit_callbacks):
    _policy(w["board"])
    _owe(w, w["lot_a"], 20)
    client.force_login(w["manager"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(reverse("collection_step", args=[w["lot_a"].pk]), {"step": "reminder"})
    assert r.status_code == 302
    assert [m.to for m in mail.outbox] == [["owner-a@example.test"]]
    assert "$150.00 past due" in mail.outbox[0].body
    assert cp.timeline(w["lot_a"]).next_key == cp.FIRST
    with pytest.raises(cp.CollectionPolicyError):
        cp.send_reminder(w["lot_a"], actor=w["manager"])
    ev = AuditEvent.objects.get(action="collections.reminder_sent")
    assert "owner-a" not in str(ev.metadata)


def test_nothing_is_sent_without_a_click(w):
    _policy(w["board"])
    _owe(w, w["lot_a"], 100)
    mail.outbox.clear()
    items = cp.my_items(w["board"])
    assert items and not mail.outbox
    assert not CollectionLetter.objects.unscoped("t").exists()
    assert not CollectionCase.objects.unscoped("t").exists()


def test_first_notice_opens_the_case_logs_the_letter_and_prepares_paper(w, client):
    _policy(w["board"], reminder=None)
    _owe(w, w["lot_a"], 35)
    client.force_login(w["board"])
    r = client.post(reverse("collection_step", args=[w["lot_a"].pk]), {"step": "first"})
    case = CollectionCase.objects.unscoped("t").get(lot=w["lot_a"])
    letter = CollectionLetter.objects.unscoped("t").get(case=case)
    assert letter.kind == LetterKind.FIRST and letter.amount_cents == 15000
    assert case.state == "reminder_sent"
    if r["Content-Type"] == "application/pdf":
        assert r.content.startswith(b"%PDF")
    else:
        assert "/paper-mail/" in r["Location"] or "paper" in r["Location"]
    # A double click does not send it twice: the next step is now the second notice.
    r = client.post(reverse("collection_step", args=[w["lot_a"].pk]), {"step": "first"})
    assert CollectionLetter.objects.unscoped("t").filter(case=case).count() == 1


def test_a_step_not_yet_due_is_refused(w):
    _policy(w["board"])
    _owe(w, w["lot_a"], 3)
    with pytest.raises(cp.CollectionPolicyError, match="not yet"):
        cp.take_step(w["lot_a"], cp.REMINDER, actor=w["board"])


def test_own_home_is_refused(w):
    _policy(w["board"], reminder=None)
    own = LotFactory(street_address="9 Own Way")
    member = make_member(board=True, lots=[own])
    _owe(w, own, 40)
    with pytest.raises(cp.CollectionPolicyError):
        cp.take_step(own, cp.FIRST, actor=member)
    assert not [i for i in cp.my_items(member) if own.label in i.title]


# --- Collections page and My items -------------------------------------------------------------


def test_collections_table_shows_case_status_and_next_step(w, client):
    _policy(w["board"])
    _owe(w, w["lot_a"], 20)
    client.force_login(w["board"])
    html = client.get(reverse("collections")).content.decode()
    assert 'data-testid="next-step"' in html and "Send the reminder email" in html
    assert "No case" in html and "Send reminder" in html


def test_collections_table_without_a_policy_is_unchanged(w, client):
    _owe(w, w["lot_a"], 40)
    client.force_login(w["board"])
    html = client.get(reverse("collections")).content.decode()
    assert "over 30 days" in html and 'data-testid="next-step"' not in html
    assert 'data-testid="no-policy"' in html


def test_my_items_when_a_step_is_due(w):
    _policy(w["board"])
    _owe(w, w["lot_a"], 20)
    _owe(w, w["lot_b"], 5)  # not due yet
    titles = [i.title for i in items_for(w["board"]) if i.area == "Collections"]
    assert any("Send the reminder email" in t and w["lot_a"].label in t for t in titles)
    assert not any(w["lot_b"].label in t for t in titles)
    # Owners never get the board's collection items.
    assert not [i for i in items_for(w["owner_a"]) if i.area == "Collections"]


def test_referral_item_goes_to_the_board_only(w):
    _policy(w["board"])
    _owe(w, w["lot_a"], 130)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    for kind, d in ((LetterKind.FIRST, 60), (LetterKind.SECOND, 40), (LetterKind.FINAL, 20)):
        _letter(case, kind, d, w["board"])
    assert [i for i in cp.my_items(w["board"]) if "refer" in i.title.lower()]
    assert not cp.my_items(w["manager"])


# --- Referral packet ---------------------------------------------------------------------------


def test_referral_packet_holds_statement_notices_and_ledger(w):
    from core.tests.pdftext import pdf_text

    _policy(w["board"])
    _owe(w, w["lot_a"], 130)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    _letter(case, LetterKind.FIRST, 60, w["board"])
    text = pdf_text(cp.referral_packet_pdf(case))
    assert "Referral packet for counsel" in text
    assert "First delinquency notice" in text
    assert "Account statement" in text and "Ledger" in text
    assert "Assessment share (test)" in text


def _sell(lot, buyer, on):
    from community.models import Person
    from core.scoping import system_access

    with system_access("test"):
        person = Person.objects.get(user=buyer)
    community.transfer_lot(lot, new_owners=[person], transfer_date=on, actor=SYSTEM)


def test_after_a_sale_the_packet_is_the_sellers_and_never_the_buyers(w):
    from core.tests.pdftext import pdf_text
    from ledger import accounts

    lot = w["lot_a"]
    _owe(w, lot, 130)
    case = services.open_case(lot=lot, actor=w["board"])
    sellers = case.account_id
    assert sellers == accounts.current_account_id(lot.pk)
    # Recorded today with an earlier date: before the case was opened.
    _sell(lot, w["owner_b"], ago(5))
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=777,
        description="The buyers' own charge",
        posted_on=TODAY(),
        actor=SYSTEM,
    )
    case.refresh_from_db()
    assert accounts.case_account_id(case) == sellers != accounts.current_account_id(lot.pk)
    text = pdf_text(cp.referral_packet_pdf(case))
    assert w["owner_a"].person.display_name in text
    assert w["owner_b"].person.display_name not in text
    assert "The buyers' own charge" not in text and "7.77" not in text
    assert "The home was sold on" in text and "Assessment share (test)" in text


def test_the_packet_of_a_case_from_before_cases_kept_their_account_is_the_sellers(w):
    """0.169 review SIR-501, EXP-002: a sale recorded late, and buyers who are past due."""
    from core.scoping import system_access
    from core.tests.pdftext import pdf_text
    from ledger import accounts, letters
    from ledger.models import CourtesyReminder, LetterKind

    lot = w["lot_a"]
    _owe(w, lot, 130)
    case = services.open_case(lot=lot, actor=w["board"])
    sellers = case.account_id
    with system_access("test"):
        type(case).objects.filter(pk=case.pk).update(account=None)
    case.refresh_from_db()
    _sell(lot, w["owner_b"], ago(140 - 5))
    assert accounts.case_account_id(case) == sellers != accounts.current_account_id(lot.pk)
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=777,
        description="The buyers' own charge",
        posted_on=ago(3),
        actor=SYSTEM,
    )
    # One reminder sent to the sellers before the sale was recorded, one to the buyers after.
    now = timezone.now()
    for period, cents, sent in (
        ("2020-01", 1111, now - datetime.timedelta(days=9)),
        ("2020-02", 2222, now + datetime.timedelta(minutes=5)),
    ):
        CourtesyReminder.objects.create(lot=lot, period=period, amount_cents=cents, sent_at=sent)
    wording = letters.template(LetterKind.STATEMENT)
    wording.body = "{owner_names} owe {amount} on {account_number}."
    with mock.patch.object(letters, "template", return_value=wording):
        text = " ".join(pdf_text(cp.referral_packet_pdf(case)).split())
    assert w["owner_a"].person.display_name in text
    assert w["owner_b"].person.display_name not in text
    assert "7.77" not in text and "The home was sold on" in text
    assert "of each month" not in text  # the next charge is the buyers'
    assert "11.11" in text and "22.22" not in text  # SIR-653
    # A credit of theirs never pays the home's coming charges (SIR-652).
    services.post_credit(
        lot=lot,
        amount_cents=9_999_00,
        description="Paid too much at closing",
        account_id=sellers,
        actor=SYSTEM,
    )
    paras, balance = letters.statement_paragraphs(lot, account=sellers)
    assert balance < 0 and "Your credit pays" not in str(paras)


def test_a_sellers_case_never_writes_to_the_home_they_sold(w):
    from core.tests.pdftext import pdf_text
    from ledger import accounting

    lot = w["lot_a"]
    _owe(w, lot, 130)
    case = services.open_case(lot=lot, actor=w["board"])
    assert [r["case"].pk for r in accounting.letters_due()] == [case.pk]
    _sell(lot, w["owner_b"], ago(5))
    # The next notice would show the buyers' balance and be emailed to them.
    with pytest.raises(accounting.AccountingError, match="former owners"):
        accounting.generate_case_letter(case, actor=w["board"])
    assert accounting.letters_due() == []
    assert not CollectionLetter.objects.unscoped("test").filter(case=case).exists()
    text = " ".join(pdf_text(cp.referral_packet_pdf(case)).split())
    assert "Mailing address: none on file for the former owners" in text


def test_a_case_on_no_account_shows_no_owners_statement(w, monkeypatch):
    from core.tests.pdftext import pdf_text
    from ledger import accounts

    _owe(w, w["lot_a"], 130)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    monkeypatch.setattr(accounts, "case_account_id", lambda case: None)
    text = pdf_text(cp.referral_packet_pdf(case))
    # Those charges are on the owners' account, not on this case's.
    assert "Assessment share (test)" not in text


@pytest.mark.parametrize("state", ["closed", "referred", "payment_plan"])
def test_no_notice_is_made_once_the_case_moved_on(w, state):
    from ledger import accounting

    _owe(w, w["lot_a"], 130)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    CollectionCase.objects.unscoped("test").filter(pk=case.pk).update(state=state)
    assert case.state not in ("closed", "referred", "payment_plan")  # the page's older copy
    with pytest.raises(accounting.AccountingError):
        accounting.generate_case_letter(case, actor=w["board"])
    assert not CollectionLetter.objects.unscoped("test").filter(case=case).exists()
    # Nor does the case's page offer one (SIR-6256).
    from ledger.views import _next_letter

    assert _next_letter(case) is not None
    case.refresh_from_db()
    assert _next_letter(case) is None


def test_referral_stores_the_packet_with_the_legal_files(w):
    from ledger.services import COLLECTION

    _owe(w, w["lot_a"], 130)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    for action in ("send_reminder", "send_second_reminder"):
        COLLECTION.apply(case, action, actor=w["board"])
    COLLECTION.apply(case, "refer", actor=w["board"], note="Policy: 120 days")
    stored = cp.stored_packet(case)
    assert stored is not None and stored.label.startswith("Legal")


def test_packet_page_is_board_only_and_cross_owner_refused(w, client):
    _owe(w, w["lot_b"], 130)
    case = services.open_case(lot=w["lot_b"], actor=w["board"])
    url = reverse("collection_referral_packet", args=[case.pk])
    client.force_login(w["owner_a"])
    assert client.get(url).status_code in (403, 404)
    client.force_login(w["owner_b"])
    assert client.get(url).status_code in (403, 404)
    client.force_login(w["manager"])
    assert client.get(url).status_code == 403
    client.force_login(w["board"])
    r = client.get(url)
    assert r.status_code == 200 and r.content.startswith(b"%PDF")


def test_owners_cannot_take_a_step(w, client):
    _policy(w["board"])
    _owe(w, w["lot_b"], 20)
    for user in (w["owner_a"], w["owner_b"]):
        client.force_login(user)
        r = client.post(reverse("collection_step", args=[w["lot_b"].pk]), {"step": "reminder"})
        assert r.status_code in (403, 404)
    assert not CourtesyReminder.objects.unscoped("t").exists()
    with pytest.raises(PermissionDenied):
        cp.take_step(w["lot_b"], cp.REMINDER, actor=w["owner_b"])


def test_no_collection_costs_are_charged(w, client):
    _policy(w["board"], reminder=None)
    _owe(w, w["lot_a"], 35)
    before = LedgerEntry.objects.unscoped("t").filter(lot=w["lot_a"]).count()
    cp.take_step(w["lot_a"], cp.FIRST, actor=w["board"], paper=False)
    assert LedgerEntry.objects.unscoped("t").filter(lot=w["lot_a"]).count() == before


def test_a_sellers_open_case_never_counts_toward_the_buyers_notices(w):
    # BUG-005 (0.55.0 full check): the seller's case letters were taken as the
    # buyer's, so the buyer could get a final notice without the first.
    from community.tests.factories import PersonFactory

    _policy(w["board"])
    _owe(w, w["lot_a"], 120)
    case = services.open_case(lot=w["lot_a"], actor=w["board"])
    # Opened while the seller owned the home (before the sale below).
    from django.utils import timezone as tz

    CollectionCase.objects.unscoped("t").filter(pk=case.pk).update(
        opened_at=tz.now() - datetime.timedelta(days=90)
    )
    _letter(case, LetterKind.FIRST, 80, w["board"])
    _letter(case, LetterKind.SECOND, 60, w["board"])
    community.transfer_lot(
        w["lot_a"], new_owners=[PersonFactory()], transfer_date=ago(50), actor=SYSTEM
    )
    _owe(w, w["lot_a"], 40)  # the buyer's own charge, past due
    t = cp.timeline(w["lot_a"])
    assert t.next_key is None or t.next_key == ""
    assert "previous owners" in t.status


def test_a_sellers_case_letter_never_goes_on_paper_to_the_buyers(w):
    """Catch-up part 6, brought forward before live letters: a paper copy is addressed to
    the owners of today."""
    from comms import papermail
    from community.models import Person
    from core.scoping import system_access
    from ledger import accounting

    lot = w["lot_a"]
    _owe(w, lot, 130)
    case = services.open_case(lot=lot, actor=w["board"])
    accounting.generate_case_letter(case, actor=w["board"])
    letter = CollectionLetter.objects.unscoped("test").filter(case=case).latest("pk")
    with system_access("test"):
        buyer = Person.objects.get(user=w["owner_b"])
    community.transfer_lot(lot, new_owners=[buyer], transfer_date=ago(5), actor=SYSTEM)
    with pytest.raises(papermail.PaperMailError, match="previous owner"):
        papermail.prepare_case_copy(letter, actor=w["board"])
    # Nor is the case's next notice made or emailed, and its page does not offer it.
    with (
        time_machine.travel(timezone.now() + datetime.timedelta(days=60)),
        pytest.raises(accounting.AccountingError, match="sold since the case was opened"),
    ):
        accounting.generate_case_letter(case, actor=w["board"])
    assert views._next_letter(case) is None and not accounting.letters_due(ago(-60))


def _open_case_after_a_first_notice(w):
    from ledger import accounting

    lot = w["lot_a"]
    _owe(w, lot, 130)
    case = services.open_case(lot=lot, actor=w["board"])
    accounting.generate_case_letter(case, actor=w["board"])
    return lot, case


def test_a_sale_recorded_late_ends_the_sellers_case_everywhere(w, client):
    """Its date is before the case was opened, so by date the case looks like the buyers'.
    A case from before cases kept their account (0.169), when only dates told whose it is."""
    from comms import papermail, sendable
    from community.models import Person
    from core.scoping import system_access
    from ledger import collection_costs, legal
    from ledger.models_options import LegalEvent, LegalKind

    lot, case = _open_case_after_a_first_notice(w)
    with system_access("test"):
        type(case).objects.filter(pk=case.pk).update(account=None)
    case.refresh_from_db()
    letter = CollectionLetter.objects.unscoped("test").get(case=case)
    with system_access("test"):
        buyer = Person.objects.get(user=w["owner_b"])
    community.transfer_lot(lot, new_owners=[buyer], transfer_date=ago(5), actor=SYSTEM)
    assert papermail.case_account_closed(case)
    assert sendable.collection_notice(f"{case.pk}-first", w["board"]) is None
    client.force_login(w["board"])
    page = client.get(reverse("collection_notice_pdf", args=[case.pk, "first"]), follow=True)
    assert "about the previous owner" in page.content.decode()
    community.set_rule(
        key="collections.mailing_costs_chargeable", value="true", citation=CITE, actor=w["board"]
    )
    with pytest.raises(collection_costs.MailingCostError, match="previous owner"):
        collection_costs.charge(letter, 500, how="by_hand", actor=w["board"])
    community.set_rule(key="legal.costs_chargeable", value="true", citation=CITE, actor=w["board"])
    cost = LegalEvent.objects.create(
        case=case,
        kind=LegalKind.COST,
        occurred_on=TODAY(),
        amount_cents=9_000,
        chargeable=True,
        detail="Filing fee",
        recorded_by=w["board"],
    )
    with pytest.raises(legal.LegalError, match="previous owner"):
        legal.post_cost(cost, actor=w["board"])
    # Nor offered on the case page: both are refused when pressed (#490).
    FeatureSetting.objects.create(key="collections_legal", enabled=True)
    page = client.get(reverse("collection_detail", args=[case.pk])).content.decode()
    assert "<h3>Reprint</h3>" not in page and 'value="post_cost"' not in page
    # The buyers' own, 40 days late with the policy on: no step for them while the seller's
    # case is open (#499: charged after the sale, or it would be the seller's too).
    _policy(w["board"])
    with time_machine.travel(timezone.now() + datetime.timedelta(days=41)):
        _owe(w, lot, 40)
        t = cp.timeline(lot)
        assert t.past_due_cents and not t.next_key and "previous owners'" in t.status
    # Nor does it land on them once they have sold too.
    with time_machine.travel(timezone.now() + datetime.timedelta(days=30)):
        third = make_member(email="third@example.test")
        with system_access("test"):
            third = Person.objects.get(user=third)
        community.transfer_lot(lot, new_owners=[third], transfer_date=ago(1), actor=SYSTEM)
        with pytest.raises(legal.LegalError, match="previous owner"):
            legal.post_cost(cost, actor=w["board"])


def test_a_sale_still_ahead_leaves_the_case_with_its_owners(w):
    from comms import papermail
    from community.models import Person
    from core.scoping import system_access

    lot, case = _open_case_after_a_first_notice(w)
    with system_access("test"):
        buyer = Person.objects.get(user=w["owner_b"])
    community.transfer_lot(lot, new_owners=[buyer], transfer_date=ago(-21), actor=SYSTEM)
    assert not papermail.case_account_closed(case)
    with time_machine.travel(timezone.now() + datetime.timedelta(days=22)):
        assert papermail.case_account_closed(case)
