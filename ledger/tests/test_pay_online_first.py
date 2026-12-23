"""Paying online first (owner 2026-12-04: "It also mentions paying with a
check and I want to push people towards online payments").

Statements, slips, collection letters and reminders, notices, emails, the
welcome letter, the invitation's page and My account lead with paying
online (the portal and the QR code), then autopay; a check is a short last
line ("Paying by check?"), only while the community accepts checks (rule
``payments.accept_checks``). While checks are not accepted nothing mentions
them, and the statement has no slip. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import CommunityProfile
from core.models import FeatureSetting
from core.tests.pdftext import pdf_text
from ledger import letters, notice_email, payment_slips
from ledger.collection_policy import reminder_email
from ledger.models import LetterKind
from ledger.tests.test_accept_checks import _set, _text, online, w  # noqa: F401  (fixtures)
from payments import bank_status
from payments import services as fees

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
ONLINE = "Pay online: the quickest way to pay"


@pytest.fixture
def autopay(online):  # noqa: F811
    FeatureSetting.objects.update_or_create(key="autopay", defaults={"enabled": True})


def _statement(w) -> str:  # noqa: F811
    return _text(letters.statement_paragraphs(w["lot"])[0])


# --- The statement (and so every notice and paper statement that carries it) -------------


def test_online_and_checks_off_the_statement_never_mentions_a_check(w, online):  # noqa: F811
    text = _statement(w)
    assert ONLINE in text and "Scan, or sign in at" in text
    assert "debit card" in text and "Credit card" in text
    lowered = text.lower()
    assert "check" not in lowered.replace("checked", "")
    assert "slip" not in lowered and "PO Box 4417" not in text


def test_with_checks_accepted_online_comes_first_and_the_check_is_last(w, online):  # noqa: F811
    _set("yes")
    text = _statement(w)
    assert text.index(ONLINE) < text.index("Paying by check?")
    # The slip: small and titled "Paying by check?", at the foot.
    assert "Send this slip with your check to: PO Box 4417" in text
    assert "REMITTANCE SLIP" not in text and "Please detach" not in text


def test_autopay_follows_paying_online(w, autopay):  # noqa: F811
    _set("yes")
    text = _statement(w)
    assert text.index(ONLINE) < text.index("Autopay:") < text.index("Paying by check?")


def test_offline_with_checks_the_check_is_the_way_and_no_online_words(w):  # noqa: F811
    text = _statement(w)  # the default: online off, checks accepted
    assert "Pay online" not in text and "Autopay" not in text
    assert "To pay, mail a check." in text and "Send this slip" in text


def test_the_delinquency_notice_carries_the_same_order(w, online):  # noqa: F811
    _set("yes")
    text = pdf_text(letters.notice_pdf(w["lot"], LetterKind.FIRST))
    assert text.index("quickest way to pay") < text.index("Paying by check?")
    _set("no")
    text = pdf_text(letters.notice_pdf(w["lot"], LetterKind.FIRST))
    assert "quickest way to pay" in text and "Paying by check" not in text


# --- Payment slips ------------------------------------------------------------------------


def test_payment_slips_are_titled_paying_by_check_and_point_online_first(w, online):  # noqa: F811
    _set("yes")
    year = TODAY.year
    text = pdf_text(payment_slips.pdf_for([w["lot"]], year, actor=w["board"]))
    assert "The quickest way to pay is online" in text
    assert text.index("The quickest way to pay is online") < text.index("Paying by check?")
    assert f"Paying by check? {datetime.date(year, 1, 1):%B %Y}" in text
    assert "PAYMENT SLIP" not in text


# --- Emails ---------------------------------------------------------------------------------


def test_email_lines_lead_online_and_name_a_check_only_when_accepted(w, autopay):  # noqa: F811
    lines = fees.email_pay_lines(pay_link="https://portal.example.com/my-account/")
    assert lines[0].startswith("The quickest way to pay is online")
    assert any("autopay" in x for x in lines)
    assert not any("check" in x.lower() for x in lines)
    _set("yes")
    lines = fees.email_pay_lines(pay_link="https://portal.example.com/my-account/")
    assert lines[-1].startswith("Paying by check?")


def test_reminder_and_notice_emails_follow_the_setting(w, online):  # noqa: F811
    for body in (reminder_email(w["lot"], 12345, TODAY)[1], notice_email.body("first", 12345)):
        assert "The quickest way to pay is online" in body and "by check" not in body.lower()
    _set("yes")
    for body in (reminder_email(w["lot"], 12345, TODAY)[1], notice_email.body("first", 12345)):
        assert body.index("The quickest way to pay is online") < body.index("Paying by check?")


def test_the_failed_bank_payment_email_names_a_check_only_when_accepted(w, online):  # noqa: F811
    assert "check" not in bank_status._another_way()
    _set("yes")
    assert "by check" in bank_status._another_way()


def test_paper_statement_covering_letter_follows_the_setting(w, online):  # noqa: F811
    from comms import paper_statements

    body = paper_statements.body()
    assert "quickest way to pay is online" in body and "check" not in body
    _set("yes")
    body = paper_statements.body()
    assert body.index("quickest way to pay is online") < body.index("Paying by check?")


def test_the_welcome_letter_points_online_and_never_to_a_check(w, autopay):  # noqa: F811
    from community import welcome_letter

    _set("yes")
    words = welcome_letter.values(lot=w["lot"])["how_to_pay"]
    assert "quickest way to pay is online" in words and "autopay" in words
    assert "check" not in words
    _subject, body, _version = welcome_letter.current()
    assert "{how_to_pay}" in body


def test_the_invitation_page_leads_online(w, online):  # noqa: F811
    from types import SimpleNamespace

    from accounts.rollout import getting_started_paragraphs

    profile = CommunityProfile.get()
    profile.remit_to = "PO Box 4417\nExampletown, PA 00000"
    profile.save()
    _set("yes")
    letter = {
        "invitation": SimpleNamespace(expires_at=TODAY + datetime.timedelta(days=30)),
        "code": "ABCDEFGH",
    }
    text = _text(getting_started_paragraphs(letter, w["lot"]))
    assert text.index("Pay online, the quickest way") < text.index("Paying by check?")


# --- My account -----------------------------------------------------------------------------


def test_my_account_says_online_first_and_the_check_last(w, client, online):  # noqa: F811
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="pay-online-first"' in page and 'data-testid="pay-by-check"' not in page
    _set("yes")
    page = client.get(reverse("my_account")).content.decode()
    assert page.index('data-testid="pay-online-first"') < page.index('data-testid="pay-by-check"')
    assert "Paying by check?" in page
