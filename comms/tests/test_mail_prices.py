# ruff: noqa: F811  (the shared fixtures)
"""The estimates follow what PostGrid really charges (D-MAIL-PRICES): learned only when a
charge leaves no doubt which price moved, never far without a person, asked otherwise."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import mail_prices as mp
from comms import print_mail
from comms.models import Mailing, MailPrice, ProviderMailing
from comms.tests.test_print_mail import _live, w  # noqa: F401
from community import services as community
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from core.my_items import items_for
from core.policy import SYSTEM
from ledger.bankfeeds import services as feeds
from ledger.bankfeeds import settle
from ledger.books import coding, funds
from ledger.books.models import Fund
from ledger.models import AccountingSetup, BankTransaction
from operations import standing, use_charges
from operations.models import Invoice, Vendor, VendorCharge

pytestmark = pytest.mark.django_db
START = {"letter": 1060, "extra_page": 100, "certified": 6940, "certified_receipt": 9850}


@pytest.fixture
def post(w, settings):
    """``post(counts, cents)``: a live mailing holding ``counts``, estimated at the prices
    in force, and PostGrid's bank charge of ``cents`` for it."""
    _live(w, settings)
    for key in ("bank_feeds", "books"):
        FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": True})
    funds.ensure_default_categories()
    setup = AccountingSetup.get()
    setup.opening_cash_on = timezone.localdate() - datetime.timedelta(days=400)
    setup.save()
    conn = feeds.add_file_account(display_name="Operating", actor=w["board"])
    funds.save_account(
        conn, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=0, actor=SYSTEM
    )
    vendor = Vendor.objects.create(name="PostGrid")

    def turn_on(**tolerance):
        row = standing.propose(
            use_charges.KIND,
            limits={"charge_cents": 500_00, **tolerance},
            vendor=vendor,
            actor=w["board"],
        )
        on = use_charges.in_force(vendor.pk)
        if on is None or on.approval != row:  # a lower limit counts at once
            standing.approve(row.pk, actor=w["board2"])

    def send(counts, cents, *, accept=False):
        n = VendorCharge.objects.count() + 1
        estimate = mp.to_cents(mp.cost(counts, mp.current()))
        invoice = Invoice.objects.create(
            vendor=vendor,
            number=f"PG-{n}",
            invoice_date=timezone.localdate(),
            amount_cents=estimate,
            category=w["postage"],
            state="approved",
            entered_by=w["manager"],
        )
        mailing = Mailing.objects.create(
            kind="letter",
            audience="all",
            subject=f"Test {n}",
            body="Test",
            homes_count=1,
            letters_count=1,
            letter_date=timezone.localdate(),
            created_by=w["board"],
        )
        ProviderMailing.objects.create(
            mailing=mailing,
            live=True,
            estimated_cents=estimate,
            invoice=invoice,
            priced=counts,
            sent_by=w["board"],
        )
        line = BankTransaction.objects.create(
            connection=conn,
            bank_id=f"pg{n}",
            posted_on=timezone.localdate(),
            amount_cents=-cents,
            description="DEBIT CARD PURCHASE POSTGRID",
            source="csv",
        )
        if accept:
            use_charges.accept(line, [invoice.pk], actor=w["board"])
        coding.apply_rules()
        assert VendorCharge.objects.count() == n
        return invoice

    send.turn_on = turn_on
    return send


def test_the_prices_start_as_the_price_rules(w):
    assert mp.current() == START and mp.question() is None
    assert print_mail.price(1, "regular", receipt=False, address_page=False) == 106
    assert print_mail.price(3, "certified", receipt=True) == 106 + 30 + 985


