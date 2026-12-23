"""Catch-up part 32 (#553): statements by mail, delivery reports and board notices.
Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import board_notice, delivery, papermail, print_mail, services
from comms.tests.test_catch_up_part29 import _sent_statement
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401 - shared fixture
from community.tests.factories import LotFactory, make_member
from core import pdf, pdf_check
from core.tests.pdftext import pdf_text
from ledger import letters
from ledger.models import LedgerEntry
from ledger.services import OwnerStatement

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


@pytest.fixture
def w(postgrid_w):  # noqa: F811
    return postgrid_w


# --- A statement's last page ------------------------------------------------------------------


def _period(entries: int, mailed: bool = True) -> list:
    lot = LotFactory.build(street_address="7 Example Lane", number=7)
    rows = [
        LedgerEntry(
            kind="other_charge",
            amount_cents=100,
            description="Gate fob",
            posted_on=TODAY - datetime.timedelta(days=entries - n),
        )
        for n in range(entries)
    ]
    to = letters.Mailed(
        "Casey Example",
        "7 Example Lane\nAnytown, PA 19380",
        due=100 * entries,
        due_on=TODAY,
        pay=("Pay online.",),
        account="A-7",
    )
    return letters.period_statement_paragraphs(
        name="Casey Example",
        lot=lot,
        account_number="A-7",
        start=TODAY - datetime.timedelta(days=365),
        end=TODAY,
        statement=OwnerStatement(0, rows, 100 * entries),
        totals=True,
        mailed=to if mailed else None,
    )


def test_the_last_lines_stay_with_the_balance():
    """#553: a last page with the balance alone was refused by the check before posting."""
    problems, pages = {}, set()
    for entries in (0, 1, 2, 3, 4, 5, *range(8, 95)):
        with pdf.layout(pdf.STAMPED):
            data = pdf.render(_period(entries), title="t", margin=letters.STATEMENT_MARGIN)
        found = pdf_check.read(data)
        pages.add(len(found))
        if len(found) > 1:
            last = "".join(run.text for run in found[-1].runs)
            assert "Balance:" in last and "What happened" in last, entries
            if pdf_check._own_lines(found[-1]) < pdf_check.MIN_LAST_LINES:
                problems[entries] = pdf_check._own_lines(found[-1])
    assert problems == {} and pages >= {1, 2, 3}


def test_other_layouts_are_as_before():
    with pdf.layout(pdf.WINDOW):
        assert "keep" not in {style for style, _p in _period(30, mailed=False)}


# --- A certified statement never asks ---------------------------------------------------------


@pytest.mark.parametrize(
    "period", ["current", f"y{TODAY.year}", f"s{TODAY.year}"], ids=["current", "year", "summary"]
)
def test_a_certified_statement_does_not_invite_an_email_choice(w, period):
    """#553: certified mail goes by mail whatever they choose."""
    mailing = _sent_statement(w, period, mail_class="certified")
    letter = papermail.letters(mailing)[0]
    made = print_mail.service_letter(mailing, letter)
    printed = papermail.letters_pdf(mailing, duplex=False)[0]
    for text in (pdf_text(made.pdf), pdf_text(printed)):
        assert "Certified and regular mail" in text
        assert "Go paperless" not in text and "Prefer to get" not in text
        assert "Save the association money" not in text
    assert print_mail.statement_problem(mailing, letter, made) == ""


# --- Mailed partly by the service and partly by hand ------------------------------------------


def test_a_homes_page_gives_both_days(w, client, monkeypatch):
    row = {
        "mailing": SimpleNamespace(pk=1),
        "label": "December 2026",
        "prepared_on": TODAY,
        "event": SimpleNamespace(kind="mailed", mailed_on=datetime.date(2025, 12, 1)),
        "skipped": False,
        "by_hand": datetime.date(2025, 12, 9),
        "all_by_hand": False,
    }
    monkeypatch.setattr(services, "paper_statements_for_lot", lambda lot_id: [row])
    client.force_login(w["board"])
    url = reverse("lot_ledger", args=[w["lot_a"].pk])
    assert "Mailed Dec 1, 2025, the rest by hand Dec 9, 2025" in client.get(url).content.decode()
    row["all_by_hand"] = True
    page = client.get(url).content.decode()
    assert "Mailed by hand Dec 9, 2025" in page and "the rest" not in page


# --- Delivery reports ---------------------------------------------------------------------------


def test_a_good_read_as_the_main_service_ends_the_backups_failure():
    """#553: the failure came back on the Email card after a switch and back."""
    now = timezone.now()
    delivery._note_tail("smtp2go", code="auth", now=now)
    assert delivery.backup_reports_problem()
    counts = {"stored": 0, "hard": 0}
    with mock.patch.object(delivery, "_read_window", return_value=(counts, 0, 1)):
        delivery._pull_one("smtp2go", main=True, now=now)
    assert delivery.backup_reports_problem() is None


# --- Board notices -----------------------------------------------------------------------------


def test_a_seat_added_while_the_list_is_read_is_not_in_the_audience(
    django_capture_on_commit_callbacks,
):
    """#553: read, then a new seat, then the moment kept: the new member counted as told."""
    from community import services as community_services
    from core import email as core_email

    make_member(board=True, lots=[LotFactory()], email="casey@example.test")
    real, seated, marked = community_services.board_emails, [], []

    def read(*args, **kwargs):
        found = real(*args, **kwargs)
        if not seated:
            seated.append(make_member(board=True, lots=[LotFactory()], email="riley@example.test"))
        return found

    def send(_subject, _body, _from, to, **kwargs):
        marked.append((to, core_email._audience.get()))
        return 1

    with (
        mock.patch.object(community_services, "board_emails", read),
        mock.patch("django.core.mail.send_mail", side_effect=send),
        django_capture_on_commit_callbacks(execute=True),
    ):
        board_notice.record("Approval waiting", "Body")
    assert seated and marked == [(["casey@example.test"], ("casey@example.test",))]
