"""What the reviews of 0.171.3 left (#538, #542): each copy of a statement is
checked before it is mailed, a home's log tells where every letter went, and a
fee that could not be charged is said. Fake transport; fictional data."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import (
    combine,
    paper_fee,
    paper_statements,
    papermail,
    postgrid,
    print_mail,
    service_send,
)
from comms.models import HeldStatement, HeldStatementMark, Mailing, ProviderMailing, ServiceSendStep
from comms.tests.test_combine import _letter
from comms.tests.test_own_first_page import _hold, _statements
from comms.tests.test_paper_fee import _fee
from comms.tests.test_paper_fee import w as fee_w  # noqa: F401 - shared fixture
from comms.tests.test_print_mail import _live
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401 - shared fixture
from community.tests.factories import LotFactory, make_member
from core import features, pdf
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import services as ledger
from ledger import statement_send

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


@pytest.fixture
def w(postgrid_w):  # noqa: F811
    return postgrid_w


def _log(w, lot, mailing):
    [row] = [r for r in paper_statements.for_lot(lot.pk) if r["mailing"].pk == mailing.pk]
    return row


# --- Each copy that is mailed is checked ------------------------------------------------------


def test_the_regular_copy_is_checked_as_well_as_the_certified_one(w, settings, monkeypatch):
    _live(w, settings)
    mailing = _statements(w)
    lot = papermail.letters(mailing)[0]["lot"]
    monkeypatch.setattr(papermail, "certified", lambda m: True)
    monkeypatch.setattr(print_mail, "_refuse_plan", lambda plan: None)
    made = {}
    monkeypatch.setattr(print_mail, "_hold_back", lambda *a: [])

    def look(m, letter, *copy):
        made[letter["index"]] = made.get(letter["index"], 0) + 1
        return "it is empty" if letter["lot"] == lot and made[letter["index"]] == 2 else ""

    monkeypatch.setattr(print_mail, "statement_problem", look)
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    assert service_send.run(send.pk)["state"] == "failed"
    assert "Nothing was sent" in service_send.end_step(send).message
    assert service_send.end_step(send).result == {}  # the certified copy was canceled


def _refused_once(w, mailing):
    send, _ = service_send.queue(mailing, actor=w["board"], category=w["postage"])
    slow = postgrid.PostGridError("rate_limited")
    with (
        mock.patch.object(postgrid, "create_letter", side_effect=slow),
        pytest.raises(service_send.SendInterrupted),
    ):
        service_send.run(send.pk)
    return send


def test_a_letter_the_service_refused_is_checked_again_on_the_retry(w, monkeypatch):
    mailing = _statements(w)
    first = papermail.letters(mailing)[0]
    send = _refused_once(w, mailing)
    assert not service_send.Progress(send, final=False).asked_for(first["index"])
    _hold(monkeypatch, first["lot"])
    assert service_send.run(send.pk)["state"] == "finished"
    with system_access("t"):
        assert HeldStatement.objects.get().lot == first["lot"]


def test_a_refused_letter_is_not_left_open_when_the_send_ends(w):
    """SIR-3104, SIR-3133: the service never had it, so the next Send checks it too."""
    send = _refused_once(w, _statements(w))
    assert service_send.Progress(send, final=True).unresolved() == []


def test_a_refused_letter_handed_over_again_may_be_with_the_service(w):
    """Refused, then asked for again by a worker that stopped before the answer:
    it may be printed, so it is not held back and not sent as a new letter."""
    mailing = _statements(w)
    first = papermail.letters(mailing)[0]["index"]
    send = _refused_once(w, mailing)
    job = service_send.Progress(send, final=False)
    [piece] = [p for p in print_mail.plan(mailing).pieces if p.group == first]
    job.starting(piece, live=True)
    for progress in (job, service_send.Progress(send, final=False)):
        assert progress.asked_for(first) and progress.asked_for(first, piece.copy)
        assert not progress.asked_for(first, "certified")
    with system_access("t"):
        assert ServiceSendStep.objects.filter(send=send, kind=service_send.AGAIN).count() == 1


# --- One home's statement goes by itself (#538) ------------------------------------------------


def _sent_statement(w, period="current", **kwargs):
    lot = LotFactory(street_address="7 Example Lane\nAnytown, PA 19380")
    make_member(lots=[lot], email="seven@example.test")
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=4000,
        description="Gate fob",
        posted_on=TODAY,
        actor=SYSTEM,
    )
    with mock.patch("comms.services.send_if_service_ready", return_value=("paper", {})):
        out = statement_send.send(lot, channel="mail", period=period, actor=w["board"], **kwargs)
    with system_access("t"):
        return Mailing.objects.get(pk=out["mailing_id"])


PERIODS = ["current", f"y{TODAY.year}", f"s{TODAY.year}"]


@pytest.mark.parametrize("period", PERIODS, ids=["current", "year", "summary"])
def test_one_homes_statement_goes_without_a_letter_before_it(w, period):
    mailing = _sent_statement(w, period)
    letter = papermail.letters(mailing)[0]
    made = print_mail.service_letter(mailing, letter)
    text = pdf_text(made.pdf)
    assert made.own_page and "is enclosed" not in text and "7 Example Lane" in text
    # The small box by the address, not the large one below (owner 2026-12-23).
    assert "Go paperless" in text and "Save the association money" not in text
    assert print_mail.statement_problem(mailing, letter, made) == ""
    if not period.startswith("s"):
        assert "Amount due: $40.00" in text and "How to pay" in text
    # The copy the board prints itself, for a window envelope.
    data, pages = papermail.letters_pdf(mailing, duplex=False)
    assert "is enclosed" not in pdf_text(data) and pages == made.pages


def test_a_past_periods_statement_asks_for_what_is_due_the_day_it_goes(w):
    """SIR-3101, SIR-3131: paid since that period, so nothing is due."""
    day = TODAY - datetime.timedelta(days=20)
    period = f"r{day - datetime.timedelta(days=10):%Y%m%d}-{day:%Y%m%d}"
    lot = LotFactory(street_address="8 Example Lane\nAnytown, PA 19380")
    make_member(lots=[lot], email="eight@example.test")
    ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=15000,
        description="Gate fob",
        posted_on=day,
        actor=SYSTEM,
    )
    ledger.post_credit(lot=lot, amount_cents=15000, description="Fob returned", actor=w["board"])
    with mock.patch("comms.services.send_if_service_ready", return_value=("paper", {})):
        out = statement_send.send(lot, channel="mail", period=period, actor=w["board"])
    with system_access("t"):
        mailing = Mailing.objects.get(pk=out["mailing_id"])
    made = print_mail.service_letter(mailing, papermail.letters(mailing)[0])
    text = pdf_text(made.pdf)
    assert "Balance: $150.00" in text and "Amount due" not in text
    assert f"Nothing to pay. Thank you. As of {TODAY:%B} {TODAY.day}, {TODAY.year}" in text


def test_the_page_shows_no_first_letter_for_a_statement_that_goes_alone(w, client):
    mailing = _sent_statement(w)
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert "letter-preview" not in page and "paper-enclosure" not in page


def test_a_statement_with_the_tracking_barcode_keeps_the_letter_that_carries_it(w, monkeypatch):
    mailing = _sent_statement(w)
    real = papermail._letter_pages
    monkeypatch.setattr(papermail, "_pieces", lambda *a: {0: "bar"})
    monkeypatch.setattr(papermail, "_letter_pages", lambda m, x, c, p, bar: real(m, x, c, p, None))
    assert "is enclosed" in pdf_text(papermail.letters_pdf(mailing, duplex=False)[0])


def test_the_first_letter_alone_looks_as_the_printed_ones_will(w):
    # 0.172.2 review SIR-505: shown before any barcode is made.
    mailing = _sent_statement(w)
    first = papermail.letters_pdf(mailing, duplex=False, first_only=True)[0]
    assert "is enclosed" not in pdf_text(first)
    papermail.save_settings(actor=w["board"], mailer_id="123456", imb_enabled=True)
    first = papermail.letters_pdf(mailing, duplex=False, first_only=True)[0]
    assert "is enclosed" in pdf_text(first)


def test_a_certified_statement_says_so(w):
    mailing = _sent_statement(w, mail_class="certified")
    text = pdf_text(print_mail.service_letter(mailing, papermail.letters(mailing)[0]).pdf)
    assert "Certified and regular mail" in text


def test_a_statement_prepared_before_keeps_its_letter(w):
    mailing = _sent_statement(w)
    del mailing.shared_values[papermail.ENCLOSURE]["alone"]
    made = print_mail.service_letter(mailing, papermail.letters(mailing)[0])
    assert "is enclosed" in pdf_text(made.pdf)


# --- Where a home's statement went ------------------------------------------------------------


def _combined(w):
    batch = _statements(w)
    for lot in ("lot_a", "lot_b"):
        _letter(w, "Pool opening", lot=w[lot])
    with system_access("t"):
        others = list(Mailing.objects.filter(subject="Pool opening"))
    return batch, combine.create([batch, *others], actor=w["board"])


def test_a_statement_held_back_from_a_combined_mailing_is_not_shown_as_mailed(
    w, settings, monkeypatch
):
    _live(w, settings)
    batch, combined = _combined(w)
    # Only paper statements may go in part, so this envelope's rule is lifted here.
    monkeypatch.setattr(print_mail, "partial_ok", lambda m: True)
    _hold(monkeypatch, w["lot_b"])
    print_mail.send(combined, actor=w["board"], category=w["postage"])
    assert _log(w, w["lot_b"], batch)["skipped"] and not _log(w, w["lot_a"], batch)["skipped"]
    with system_access("t"):
        held = HeldStatement.objects.get()
    print_mail.mark_held_mailed(held, actor=w["board"])
    row = _log(w, w["lot_b"], batch)
    assert row["by_hand"] == TODAY and not row["skipped"]


def test_one_of_a_homes_two_letters_held_back_is_shown(w, settings, monkeypatch):
    _live(w, settings)
    batch = _statements(w)
    real = papermail.letters(batch)
    index = next(x["index"] for x in real if x["lot"] == w["lot_b"])
    other = next(x["index"] for x in real if x["lot"] == w["lot_a"])
    _hold(monkeypatch, w["lot_b"])
    print_mail.send(batch, actor=w["board"], category=w["postage"])
    batch.groups[other]["lot"] = w["lot_b"].pk  # two addresses, one home
    with system_access("t"):
        row = ProviderMailing.objects.get(mailing=batch)
        held = HeldStatement.objects.get(group=index)
    left = paper_statements._left_behind
    assert left(batch, w["lot_b"].pk, (row, None)) == (True, None, False)
    print_mail.mark_held_mailed(held, actor=w["board"])
    # The other went through the service: mailed, not "mailed by hand".
    # The page gives both days (#553).
    assert left(batch, w["lot_b"].pk, (row, None)) == (False, TODAY, False)


# --- Marked as mailed by hand -----------------------------------------------------------------


def _held_with_fee(w):
    _fee()
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    mailing = paper_statements.prepare(actor=w["board"])
    group = next(i for i, g in enumerate(mailing.groups) if g["lot"] == w["lots"][2].pk)
    with system_access("t"):
        row = ProviderMailing.objects.create(mailing=mailing, live=True, sent_by=w["board"])
        held = HeldStatement.objects.create(
            provider_mailing=row, group=group, lot=w["lots"][2], reason="it is empty"
        )
    return mailing, held


def test_a_fee_that_cannot_be_charged_is_said_when_it_is_marked(
    fee_w,  # noqa: F811
    client,
    monkeypatch,
):
    mailing, held = _held_with_fee(fee_w)

    def refuse(**_kw):
        raise ledger.LedgerError("closed month")

    monkeypatch.setattr(ledger, "post_charge", refuse)
    client.force_login(fee_w["board"])
    url = reverse("paper_mail_held_mailed", args=[mailing.pk])
    page = client.post(url, {"held": held.pk}, follow=True).content.decode()
    assert "Marked as mailed by hand" in page and "could not be charged" in page
    event = AuditEvent.objects.get(action="mailing.held_statement_mailed")
    assert event.metadata["fees_not_charged"] == 1


def test_a_fee_that_is_charged_is_not_mentioned(fee_w, client):  # noqa: F811
    mailing, held = _held_with_fee(fee_w)
    client.force_login(fee_w["board"])
    url = reverse("paper_mail_held_mailed", args=[mailing.pk])
    page = client.post(url, {"held": held.pk}, follow=True).content.decode()
    assert "could not be charged" not in page
    assert paper_fee.charged_for(mailing)["cents"] == 200


def test_no_fee_is_suggested_for_a_home_sold_since(fee_w, client, monkeypatch):  # noqa: F811
    """SIR-3105, SIR-3136: the home's account is the buyer's now."""
    mailing, held = _held_with_fee(fee_w)
    monkeypatch.setattr(paper_fee, "_open_today", lambda *a: False)
    assert print_mail.mark_held_mailed(held, actor=fee_w["board"]) == 0
    assert paper_fee.charged_for(mailing)["cents"] == 0


def test_the_mark_and_its_audit_event_are_kept_together(fee_w, monkeypatch):  # noqa: F811
    _mailing, held = _held_with_fee(fee_w)
    monkeypatch.setattr(print_mail, "record_event", mock.Mock(side_effect=RuntimeError("audit")))
    with pytest.raises(RuntimeError):
        print_mail.mark_held_mailed(held, actor=fee_w["board"])
    with system_access("t"):
        assert not HeldStatementMark.objects.exists()
    assert paper_fee.charged_for(_mailing)["cents"] == 0


# --- Smaller ones -----------------------------------------------------------------------------


def test_each_envelope_knows_whether_its_own_address_needs_a_page(w, monkeypatch):
    mailings = [_letter(w, "Pool opening"), _letter(w, "Road work")]
    monkeypatch.setattr(print_mail, "provider", lambda: print_mail.POSTGRID)
    monkeypatch.setattr(
        print_mail,
        "service_letter",
        lambda m, x, **k: print_mail.ServiceLetter(b"", 1, x["lot"] != w["lot_b"]),
    )
    pages = {e.lot: e.address_page for e in combine.plan(mailings).envelopes}
    assert pages == {w["lot_a"]: False, w["lot_b"]: True}


@pytest.mark.parametrize("compact", [True, False], ids=["compact", "full"])
def test_a_very_long_board_contact_is_printed_whole(compact):
    who = (
        "Casey Morgan-Hillcrest, Board Secretary, 610-555-0100 weekdays from 9 to 5, "
        "board.of.directors@lakeview.example.org, or 9 Office Park, Anytown, PA 19380"
    )
    box = pdf.PreferEmailBox("example.org", audience="no_account", contact=who, compact=compact)
    room = pdf.PAGE_W - 2 * pdf.HOUSE_MARGIN
    for font, size, text, _step in box.lines()[1:]:
        assert pdf.fit_text(text, size, room, font == "/F2") == text
    assert who in " ".join(text for _f, _s, text, _step in box.lines())


@pytest.mark.parametrize("compact", [True, False], ids=["compact", "full"])
@pytest.mark.parametrize("audience", ["", "no_account"], ids=["account", "no_account"])
def test_a_very_long_portal_address_is_printed_whole(audience, compact):
    """#540: the line that says where to use the invitation letter's code."""
    from core.qr import matrix

    host = "w" * 63 + ".lakeview.example.org"
    box = pdf.PreferEmailBox(
        f"{host}/email",
        modules=() if audience else matrix(f"https://{host}/email"),
        invite=f"{host}/code",
        audience=audience,
        contact="board@lakeview.example.org",
        compact=compact,
    )
    room = pdf.PAGE_W - 2 * pdf.HOUSE_MARGIN - (box.qr_side + 12 if box.modules else 0)
    lines = box.lines()
    assert all(pdf.fit_text(x, size, room, font == "/F2") == x for font, size, x, _step in lines)
    assert f"{host}/code" in "".join(x for _f, _s, x, _step in lines)
