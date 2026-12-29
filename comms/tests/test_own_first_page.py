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
    mailing = _letter(w, 1)
    letter = papermail.letters(mailing)[0]
    # The form names who it is for further down, where no window shows it.
    named = [("normal", x) for x in (letter["owner_names"], *letter["address"].splitlines())]
    plain = pdf.render([("normal", "A form with its own layout.")] * 5 + named)
    monkeypatch.setattr(papermail, "one_letter_pdf", lambda *a, **k: (plain, 1))
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert _fields(w["fake"].letters()[0])["addressPlacement"] == "insert_blank_page"
    assert result.estimated_cents == 116  # and the address page is paid for


def test_a_document_that_names_nobody_is_not_mailed(w, monkeypatch, settings):
    """D-RIGHT-HOME: nothing goes out that can't be checked against its recipient."""
    _live(w, settings)
    plain = pdf.render([("normal", "A form with its own layout.")] * 5)
    monkeypatch.setattr(papermail, "one_letter_pdf", lambda *a, **k: (plain, 1))
    with pytest.raises(print_mail.PrintMailError, match="does not show the name and address"):
        print_mail.send(_letter(w, 1), actor=w["board"], category=w["postage"])
    assert not w["fake"].letters()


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
        lambda m, x, *a: "its last page is almost empty" if x["lot"] == lot else real(m, x, *a),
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

    monkeypatch.setattr(papermail, "one_letter_pdf", lambda *a, **k: (b"%PDF-1.7 broken", 1))
    letter = papermail.letters(mailing)[0]
    assert "could not be checked" in print_mail.statement_problem(mailing, letter)


def _wrong_when_final(monkeypatch, lot):
    """Only the copy made to be mailed is wrong for one home, not the early look."""
    real, blank = papermail.one_letter_pdf, pdf.render([("normal", "Nothing here.")])

    def made(mailing, letter, *, final=False):
        if final and letter["lot"] == lot:
            return blank, 1
        return real(mailing, letter, final=final)

    monkeypatch.setattr(papermail, "one_letter_pdf", made)


def test_the_very_copy_that_is_mailed_is_checked(w, settings, monkeypatch):
    _live(w, settings)
    mailing = _statements(w)
    _wrong_when_final(monkeypatch, w["lot_b"])
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert [x["lot"] for x in result.skipped] == [w["lot_b"]]
    assert len(w["fake"].letters()) == len(papermail.letters(mailing)) - 1
    with system_access("t"):
        assert HeldStatement.objects.get().lot == w["lot_b"]


def test_a_notice_to_everyone_is_stopped_whole_with_its_own_words(w, settings, monkeypatch):
    """A collection letter with its statement: nothing goes, no address is blamed."""
    _live(w, settings)
    _case, _row, mailing = _case_copy(w)
    monkeypatch.setattr(print_mail, "statement_problem", lambda *a: "it is empty")
    with pytest.raises(print_mail.PrintMailError, match="Nothing was sent") as stopped:
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert "address" not in str(stopped.value) and not w["fake"].letters()
    # The same when only the copy to be mailed is wrong.
    looks = iter(["", "it is empty"])
    monkeypatch.setattr(print_mail, "statement_problem", lambda *a: next(looks))
    with pytest.raises(print_mail.PrintMailError, match="Nothing was sent") as stopped:
        print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert not str(stopped.value).startswith("PostGrid") and not w["fake"].letters()


def test_a_letter_the_service_was_asked_for_is_never_held_back(w, monkeypatch):
    mailing = _statements(w)
    monkeypatch.setattr(print_mail, "statement_problem", lambda *a: "it is empty")
    first = papermail.letters(mailing)[0]["index"]

    class Job:
        standing = None  # a person pressed Send

        def asked_for(self, group, copy=None):
            return group == first

    the_plan = print_mail.plan(mailing)
    held = print_mail._hold_back(mailing, the_plan, Job())
    assert {p.group for p in the_plan.pieces} == {first}
    assert first not in {x["index"] for x in held}


def test_a_held_statement_prints_as_the_mailed_copy_until_it_is_marked(w, settings, monkeypatch):
    """Its printed copy carries the home's pay code and charges the paper fee
    it names, like the copies the service mailed."""
    _live(w, settings)
    mailing = _statements(w)
    _hold(monkeypatch, w["lot_b"])
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    with system_access("t"):
        held = HeldStatement.objects.get()
    others = {x["index"] for x in papermail.letters(mailing)} - {held.group}
    assert papermail._printing_for_mail(mailing, {held.group})
    assert not papermail._printing_for_mail(mailing, others)
    assert not papermail._printing_for_mail(mailing, None)
    charged = []
    monkeypatch.setattr(
        "comms.paper_fee.on_mailed", lambda m, day, **k: charged.append((m.pk, k["letters"]))
    )
    print_mail.mark_held_mailed(held, actor=w["board"])
    assert charged == [(mailing.pk, {held.group})]
    assert not papermail._printing_for_mail(mailing, {held.group})
    [row] = [r for r in paper_statements.for_lot(w["lot_b"].pk) if r["mailing"].pk == mailing.pk]
    assert row["by_hand"] == TODAY


def test_a_statement_from_a_collection_case_is_checked_too(document_w):  # noqa: F811
    from comms import sendable

    kinds = {"first": False, "statement": True}
    for which, alone in kinds.items():
        mailing = Mailing(
            kind=MailingKind.LETTER,
            shared_values={papermail.DOCUMENT: {"kind": "collection_notice", "key": f"7-{which}"}},
        )
        assert sendable.KINDS["collection_notice"] and print_mail.carries_statement(mailing)
        assert print_mail._statement_alone(mailing, {"index": 0}) is alone


