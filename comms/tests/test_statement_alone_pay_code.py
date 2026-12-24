"""A statement mailed on its own (owner's test print, 2026-12-23): the copy that
goes in the mail carries its own pay code and a QR code that opens with it, as a
batch's does (D-PAY-CODE); nothing else makes a code. And the file PostGrid is
sent holds nothing where it prints the addresses: it canceled the owner's test
("Content found overlapping address region") over text under a white box.
Fake transports; fictional data."""

from __future__ import annotations

import datetime
import io
import re
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone
from pypdf import PdfReader

from audit.models import AuditEvent
from comms import paper_statements, papermail, print_mail
from comms.models import Mailing
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401 - shared fixture
from comms.tests.test_print_mail_compact import _pdf
from community import services as community
from community.tests.factories import PersonFactory
from core import pdf, pdf_check, pdf_pages
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import letters, statement_send
from ledger import services as ledger
from payments import pay_codes
from payments.models import StatementPayCode
from payments.tests.test_stripe import fake  # noqa: F401 - shared fixture

# The real date would move the statement's month and its line breaks.
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
TODAY = timezone.localdate
CODE = re.compile(r"[A-Z0-9]{4}(?:-[A-Z0-9]{4}){3}")
NO_CODE = "Type the pay code from your latest statement"


@pytest.fixture
def w(postgrid_w, fake):  # noqa: F811
    FeatureSetting.objects.create(key=pay_codes.FEATURE, enabled=True)
    lot = postgrid_w["lot_a"]
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=4500,
        description="Gate fob",
        posted_on=TODAY() - datetime.timedelta(days=40),
        actor=SYSTEM,
    )
    # Nobody of the home signs in: only such homes' statements carry a code.
    get_user_model().objects.filter(pk=postgrid_w["owner_a"].pk).update(is_active=False)
    return postgrid_w


def _mailing(w, period="current") -> Mailing:
    """The home's statement as a mailing still waiting in Paper mail."""
    account = statement_send.current_account(w["lot_a"])
    key, as_of, _label = statement_send.read_period(account, period)
    return papermail.create_mailing(
        actor=w["board"],
        defaults=papermail.source_defaults(),
        subject="Your account statement",
        body="Your account statement is enclosed.",
        lot_id=w["lot_a"].pk,
        everyone=True,
        enclosure=statement_send.enclosure_spec(account, key, as_of),
    )


def _codes() -> int:
    with system_access("t"):
        return StatementPayCode.objects.count()


def _text(data: bytes) -> str:
    return " ".join(page.extract_text() for page in PdfReader(io.BytesIO(data)).pages)


def _last_month() -> str:
    end = TODAY().replace(day=1) - datetime.timedelta(days=1)
    return f"{end:%Y-%m}"


def _opened_before(w):
    with system_access("t"):
        account = statement_send.current_account(w["lot_a"])
        type(account).objects.filter(pk=account.pk).update(
            opened_on=TODAY() - datetime.timedelta(days=200)
        )


# --- The pay code -------------------------------------------------------------------------


def _periods():
    return ["current", "month"]


@pytest.mark.parametrize("period", _periods())
def test_the_copy_postgrid_mails_carries_a_working_code(w, period):
    _opened_before(w)
    mailing = _mailing(w, _last_month() if period == "month" else "current")
    made = _codes()
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert _codes() == made + 1
    [call] = w["fake"].letters()
    text = _text(_pdf(call))
    [code] = CODE.findall(text)
    assert NO_CODE not in text and "How to pay" in text
    row = pay_codes.find(code)
    assert row is not None and row.lot_id == w["lot_a"].pk
    event = AuditEvent.objects.filter(action="pay_code.issued").latest("pk")
    assert event.metadata["mailing_id"] == mailing.pk


@pytest.mark.parametrize("period", _periods())
def test_the_qr_opens_with_the_printed_code(w, period, monkeypatch):
    _opened_before(w)
    opened = []
    real = pay_codes.open_url
    monkeypatch.setattr(pay_codes, "open_url", lambda raw: opened.append(raw) or real(raw))
    mailing = _mailing(w, _last_month() if period == "month" else "current")
    data, _n = papermail.letters_pdf(mailing, duplex=False)
    [code] = CODE.findall(_text(data))
    assert opened == [code.replace("-", "")]


