"""Every mailing through PostGrid starts on its own first page (D-ONE-SHEET,
owner 2026-12-23): both addresses go on the letter itself, a letter a few lines
over a page is set closer, and each finished statement is checked before it
goes, because nobody looks at it. The awkward statements here (long names,
a year of activity, fines, a tear-off slip) must pass that check by themselves.
Fake transport; fictional data."""

from __future__ import annotations

import datetime
import io

import pytest
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from comms import document_send, paper_statements, papermail, print_mail
from comms.models import HeldStatement, HeldStatementMark, Mailing, MailingKind
from comms.tests.test_document_send import w as document_w  # noqa: F401 - shared fixture
from comms.tests.test_print_mail import _case_copy, _live
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401 - shared fixture
from comms.tests.test_print_mail_compact import _fields
from community import services as community
from community.models import CommunityProfile
from community.tests.factories import LotFactory, make_member
from core import pdf, pdf_check
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import services

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
LONG = "Alexandria Montgomery-Hillcrest & Christopher Montgomery-Hillcrest"
PARAGRAPH = (
    "The board has finished its review of the private road and accepted a bid to resurface it "
    "in April. One lane stays open throughout, and the full bid is on the portal."
)


@pytest.fixture
def w(postgrid_w):  # noqa: F811
    return postgrid_w


def _pages(data: bytes) -> list[str]:
    return [page.extract_text() for page in PdfReader(io.BytesIO(data)).pages]


def _letter(w, paragraphs: int, **kwargs):
    return papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Resurfacing of the community road",
        body="Dear {owner_names},\n\n" + "\n\n".join([PARAGRAPH] * paragraphs),
        lot_id=w["lot_a"].pk,
        everyone=True,
        **kwargs,
    )


def _statements(w):
    return paper_statements.prepare_opening(
        community.paper_mail_groups(everyone=True), opening_on=TODAY, actor=w["board"]
    )


def _charge(lot, cents, text, on, kind="other_charge"):
    if on <= TODAY:
        services.post_charge(
            lot=lot,
            kind=kind,
            amount_cents=cents,
            description=text,
            posted_on=on,
            actor=SYSTEM,
        )


def _months(count: int) -> list[datetime.date]:
    out, day = [], TODAY.replace(day=1)
    for _ in range(count):
        out.append(day)
        day = (day - datetime.timedelta(days=1)).replace(day=1)
    return out[::-1]


# --- Letters ------------------------------------------------------------------------------


@pytest.mark.parametrize("paragraphs", range(1, 22, 2))
def test_a_letter_of_any_length_starts_on_its_own_page_and_ends_with_dignity(w, paragraphs):
    mailing = _letter(w, paragraphs)
    made = print_mail.service_letter(mailing, papermail.letters(mailing)[0])
    assert made.own_page and made.pages == len(_pages(made.pdf))
    read = pdf_check.read(made.pdf)
    assert not any(pdf_check._cut_off(p) or pdf_check._printed_over(p) for p in read)
    # The signature never stands alone: some of the letter is on its page.
    last = next(text for text in _pages(made.pdf) if "Sincerely," in text)
    assert last.index("the full bid is") < last.index("Sincerely,")


def test_a_letter_goes_without_an_address_page_and_costs_one_page(w, settings):
    _live(w, settings)
    mailing = _letter(w, 3)
    assert {p.cost_cents for p in print_mail.plan(mailing).pieces} == {106}
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert _fields(w["fake"].letters()[0])["addressPlacement"] == "top_first_page"
    assert result.estimated_cents == 106


def test_a_collection_letter_starts_on_its_own_page_with_its_statement_behind(w):
    _case, _letter_row, mailing = _case_copy(w)
    made = print_mail.service_letter(mailing, papermail.letters(mailing)[0])
    assert made.own_page and "Account activity" in _pages(made.pdf)[-1]


def test_a_sent_document_starts_on_its_own_page(document_w):  # noqa: F811
    result = document_send.send(
        "violation_notice",
        str(document_w["v"].pk),
        channel="mail",
        mail_class=document_send.FIRST_CLASS,
        actor=document_w["board"],
    )
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
    letters = papermail.letters(mailing)
    assert letters
    for letter in letters:
        assert print_mail.service_letter(mailing, letter).own_page