def test_a_plain_letters_price_is_learned_to_the_tenth_of_a_cent(w, post):
    post.turn_on(tolerance_cents=5_00)
    post({"letter": 100}, 110_00)
    assert mp.current() == {**START, "letter": 1100}
    row = MailPrice.objects.get()
    assert (row.key, row.tenths, row.person) == ("letter", 1100, None)
    assert AuditEvent.objects.filter(action="mailing.price_learned").count() == 1
    assert any("$1.10" in words for _at, words, _url in use_charges.recent())
    post({"letter": 100}, 110_40)
    assert mp.current()["letter"] == 1104 and mp.dollars(1104) == "$1.104"
    # Tenths add up: 44 letters are not 44 rounded ones.
    assert print_mail.price_of(44, 1, "regular", receipt=False, address_page=False) == 48_58
    assert print_mail.price(1, "regular", receipt=False, address_page=False) == 110
    assert mp.learn() == 0  # nothing twice
    with pytest.raises(AppendOnlyError):
        row.save()


def test_one_letter_says_nothing_about_the_rounding(w, post):
    """$1.06 charged for one letter fits $1.059 too: the price stays."""
    post.turn_on(tolerance_cents=1_00)
    mp.approve({**START, "letter": 1059}, actor=w["board"])
    post({"letter": 1}, 1_06)
    assert mp.current()["letter"] == 1059 and not MailPrice.objects.filter(person=None).exists()


def test_another_price_is_learned_once_the_letters_is_confirmed(w, post):
    post.turn_on(tolerance_cents=5_00)
    post({"letter": 100}, 106_00)  # as estimated: the letter's price is sure
    post({"letter": 100, "extra_page": 200}, 128_00)
    assert mp.current() == {**START, "extra_page": 110}
    post({"letter": 10, "extra_page": 10, "certified_receipt": 10}, 111_20)
    assert mp.current()["certified_receipt"] == 9950
    # All three were right a moment ago: any of them may have changed now.
    post({"letter": 10, "extra_page": 10, "certified_receipt": 10}, 112_20)
    assert mp.current()["certified_receipt"] == 9950
    assert mp.question().kinds == {"letter", "extra_page", "certified_receipt"}


def test_an_old_charge_no_longer_makes_a_price_sure(w, post):
    post.turn_on(tolerance_cents=5_00)
    post({"letter": 100}, 106_00)
    with time_machine.travel(timezone.now() + datetime.timedelta(days=mp.FRESH_DAYS + 1)):
        post({"letter": 100, "extra_page": 200}, 128_00)
        assert mp.current() == START and mp.question() is not None


def test_several_prices_that_could_explain_it_are_asked_about(w, post, client):
    post.turn_on(tolerance_cents=5_00)
    post({"letter": 100, "extra_page": 200}, 128_00)
    assert mp.current() == START and mp.question().kinds == {"letter", "extra_page"}
    assert any(i.title == "Check PostGrid's prices" for i in items_for(w["board"]))
    assert not any(i.title == "Check PostGrid's prices" for i in items_for(w["manager"]))
    client.force_login(w["board"])
    url = reverse("print_mail_choice")
    page = client.get(url).content.decode()
    assert "More than one of them could have changed" in page and 'value="1.060"' in page
    data = {"letter": "1.059", "extra_page": "$0.11", "certified": "6.94"}
    client.post(reverse("mail_prices_set"), {**data, "certified_receipt": "9.8555"})
    assert not MailPrice.objects.exists()  # four decimals
    client.post(reverse("mail_prices_set"), {**data, "certified_receipt": "9.85"})
    assert mp.current() == {**START, "letter": 1059, "extra_page": 110}
    assert mp.question() is None
    assert "mail-price-question" not in client.get(url).content.decode()


def test_a_later_charge_that_fits_answers_the_question(w, post):
    post.turn_on(tolerance_cents=5_00)
    post({"letter": 100, "extra_page": 200}, 128_00)
    post({"letter": 100, "extra_page": 200}, 126_00)
    assert mp.question() is None and mp.current() == START