@pytest.mark.parametrize("period", _periods())
def test_the_copy_printed_to_mail_by_hand_carries_one_and_looks_do_not(w, period):
    _opened_before(w)
    mailing = _mailing(w, _last_month() if period == "month" else "current")
    for look in (
        lambda: papermail.letters_pdf(mailing, duplex=False, first_only=True)[0],
        lambda: print_mail.service_letter(mailing, papermail.letters(mailing)[0]).pdf,
    ):
        text = _text(look())
        assert NO_CODE in " ".join(text.split()) and not CODE.findall(text)
    print_mail.plan(mailing)
    statement_send.plan(w["lot_a"], channel="mail", period=mailing_period(mailing), actor=SYSTEM)
    assert _codes() == 0
    data, _n = papermail.letters_pdf(mailing, duplex=False)
    assert len(CODE.findall(_text(data))) == 1 and _codes() == 1


def mailing_period(mailing) -> str:
    return mailing.shared_values[papermail.ENCLOSURE]["period"]


def test_a_reprint_after_it_went_makes_no_code(w):
    mailing = _mailing(w)
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert _codes() == 1
    data, _n = papermail.letters_pdf(mailing, duplex=False)
    assert not CODE.findall(_text(data)) and _codes() == 1


@pytest.mark.parametrize("period", _periods())
def test_behind_a_letter_with_the_tracking_barcode_it_carries_one_too(w, period, monkeypatch):
    _opened_before(w)
    mailing = _mailing(w, _last_month() if period == "month" else "current")
    letter = papermail.letters(mailing)[0]
    text = _text(pdf.render_parts([papermail.letter_enclosure(mailing, letter)], title="t"))
    assert not CODE.findall(text) and _codes() == 0
    # The letter with its barcode first: the statement follows, not addressed.
    monkeypatch.setattr(papermail, "_pieces", lambda m, rows: {r["index"]: object() for r in rows})
    monkeypatch.setattr(papermail, "_letter_pages", lambda *a, **k: [[]])
    data, _n = papermail.letters_pdf(mailing, duplex=False)
    assert len(CODE.findall(_text(data))) == 1 and _codes() == 1


def test_a_yearly_summary_asks_for_no_payment_and_has_no_code(w):
    _opened_before(w)
    mailing = _mailing(w, f"s{TODAY().year}")
    data, _n = papermail.letters_pdf(mailing, duplex=False)
    assert "How to pay" not in _text(data) and _codes() == 0


def test_a_home_with_a_sign_in_or_sold_since_gets_no_code(w, monkeypatch):
    mailing = _mailing(w)
    with monkeypatch.context() as m:
        m.setattr(pay_codes, "home_has_login", lambda lot_id: True)
        assert "sign in at" in _text(papermail.letters_pdf(mailing, duplex=False)[0])
    community.transfer_lot(
        lot=w["lot_a"],
        new_owners=[PersonFactory(display_name="Fay Future")],
        transfer_date=TODAY(),
        actor=SYSTEM,
    )
    papermail.letters_pdf(mailing, duplex=False)
    assert _codes() == 0


# --- Nothing where PostGrid prints the addresses --------------------------------------------


def _zone_texts(data: bytes) -> list[str]:
    """What another reader (pypdf's own) finds there, seen or not."""
    found = []

    def visit(text, cm, tm, _font, _size):
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        if text.strip() and x < 3.75 * 72 and y > 792 - 2.8 * 72:
            found.append(text.strip())

    PdfReader(io.BytesIO(data)).pages[0].extract_text(visitor_text=visit)
    return found