def test_a_document_that_leaves_no_place_keeps_the_address_page(w, monkeypatch, settings):
    _live(w, settings)
    plain = pdf.render([("normal", "A form with its own layout.")] * 5)
    monkeypatch.setattr(papermail, "one_letter_pdf", lambda *a, **k: (plain, 1))
    result = print_mail.send(_letter(w, 1), actor=w["board"], category=w["postage"])
    assert _fields(w["fake"].letters()[0])["addressPlacement"] == "insert_blank_page"
    assert result.estimated_cents == 116  # and the address page is paid for


# --- Statements ---------------------------------------------------------------------------


def _made(w, lot, names=None, address=None):
    mailing = _statements(w)
    letter = next(x for x in papermail.letters(mailing) if x["lot"] == lot)
    letter["owner_names"] = names or letter["owner_names"]
    letter["address"] = address or letter["address"]
    return mailing, letter


def test_a_statement_goes_by_itself_without_a_covering_page(w):
    _charge(w["lot_a"], 6500, "Monthly assessment", TODAY)
    mailing, letter = _made(w, w["lot_a"])
    made = print_mail.service_letter(mailing, letter)
    assert made.own_page and made.pages == 1
    assert "Your account statement is enclosed" not in pdf_text(made.pdf)


@pytest.mark.parametrize("months", range(1, 24, 2))
@pytest.mark.parametrize("checks", ["no", "yes"])
def test_a_statement_of_any_length_passes_the_check(w, months, checks):
    community.set_rule(key="payments.accept_checks", value=checks, citation="t", actor=SYSTEM)
    lot = LotFactory(street_address="3 Gamma Way\nAnytown, PA 19380")
    make_member(lots=[lot], since=TODAY - datetime.timedelta(days=900))
    for n, day in enumerate(_months(months)):
        _charge(lot, 6500, f"Monthly assessment - {day:%B %Y}", day)
        if n % 3 == 2:
            _charge(lot, 1500, f"Late fee - {day:%B %Y}", day.replace(day=16))
        if n % 2:
            services.record_payment(
                lot=lot,
                amount_cents=6500,
                received_on=min(day + datetime.timedelta(days=9), TODAY),
                method="ach",
                reference=str(4000 + n),
                actor=w["board"],
            )
    mailing, letter = _made(w, lot)
    assert print_mail.statement_problem(mailing, letter) == ""
    assert print_mail.service_letter(mailing, letter).pages <= 3


def test_the_fullest_statement_passes_the_check(w):
    lot = LotFactory(street_address="1184 Upper Hillcrest Meadow Lane\nAnytown, PA 19380")
    make_member(lots=[lot], since=TODAY - datetime.timedelta(days=900))
    fine = "Fine: commercial trailer parked overnight after two written notices and a hearing"
    for day in _months(20):
        _charge(lot, 6500, f"Monthly assessment - {day:%B %Y}", day)
        _charge(lot, 1500, f"Late fee - {day:%B %Y}", day.replace(day=16))
        _charge(lot, 10000, fine, day.replace(day=12))
    address = (
        "Montgomery-Hillcrest Family Trust\nc/o Example Management Company, Suite 1400\n"
        "1184 Upper Hillcrest Meadow Lane, Building C\nAnytown, PA 19380-1184"
    )
    mailing, letter = _made(w, lot, LONG, address)
    assert print_mail.statement_problem(mailing, letter) == ""


def _hold(monkeypatch, lot):
    """The check finds something wrong with one home's statement."""
    real = print_mail.statement_problem
    monkeypatch.setattr(
        print_mail,
        "statement_problem",
        lambda m, x: "its last page is almost empty" if x["lot"] == lot else real(m, x),
    )