def test_a_big_jump_and_small_steps_are_a_persons(w, post):
    """Creep is measured from the price a person last approved, not the last one learned."""
    post.turn_on(tolerance_percent=5)
    post({"letter": 100}, 110_00)
    assert mp.current()["letter"] == 1100  # 3.8% above $1.06
    post({"letter": 100}, 113_00)  # 2.7% above $1.10, 6.6% above $1.06
    asked = mp.question()
    assert (asked.key, asked.was, asked.now) == ("letter", 1100, 1130)
    assert mp.current()["letter"] == 1100
    mp.approve({**START, "letter": 1130}, actor=w["board"])
    assert mp.question() is None and mp.current()["letter"] == 1130
    post({"letter": 100}, 117_00)  # 3.5% above the new approved price
    assert mp.current()["letter"] == 1170


def test_never_more_than_a_tenth_whatever_the_tolerance(w, post):
    post.turn_on(tolerance_cents=50_00)
    post({"letter": 100}, 120_00)
    assert mp.current() == START and mp.question().key == "letter"


def test_a_difference_a_person_accepted_teaches_too_within_the_tolerance(w, post):
    post.turn_on(tolerance_cents=2)
    post({"letter": 100}, 107_00, accept=True)
    assert mp.current()["letter"] == 1070


def test_a_price_set_in_community_settings_later_wins(w, post):
    post.turn_on(tolerance_cents=5_00)
    post({"letter": 100}, 110_00)
    community.set_rule(
        key="print_mail.letter_cents", value="108", citation="Price list", actor=w["board"]
    )
    assert mp.current()["letter"] == 1080


def test_a_charge_for_letters_sent_before_the_new_price_leaves_it(w, post, monkeypatch):
    post.turn_on(tolerance_cents=10_00)
    real = mp._charges

    def sent_earlier():
        out = real()
        for c in out:
            c.sent -= datetime.timedelta(days=2)
        return out

    monkeypatch.setattr(mp, "_charges", sent_earlier)
    mp.approve({**START, "letter": 1130}, actor=w["board"])
    post({"letter": 100}, 106_00)  # what the older letters cost
    assert mp.current()["letter"] == 1130 and mp.question() is None


def test_a_price_learned_from_a_charge_undone_since_no_longer_counts(w, post):
    post.turn_on(tolerance_percent=5)
    was = mp.current()["letter"]
    post({"letter": 100}, 110_00)
    assert mp.current()["letter"] == 1100
    settle.undo(VendorCharge.objects.get().settlement, actor=w["board"])
    assert mp.current()["letter"] == was


def test_a_lower_tolerance_does_not_ask_again(w, post):
    post.turn_on(tolerance_percent=5)
    post({"letter": 100}, 110_00)
    post.turn_on(tolerance_percent=2)
    assert mp.current()["letter"] == 1100 and mp.question() is None


def test_another_service_uses_the_rules_as_they_are(w, post):
    post.turn_on(tolerance_cents=5_00)
    post({"letter": 100}, 110_00)
    community.set_rule(
        key="print_mail.provider", value="click2mail", citation="Test", actor=w["board"]
    )
    assert mp.current() == START and mp.page() is None and mp.learn() == 0


def test_off_nothing_is_learned(w, post):
    assert mp.learn() == 0 and mp.question() is None
    assert mp.page()["learns"] is False


def test_only_the_board_sets_the_prices(w, client):
    data = {"letter": "1", "extra_page": "0.1", "certified": "6", "certified_receipt": "9"}
    for user in (w["manager"], make_member()):
        client.force_login(user)
        assert client.post(reverse("mail_prices_set"), data).status_code == 403
    client.force_login(w["manager"])
    page = client.get(reverse("print_mail_choice")).content.decode()
    assert "What PostGrid charges" in page and "Save these prices" not in page
    assert not MailPrice.objects.exists()


@pytest.mark.parametrize("raw", ["", "abc", "-1", "NaN", "Infinity", "1e9", "101", "1.0595"])
def test_what_is_no_price_is_refused(raw):
    with pytest.raises(mp.MailPriceError):
        mp.read(raw)


def test_a_real_send_keeps_what_it_held(w, settings):
    from comms.tests.test_postgrid_trueup import _sent

    result = _sent(w, settings)
    assert result.provider_mailing.priced == {"letter": 1}