@pytest.mark.parametrize("kind", ["alone", "month", "summary", "batch", "letter"])
def test_the_file_postgrid_gets_holds_nothing_in_the_address_region(w, kind):
    _opened_before(w)
    if kind == "batch":
        mailing = paper_statements.prepare_opening(
            community.paper_mail_groups(everyone=True), opening_on=TODAY(), actor=w["board"]
        )
    elif kind == "letter":
        mailing = papermail.create_mailing(
            actor=w["board"],
            defaults=papermail.source_defaults(),
            subject="Pool opening",
            body="Dear {owner_names},\n\nThe pool opens in May.",
            lot_id=w["lot_a"].pk,
            everyone=True,
        )
    else:
        periods = {"month": _last_month(), "summary": f"s{TODAY().year}"}
        mailing = _mailing(w, periods.get(kind, "current"))
    ours = print_mail.service_letter(mailing, papermail.letters(mailing)[0])
    assert ours.own_page and _zone_texts(ours.pdf)  # the portal's own copy shows them
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    calls = w["fake"].letters()
    assert calls
    for call in calls:
        assert b"top_first_page" in call["data"]  # still no address page
        sent = _pdf(call)
        assert _zone_texts(sent) == [] and pdf_check.address_zone_empty(sent)
        # Nor kept anywhere else in the file.
        assert b"9 Office Park" in _all_streams(ours.pdf)
        assert b"9 Office Park" not in _all_streams(sent)


def _all_streams(data: bytes) -> bytes:
    """Every stream in the file, also one that no page uses any more."""
    from pypdf.generic import StreamObject

    reader = PdfReader(io.BytesIO(data))
    ids = {n for part in reader.xref.values() for n in part} | set(reader.xref_objStm)
    found = [reader.get_object(n) for n in ids]
    return b"\n".join(x.get_data() for x in found if isinstance(x, StreamObject))


def test_text_a_page_within_the_page_holds_there_keeps_the_address_page(w):
    """What can't be taken out is never sent on its own page."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    ours = print_mail.service_letter(_mailing(w), papermail.letters(_mailing(w))[0]).pdf
    writer = PdfWriter(clone_from=io.BytesIO(ours))
    page = writer.pages[0]
    form = DecodedStreamObject()
    form.set_data(b"1 g 50 600 100 40 re f")  # a white box, not to be seen
    form.update(
        {NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Form")}
    )
    objects = DictionaryObject({NameObject("/Fx"): writer._add_object(form)})
    page["/Resources"].get_object()[NameObject("/XObject")] = objects
    content = page.get_contents()
    content.set_data(content.get_data() + b"\nq /Fx Do Q\n")
    page[NameObject("/Contents")] = writer._add_object(content)
    out = io.BytesIO()
    writer.write(out)
    data = out.getvalue()
    assert not pdf_check.address_zone_empty(data)
    with pytest.raises(ValueError):
        pdf_pages.clear_address_zone(data)
    letter = papermail.letters(_mailing(w))[0]
    assert not pdf_check.starts_on_own_page(data, print_mail._recipient_lines(letter))


def test_the_check_before_sending_holds_a_statement_that_cannot_be_cleared(w, monkeypatch):
    mailing = _mailing(w)
    letter = papermail.letters(mailing)[0]
    assert print_mail.statement_problem(mailing, letter) == ""

    def broken(data):
        raise ValueError

    monkeypatch.setattr(pdf_pages, "clear_address_zone", broken)
    assert "address" in print_mail.statement_problem(mailing, letter)


# --- The two small looks ----------------------------------------------------------------------


def test_a_long_month_stays_on_the_charges_line(monkeypatch):
    from ledger import allocation

    full = "Common Facility Assessment \u2013"
    entry = SimpleNamespace(pk=1, kind="assessment", reference="")
    for title, shown in (
        (f"{full} September 2026", f"{full} Sep 2026"),
        ("Dues \u2013 September 2026", "Dues \u2013 September 2026"),
    ):
        monkeypatch.setattr(allocation, "charge_title", lambda e, title=title: title)
        assert letters._activity_text(entry) == shown
        assert len(pdf.grid_rows(["Sep 1, 2026", shown, "", "", ""], letters._ACTIVITY)) == 1


def test_no_line_at_the_foot_with_nothing_under_it():
    assert pdf.footer_items(("",), 1, 1) == []
    assert len(pdf.footer_items(("",), 1, 2)) == 2
    assert len(pdf.footer_items(("Example Farms HOA",), 1, 1)) == 2
