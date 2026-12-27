"""Paying by check is a setting (owner, 2026-12-01).

Rule ``payments.accept_checks``: "auto" (the default) accepts checks only
while online payments are off; "yes" always; "no" never. While checks are
not accepted, My account, statement PDFs (and so collection notices and
paper statements, which carry the statement), period statements, payment
slips, the returned-check email and owner help say nothing about paying by
check. A check that arrives anyway is still recorded by the treasurer."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import CommunityProfile, GoverningRule
from community.tests.factories import LotFactory, make_member
from core import pdf
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.tests.pdftext import pdf_text
from ledger import letters, services
from ledger.models import EntryKind, LetterKind
from payments import services as fees

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


@pytest.fixture
def w(settings):
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    board = make_member(board=True)
    community.set_rule(
        key="dues.monthly_cents", value="4500", citation="Declaration §7.2 (test)", actor=SYSTEM
    )
    profile = CommunityProfile.get()
    profile.remit_to = "PO Box 4417\nExampletown, PA 00000"
    profile.save()
    lot, other = LotFactory(), LotFactory()
    services.post_charge(
        lot=lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=12345,
        description="Gate repair share",
        posted_on=TODAY - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    return {
        "board": board,
        "lot": lot,
        "other": other,
        "owner": make_member(lots=[lot]),
        "owner_b": make_member(lots=[other]),
    }


@pytest.fixture
def online(settings):
    """Online payments usable: the feature on and a Stripe test key."""
    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = "rk_test_" + "K" * 24
    settings.DEPLOYMENT_STAGE = "poc"
    FeatureSetting.objects.update_or_create(key="online_payments", defaults={"enabled": True})


def _set(value):
    community.set_rule(
        key="payments.accept_checks", value=value, citation="Board resolution 2026-12", actor=SYSTEM
    )


def _text(paras) -> str:
    out = []
    for _style, t in paras:
        if isinstance(t, pdf.Letterhead):
            t = t.name
        out += list(t.words) if isinstance(t, pdf.QrBlock) else [str(t)]
    return "\n".join(out).replace("**", "")


# --- The setting -------------------------------------------------------------------------


def test_default_accepts_checks_only_while_online_payments_are_off(w, settings):
    assert fees.checks_accepted() is True
    settings.PAYMENTS_PROVIDER = "stripe"
    settings.STRIPE_SECRET_KEY = "rk_test_" + "K" * 24
    settings.DEPLOYMENT_STAGE = "poc"
    FeatureSetting.objects.update_or_create(key="online_payments", defaults={"enabled": True})
    assert fees.online_payments_enabled() is True
    assert fees.checks_accepted() is False


def test_the_boards_choice_wins_over_the_default(w, online):
    _set("yes")
    assert fees.checks_accepted() is True
    _set("no")
    assert fees.checks_accepted() is False
    _set("auto")
    assert fees.checks_accepted() is False  # online payments are on


def test_no_means_no_even_without_online_payments(w):
    _set("No")  # the label is accepted too
    assert GoverningRule.objects.get(key="payments.accept_checks").value == "no"
    assert fees.checks_accepted() is False


def test_only_the_board_changes_it_and_the_change_is_audited(w, client):
    with pytest.raises(PermissionDenied):
        community.set_rule(key="payments.accept_checks", value="yes", actor=w["owner"])
    client.force_login(w["owner"])
    response = client.post(
        reverse("community_rule_save"),
        {"key": "payments.accept_checks", "value": "yes", "citation": "x"},
    )
    assert response.status_code == 403
    assert not GoverningRule.objects.filter(key="payments.accept_checks").exists()
    client.force_login(w["board"])
    client.post(
        reverse("community_rule_save"),
        {"key": "payments.accept_checks", "value": "no", "citation": "Board resolution 2026-12"},
    )
    assert GoverningRule.objects.get(key="payments.accept_checks").value == "no"
    event = AuditEvent.objects.filter(action="community.rule_changed").latest("id")
    assert event.metadata == {"key": "payments.accept_checks", "has_citation": True}


def test_it_is_on_the_setup_wizards_payments_step_and_settings(w, client):
    from community import setup

    assert "payments.accept_checks" in [s.key for s in setup.rules_for("payments")]
    client.force_login(w["board"])
    page = client.get(reverse("setup_step", args=["payments"])).content.decode()
    assert 'name="payments-accept_checks__value"' in page
    assert "Automatic: only while online payments are off" in page
    page = client.get(reverse("community_settings")).content.decode()
    assert "Accept payments by check" in page


# --- My account ------------------------------------------------------------------------------


def test_my_account_shows_check_instructions_only_when_checks_are_accepted(w, client, online):
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="pay-by-check"' not in page and "PO Box 4417" not in page
    assert 'data-testid="payment-slips-link"' not in page
    _set("yes")
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="pay-by-check"' in page and "PO Box 4417" in page
    assert 'data-testid="payment-slips-link"' in page


def test_my_account_without_checks_or_online_asks_the_board(w, client):
    _set("no")
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="pay-by-check"' not in page
    assert 'data-testid="ask-how-to-pay"' in page


def test_my_account_keeps_check_instructions_by_default_without_online(w, client):
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="pay-by-check"' in page and "PO Box 4417" in page


def test_how_to_pay_is_the_first_button_while_online_payments_are_off(w, client):
    """Owner 2026-12-02 (D-PLAIN): with online payments off, My account's next
    step is How to pay, to the check instructions with the remit-to address
    from the community settings (never hard-coded)."""
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    actions = page.split('class="form-actions account-actions"', 1)[1].split("</div>", 1)[0]
    link = actions.split('data-testid="how-to-pay-link"', 1)[0].rsplit("<a ", 1)[1]
    assert 'class="btn"' in link and f'href="#how-to-pay-{w["lot"].pk}"' in link
    assert f'<h3 id="how-to-pay-{w["lot"].pk}">How to pay</h3>' in page and "PO Box 4417" in page
    # No remit-to address recorded: no button pointing at nothing.
    profile = CommunityProfile.get()
    profile.remit_to = ""
    profile.save()
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="how-to-pay-link"' not in page


def test_no_how_to_pay_button_with_online_payments_on(w, client, online):
    _set("yes")
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="how-to-pay-link"' not in page


# --- Statements, notices, period statements -------------------------------------------------


def test_statement_has_check_text_and_slip_only_when_checks_are_accepted(w, online):
    text = _text(letters.statement_paragraphs(w["lot"])[0])
    assert "Paying by check?" not in text and "Send this slip" not in text
    assert "PO Box 4417" not in text and "Scan, or sign in at" in text
    _set("yes")
    text = _text(letters.statement_paragraphs(w["lot"])[0])
    assert "Paying by check?" in text and "Send this slip" in text and "PO Box 4417" in text


def test_statement_without_checks_and_without_online_says_whom_to_contact(w):
    _set("no")
    text = _text(letters.statement_paragraphs(w["lot"])[0])
    assert "Paying by check?" not in text and "Send this slip" not in text
    assert "to arrange payment" in text


def test_collection_notice_carries_check_text_only_when_accepted(w, online):
    data = pdf_text(letters.notice_pdf(w["lot"], LetterKind.FIRST))
    assert "DELINQUENT NOTICE" in data and "Paying by check" not in data
    assert "PO Box 4417" not in data
    _set("yes")
    data = pdf_text(letters.notice_pdf(w["lot"], LetterKind.FIRST))
    assert "Paying by check" in data and "PO Box 4417" in data


def test_statement_pdf_by_default_offline_still_has_checks(w):
    data = pdf_text(letters.statement_pdf(w["lot"]))
    assert "To pay, mail a check." in data and "Send this slip" in data


def _period_pdf(w) -> str:
    start = TODAY - datetime.timedelta(days=60)
    statement = services.period_statement(w["lot"].pk, start, TODAY)
    return pdf_text(
        letters.period_statement_pdf(
            name="Pat Example",
            lot=w["lot"],
            account_number="A-0001",
            start=start,
            end=TODAY,
            statement=statement,
        )
    )


def test_period_statement_and_balance_questions_follow_the_setting(w, online):
    assert letters.balance_questions(former=False)["remit_lines"] == []
    assert "Paying by check" not in _period_pdf(w)
    # A former owner can't pay online: they read the address (#654), unless the board
    # said no checks.
    assert letters.balance_questions()["remit_lines"]
    _set("no")
    assert letters.balance_questions()["remit_lines"] == []
    _set("yes")
    assert letters.balance_questions()["remit_lines"]
    assert "Paying by check" in _period_pdf(w)


def test_statement_email_attachment_has_no_check_text_when_not_accepted(w, online):
    assert "Paying by check" not in pdf_text(services.statement_pdf(w["lot"]))
    _set("yes")
    assert "Paying by check" in pdf_text(services.statement_pdf(w["lot"]))


# --- Payment slips --------------------------------------------------------------------------


def test_payment_slips_are_withdrawn_while_checks_are_not_accepted(w, client, online):
    client.force_login(w["owner"])
    assert client.get(reverse("my_payment_slips", args=[w["lot"].pk])).status_code == 404
    client.force_login(w["board"])
    page = client.get(reverse("payment_slips")).content.decode()
    assert 'data-testid="slips-off"' in page and "Download PDF" not in page
    response = client.get(reverse("payment_slips") + f"?download=1&year={TODAY.year}&lot=all")
    assert response.status_code == 200 and not response.content.startswith(b"%PDF")
    _set("yes")
    client.force_login(w["owner"])
    response = client.get(reverse("my_payment_slips", args=[w["lot"].pk]))
    assert response.status_code == 200 and response.content.startswith(b"%PDF")


def test_cross_owner_slips_stay_404_in_both_settings(w, client):
    client.force_login(w["owner"])
    assert client.get(reverse("my_payment_slips", args=[w["other"].pk])).status_code == 404
    _set("no")
    assert client.get(reverse("my_payment_slips", args=[w["other"].pk])).status_code == 404


# --- Recording a check, the returned-check email, owner help -------------------------------


def test_a_check_that_arrives_anyway_is_still_recorded(w, online):
    _set("no")
    entry = services.record_payment(
        lot=w["lot"],
        amount_cents=12345,
        received_on=TODAY,
        reference="check 1001",
        actor=w["board"],
    )
    assert entry.kind == EntryKind.PAYMENT and services.balance(w["lot"].pk) == 0


def test_returned_check_email_mentions_a_new_check_only_when_accepted(w, online):
    from ledger import returned_checks

    payment = services.record_payment(
        lot=w["lot"], amount_cents=5000, received_on=TODAY, reference="1002", actor=w["board"]
    )
    returned = returned_checks.record(payment, actor=w["board"])
    _subject, body = returned_checks.notice_text(returned)
    assert "send a new check" not in body and "pay online" in body
    _set("yes")
    _subject, body = returned_checks.notice_text(returned)
    assert "send a new check" in body


def test_owner_help_mentions_checks_only_when_accepted(w, client, online):
    FeatureSetting.objects.update_or_create(key="owner_help", defaults={"enabled": True})
    client.force_login(w["owner"])
    url = reverse("help_topic", args=["paying"])
    assert "by check" not in client.get(url).content.decode().lower()
    _set("yes")
    assert "paying by check?" in client.get(url).content.decode().lower()