def test_a_long_contact_is_not_cut_short_in_the_email_box():
    who = "Casey Morgan-Hillcrest, 610-555-0100, board.of.directors@lakeview.example.org"
    box = pdf.PreferEmailBox("portal.example.org", audience="no_account", contact=who, compact=True)
    lines = [text for _font, _size, text, _step in box.lines()]
    assert f"{who}." in lines
    assert all(pdf.drawn_width(x, 9.5) < pdf.PAGE_W - 2 * pdf.HOUSE_MARGIN for x in lines[1:])


def test_nothing_is_sent_when_every_statement_is_held(w, monkeypatch):
    mailing = _statements(w)
    monkeypatch.setattr(print_mail, "statement_problem", lambda *a: "it is empty")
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


def test_a_drawn_logo_with_its_own_words_never_holds_a_statement(w, monkeypatch):
    from community import branding

    points = " ".join(f"{30 + n % 7},{10 + n % 11}" for n in range(80))
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 60 60">'
        f'<polygon points="0,0 60,0 60,60 0,60 {points}" fill="#264"/>'
        '<text x="4" y="30" font-size="14">LAKEVIEW</text>'
        '<text x="4" y="36" font-size="14">ESTATES</text></svg>'
    )
    monkeypatch.setattr(branding, "logo_bytes", lambda: svg.encode())
    good = _statement(w)
    words = [r for r in pdf_check.read(good)[0].runs if r.logo]
    assert [r.text for r in words] == ["LAKEVIEW", "ESTATES"]
    assert pdf_check.statement_problem(good, RECIPIENT) == ""
    over = _over(good, words[0].x0, words[0].y, "Something else")
    assert "printed over" in pdf_check.statement_problem(over, RECIPIENT)


def test_a_name_keeps_its_letters_or_the_statement_is_held(w):
    assert pdf.safe_text("\u0141ukasz Nguy\u1ec5n \u4e2d") == "Lukasz Nguyen ?"
    assert pdf.safe_text("Nguye\u0302\u0303n \u0152uvre") == "Nguyen OEuvre"
    cols = [(pdf.FLEX, "<"), (13, ">")]
    assert len(pdf.grid(["Nguye\u0302\u0303n", "$5.00"], cols)) == pdf.ROW_CHARS

    def held(name):
        with pdf.layout(pdf.STAMPED):
            top = pdf.letter_top(recipient=[name, "12 Lakeview Drive", "Anytown, PA 19380"])
            data = pdf.render([*top, ("big", "Amount due: $65.00"), ("subheading", "How to pay")])
        return pdf_check.statement_problem(data, [name, "12 Lakeview Drive", "Anytown, PA 19380"])

    assert held("\u0141ukasz Nguy\u1ec5n") == ""
    assert "can't be printed" in held("Casey \u4e2d")


def test_a_page_with_only_the_slip_is_held(w):
    lines = [("subheading", f"Table {n}") for n in range(8)]
    slip = [("normal", f"Slip {n}") for n in range(5)]
    data = _statement(w, ("pagebreak", ""), *slip, ("pagebreak", ""), *lines)
    assert "almost empty" in pdf_check.statement_problem(data, RECIPIENT)
    data = _statement(w, ("pagebreak", ""), *lines, ("pagebreak", ""), *lines)
    assert pdf_check.statement_problem(data, RECIPIENT) == ""


def test_a_statement_held_in_a_test_send_is_never_marked_or_charged(w, monkeypatch, client):
    mailing = _statements(w)
    _hold(monkeypatch, w["lot_b"])
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    with system_access("t"):
        held = HeldStatement.objects.select_related("provider_mailing").get()
    assert not held.provider_mailing.live
    charged = []
    monkeypatch.setattr("comms.paper_fee.on_held_mailed", lambda *a, **k: charged.append(a))
    client.force_login(w["board"])
    url = reverse("paper_mail_held_mailed", args=[mailing.pk])
    page = client.post(url, {"held": held.pk}, follow=True).content.decode()
    assert "This was a test send" in page and "a test send mails nothing" in page
    with system_access("t"):
        assert not charged and not HeldStatementMark.objects.exists()


def test_a_held_statement_mailed_by_hand_is_not_printed_again(w, settings, monkeypatch, client):
    _live(w, settings)
    mailing = _statements(w)
    monkeypatch.setattr(
        print_mail,
        "statement_problem",
        lambda m, x, *a: "" if x["lot"] == w["lot_a"] else "it is empty",
    )
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    with system_access("t"):
        held = list(HeldStatement.objects.order_by("pk"))
    assert held
    client.force_login(w["board"])
    asked = []
    real = papermail.letters_pdf
    monkeypatch.setattr(
        papermail, "letters_pdf", lambda m, **k: asked.append(k["only"]) or real(m, **k)
    )
    url = reverse("paper_mail_letters", args=[mailing.pk]) + "?skipped=1"
    client.get(url)
    for row in held:
        print_mail.mark_held_mailed(row, actor=w["board"])
    page = client.get(url, follow=True).content.decode()
    assert asked == [{row.group for row in held}]
    assert "was mailed by hand" in page and "print-skipped" not in page


def test_a_long_charge_keeps_every_word():
    from ledger import letters

    words = " ".join(["shared by all homes under the plan"] * 6)[:190] + " END"
    rows = letters._rows("row", letters._WHOLE, "", words)
    assert " ".join(" ".join(line for _s, line in rows).split()) == words
