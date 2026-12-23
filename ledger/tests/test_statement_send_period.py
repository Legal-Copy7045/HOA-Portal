"""Send a "Statement for..." period (owner 2026-12-04: "I would have expected
'statement for' section on this page to have a send ... button as well as
download statement"): a calendar year, a fiscal year or a date range of the
current owners' account, from the box on the home's account page. Nothing
is sent by looking; a former owners' account is downloaded, not sent;
another home's owner can neither see nor use it. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse

from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import statement_send
from ledger.models import StatementSend
from ledger.tests.test_statement_send import TODAY, w  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db


def test_the_box_offers_send_only_to_who_may(w, client):  # noqa: F811
    client.force_login(w["board"])
    page = client.get(reverse("lot_ledger", args=[w["lot"].pk])).content.decode()
    assert 'data-testid="period-statement-send"' in page
    assert reverse("lot_statement_send", args=[w["lot"].pk]) in page
    client.force_login(w["auditor"])
    page = client.get(reverse("lot_ledger", args=[w["lot"].pk]))
    if page.status_code == 200:
        assert 'data-testid="period-statement-send"' not in page.content.decode()


@pytest.mark.usefixtures("fixed_day")
def test_keys_read_and_clamp_to_the_account(w):  # noqa: F811
    year = TODAY().year
    assert statement_send.custom_key({"period": "year", "year": str(year)}) == f"y{year}"
    assert statement_send.custom_key({"period": "fiscal", "year": str(year)}) == f"f{year}"
    key = statement_send.custom_key(
        {"period": "range", "from": f"{year}-01-01", "to": f"{year}-01-31"}
    )
    assert key == f"r{year}0101-{year}0131" and len(key) <= 18
    with pytest.raises(statement_send.StatementSendError):
        statement_send.custom_key({"period": "range", "from": "2025-02-01", "to": "2025-01-01"})
    # Anything else is refused, not guessed.
    for bad in ("y20x5", "r2025-01-01", "z2025", "1999-01"):
        with pytest.raises(statement_send.StatementSendError):
            statement_send.read_period(w["account"], bad)
    # Never before the account opened, never after today.
    _key, as_of, _label = statement_send.read_period(w["account"], f"y{year}")
    assert as_of <= TODAY()


def test_a_year_from_the_box_is_reviewed_then_sent(w, client):  # noqa: F811
    year = TODAY().year
    client.force_login(w["board"])
    url = reverse("lot_statement_send", args=[w["lot"].pk])
    page = client.get(url, {"period": "year", "year": str(year), "account": w["account"].pk})
    body = page.content.decode()
    assert page.status_code == 200 and f'value="y{year}" selected' in body
    assert not mail.outbox and not StatementSend.objects.unscoped("t").exists()
    page = client.get(url, {"period": f"y{year}", "channel": "email"}).content.decode()
    assert 'data-testid="statement-send-confirm"' in page
    reply = client.post(url, {"channel": "email", "period": f"y{year}"})
    assert reply.status_code == 302
    assert sorted(m.to[0] for m in mail.outbox) == [
        "emma@example.test",
        "neil@example.test",
        "vera@example.test",
    ]
    _name, data, _kind = mail.outbox[0].attachments[0]
    assert "Summary for the period" in pdf_text(data)
    with system_access("t"):
        assert StatementSend.objects.get().period == f"y{year}"
    (row,) = statement_send.history(w["lot"].pk)
    assert f"for {year}" in row["text"] or "from " in row["text"]


def test_a_date_range_by_mail_waits_in_paper_mail(w):  # noqa: F811
    from comms import papermail
    from comms.models import Mailing

    start = TODAY() - datetime.timedelta(days=60)
    key = f"r{start:%Y%m%d}-{TODAY():%Y%m%d}"
    result = statement_send.send(w["lot"], channel="mail", period=key, actor=w["board"])
    assert result["post"] == "paper" and result["letters"] == 1
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
    text = pdf_text(papermail.letters_pdf(mailing, duplex=False)[0])
    assert "is enclosed" not in text and "Gate fob" in text


def test_a_former_owners_account_is_not_sent(w, client):  # noqa: F811
    client.force_login(w["board"])
    url = reverse("lot_statement_send", args=[w["lot"].pk])
    reply = client.get(url, {"period": "year", "year": str(TODAY().year), "account": "999999"})
    assert reply.status_code == 302
    assert not StatementSend.objects.unscoped("t").exists()


def test_another_homes_owner_cannot_use_it(w, client):  # noqa: F811
    client.force_login(w["other_owner"])
    url = reverse("lot_statement_send", args=[w["lot"].pk])
    year = str(TODAY().year)
    assert client.get(url, {"period": "year", "year": year}).status_code == 404
    assert client.post(url, {"channel": "email", "period": f"y{year}"}).status_code == 404
    client.force_login(w["emma"])  # an owner of this home: not a permission they hold
    assert client.post(url, {"channel": "email", "period": f"y{year}"}).status_code in (403, 404)
    assert not mail.outbox and not StatementSend.objects.unscoped("t").exists()


def test_a_clean_service_send_never_says_mail_by_hand():
    # Review F2: a letter sent through the service is not also "ready to print".
    for skipped in (0, 1):
        text = statement_send.result_message(
            {
                "emailed": 0,
                "email_failed": 0,
                "letters": 2,
                "post": "service",
                "service": {"name": "PostGrid", "skipped": skipped},
            }
        )
        assert "by hand" not in text and "sent through PostGrid" in text
        assert ("1 of 2 letters" in text) == bool(skipped)


def test_an_odd_key_is_not_read():
    # Review F9: only the exact shapes.
    for bad in ("r202501 1-20250630", "y 2025", "f2025x", "r20250101-2025063"):
        assert statement_send._custom_period(bad) is None