def test_only_the_statement_that_is_not_right_is_held_back(w, settings, monkeypatch, client):
    _live(w, settings)
    mailing = _statements(w)
    _hold(monkeypatch, w["lot_b"])
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    letters = len(papermail.letters(mailing))
    assert result.pieces == len(w["fake"].letters()) == letters - 1
    [skipped] = result.skipped
    assert skipped["lot"] == w["lot_b"] and "almost empty" in skipped["reason"]
    title = f"Statement for {w['lot_b'].label} was held back"
    assert any(i.title.startswith(title) for i in items_for(w["board"]))
    assert not any(i.title.startswith(title) for i in items_for(w["owner_b"]))

    # Printed, looked at and mailed: it leaves My items, once.
    page = reverse("paper_mail_detail", args=[mailing.pk])
    client.force_login(w["board"])
    assert "almost empty" in client.get(page).content.decode()
    with system_access("t"):
        held = HeldStatement.objects.get()
    url = reverse("paper_mail_held_mailed", args=[mailing.pk])
    client.post(url, {"held": held.pk})
    assert not any(i.title.startswith(title) for i in items_for(w["board"]))
    assert "Mailed by hand" in client.get(page).content.decode()
    client.post(url, {"held": held.pk})
    with system_access("t"):
        assert HeldStatementMark.objects.count() == 1
        with pytest.raises(AppendOnlyError):
            held.delete()


def test_owners_cannot_mark_a_held_statement(w, settings, monkeypatch, client):
    _live(w, settings)
    mailing = _statements(w)
    _hold(monkeypatch, w["lot_b"])
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    with system_access("t"):
        held = HeldStatement.objects.get()
    client.force_login(w["owner_b"])
    url = reverse("paper_mail_held_mailed", args=[mailing.pk])
    assert client.post(url, {"held": held.pk}).status_code in (403, 404)
    with system_access("t"):
        assert not HeldStatementMark.objects.exists()


def test_a_statement_that_cannot_be_read_is_held_back(w, monkeypatch):
    mailing = _statements(w)

    def broken(*args, **kwargs):
        raise ValueError("no")

    monkeypatch.setattr(papermail, "one_letter_pdf", broken)
    letter = papermail.letters(mailing)[0]
    assert "could not be made" in print_mail.statement_problem(mailing, letter)


def test_nothing_is_sent_when_every_statement_is_held(w, monkeypatch):
    mailing = _statements(w)
    monkeypatch.setattr(print_mail, "statement_problem", lambda m, x: "it is empty")
    with pytest.raises(print_mail.PrintMailError, match="held back"):
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert not w["fake"].letters() and mailing.kind == MailingKind.STATEMENT


# --- What the check sees ------------------------------------------------------------------


def _statement(w, *more, top=None) -> bytes:
    CommunityProfile.get()
    with pdf.layout(pdf.STAMPED):
        head = pdf.letter_top(recipient=["Casey Morgan", "12 Lakeview Drive", "Anytown, PA 19380"])
        body = top or [("big", "Amount due: $65.00"), ("subheading", "How to pay")]
        return pdf.render([*head, *body, *more])


RECIPIENT = ["Casey Morgan", "12 Lakeview Drive\nAnytown, PA 19380"]


def _over(data: bytes, x: float, y: float, text: str) -> bytes:
    from pypdf import PdfWriter

    top = pdf.render_placed([[pdf.Text(x, y, text, size=10)]])
    writer = PdfWriter(clone_from=io.BytesIO(data))
    writer.pages[0].merge_page(PdfReader(io.BytesIO(top)).pages[0])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_the_check_passes_a_right_statement(w):
    assert pdf_check.statement_problem(_statement(w), RECIPIENT) == ""


def test_the_check_sees_what_is_wrong(w):
    good = _statement(w)
    problem = pdf_check.statement_problem
    assert "runs off" in problem(_over(good, 560, 300, "A very long line of text"), RECIPIENT)
    amount = next(r for r in pdf_check.read(good)[0].runs if "Amount due" in r.text)
    assert "printed over" in problem(_over(good, 60, amount.y + 2, "Something else"), RECIPIENT)
    assert "address" in problem(_over(good, 60, 700, "Dear owner"), RECIPIENT)
    assert "address" in problem(good, ["Casey Morgan", "99 Another Street\nAnytown, PA 19380"])
    no_amount = _statement(w, top=[("normal", "Hello")])
    assert "amount due" in problem(no_amount, RECIPIENT)
    stray = _statement(w, ("pagebreak", ""), ("normal", "One line."))
    assert "almost empty" in problem(stray, RECIPIENT)
    off = _statement(w, ("pagebreak", ""), *[("subheading", f"Table {n}") for n in range(6)])
    assert problem(off, RECIPIENT) == ""
