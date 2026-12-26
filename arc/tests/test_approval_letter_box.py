"""Owner 2026-12-24 ("Make the Please Acknowledge part more obvious"): an
approval's letter asks for the acknowledgment in a box right under the
decision, with a QR code, once, on one sheet in every layout. A letter of an
approval from before the box prints as it was sent."""

from __future__ import annotations

import io
import os
import re

import pytest
from pypdf import PdfReader

from arc import approval_notice as an
from arc import services
from arc.models import ArcState, DecisionNotice
from arc.tests import test_arc
from community.models import CommunityProfile
from core import pdf
from core.qr import matrix
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db

w = test_arc.w
OLD = "Please acknowledge this approval on the request in the owner portal"
LAYOUTS = (pdf.PLAIN, pdf.WINDOW, pdf.STAMPED)


@pytest.fixture(autouse=True)
def _site(settings):
    settings.PORTAL_BASE_URL = "https://www.example.org"
    profile = CommunityProfile.get()
    profile.legal_name = "Oak Creek Farms Homeowners Association"
    profile.save()


def _decide(w, outcome=ArcState.APPROVED, **kw):
    req = test_arc.submitted(w)
    if outcome == ArcState.DENIED:
        kw.setdefault("citation", "Declaration § 9.3")
    decision = services.decide(req, outcome=outcome, actor=w["reviewer"], **kw)
    req.refresh_from_db()
    return req, decision


def _letter(req, decision, layout=pdf.PLAIN) -> bytes:
    with pdf.layout(layout):
        data = services.decision_letter(req, decision, private_address=True)
    if out := os.environ.get("LETTER_SAMPLES"):
        name = os.environ["PYTEST_CURRENT_TEST"].split("::")[-1].split(" ")[0]
        with open(os.path.join(out, re.sub(r"\W+", "_", f"{name}-{layout}") + ".pdf"), "wb") as f:
            f.write(data)
    return data


def _text(data: bytes) -> str:
    return " ".join(pdf_text(data).split())


def _pages(data: bytes) -> int:
    return len(PdfReader(io.BytesIO(data)).pages)


def _ops(data: bytes) -> str:
    return PdfReader(io.BytesIO(data)).pages[0].get_contents().get_data().decode("latin-1")


@pytest.mark.parametrize(
    ("outcome", "conditions"),
    [(ArcState.APPROVED, ""), (ArcState.APPROVED_WITH_CONDITIONS, "Black aluminum only")],
)
def test_the_box_is_right_under_the_decision_and_said_once(w, outcome, conditions):
    req, decision = _decide(w, outcome, conditions=conditions, reasons="Matches the plans")
    text = _text(_letter(req, decision))
    assert text.count(an.LETTER_ACK_TITLE) == 1 and OLD not in text
    assert text.lower().count("acknowledge") == 2  # the title, and the button's name
    assert "sign in at example.org and press Acknowledge Approval" in text
    order = ["Decision:", an.LETTER_ACK_TITLE, *(["Conditions:"] if conditions else [])]
    order += ["Reasons:", an.HEADING, "Sincerely,"]
    places = [text.index(x) for x in order]
    assert places == sorted(places)


def test_a_denial_has_no_box(w):
    req, decision = _decide(w, ArcState.DENIED, reasons="Too tall")
    assert "acknowledge" not in _text(_letter(req, decision)).lower()


def test_a_letter_from_before_the_box_prints_as_it_was_sent(w):
    req, decision = _decide(w)
    notice = an.notice_for(decision)
    assert notice.ack_box is True  # every new approval
    assert DecisionNotice._meta.get_field("ack_box").default is False  # the earlier ones
    notice.ack_box = False
    real, an.notice_for = an.notice_for, lambda d: notice
    try:
        text = _text(_letter(req, decision))
    finally:
        an.notice_for = real
    assert an.LETTER_ACK_TITLE not in text
    assert f"{OLD} at example.org (Acknowledge Approval) before you start the work." in text
    assert text.index(an.HEADING) < text.index(OLD) < text.index("Sincerely,")
    assert "scan the code with your phone" in text  # the email box keeps its own code


def test_the_code_opens_the_acknowledgment_and_is_the_only_one(w):
    req, decision = _decide(w)
    box = an.letter_box(req)
    # The normal page behind the sign-in: no token, no query.
    assert box.modules == matrix(f"https://www.example.org/arc/{req.pk}/#approval-notice")
    ops = _ops(_letter(req, decision))
    white = re.findall(r"1 g\n[\d.]+ [\d.]+ ([\d.]+) ([\d.]+) re\nf", ops)
    assert white == [(pdf._num(box.qr_side),) * 2]  # one symbol on the sheet (D-ONE-QR)


def test_the_boards_own_wording_keeps_the_step_once(w):
    an.save(text="{association} approves the look only.", citation="Res. 1", actor=w["board"])
    text = _text(_letter(*_decide(w)))
    assert "approves the look only." in text
    assert text.count(an.LETTER_ACK_TITLE) == 1 and OLD not in text


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("reasons", ["Fine", "Matches the approved plans and colors. " * 25])
def test_one_sheet_and_a_clear_address_area_in_every_layout(w, layout, reasons):
    req, decision = _decide(w, reasons=reasons)
    data = _letter(req, decision, layout)
    assert _pages(data) == 1
    text = _text(data)
    assert an.LETTER_ACK_TITLE in text and "Sincerely," in text
    rects = re.findall(r"1\.6 w\n([\d.]+) ([\d.]+) ([\d.]+) ([\d.]+) re", _ops(data))
    assert rects
    top = max(float(y) + float(h) for _x, y, _w, h in rects)
    if layout != pdf.PLAIN:  # the envelope's window, or the service's own address area
        assert pdf.PAGE_H - top > pdf.ZONE_BOTTOM


def test_a_letter_too_long_for_the_code_keeps_the_words(w):
    box = ("action", an.letter_box(test_arc.submitted(w)))
    with pdf.tightened(pdf._TIGHT_STEPS[-1]):
        # The first length that no longer fits with the code.
        paragraphs = next(
            p
            for n in range(20, 400)
            if pdf.page_count(p := [("para", "Matches the approved plans and colors. " * n), box])
            > 1
        )
    data = pdf.fit_one_page(paragraphs)
    text = _text(data)
    assert _pages(data) == 1 and an.LETTER_ACK_TITLE in text
    assert "Sign in at example.org and press Acknowledge Approval" in text
    assert "Scan the code" not in text


def test_a_home_without_an_account_is_told_how_to_get_one(w, monkeypatch):
    req, decision = _decide(w)
    monkeypatch.setattr(pdf, "home_audience", lambda lot: pdf.PE_NO_ACCOUNT)
    monkeypatch.setattr(pdf, "invite_address", lambda: "example.org/invite")
    assert "invitation letter's code at example.org/invite." in _text(_letter(req, decision))
    monkeypatch.setattr(pdf, "invite_address", lambda: "")
    monkeypatch.setattr(pdf, "board_contact", lambda: "board@example.org")
    assert "Ask for your invitation first: board@example.org." in _text(_letter(req, decision))
    monkeypatch.setattr(pdf, "board_contact", lambda: "")
    assert "Ask the board for your invitation first." in _text(_letter(req, decision))


def test_the_box_is_black_on_white(w):
    ops = pdf._prefer_email_ops(an.letter_box(_decide(w)[0]), 54, 500, 504)
    text = "\n".join(ops)
    assert "1.6 w" in text and "0 G" in text  # a heavy black rule
    assert not re.search(r"\b(rg|RG|k|K)\b", text)  # no color to lose on a B&W printer
    assert set(re.findall(r"([\d.]+) g\b", text)) == {"0", "1"}  # black, and the code's white


def test_no_box_when_an_earlier_approval_with_the_same_wording_was_acknowledged(w):
    from arc.tests.test_approval_acknowledgement import _ack
    from arc.tests.test_permit_approval import _upload

    # As before D-ARC-RETURN: the conditional approval was a decision of its own.
    req, _ = _decide(w, ArcState.APPROVED_PENDING_PERMIT, conditions="Township permit")
    first = services._record_decision(
        req,
        outcome=ArcState.APPROVED_PENDING_PERMIT,
        reasons="",
        conditions="Township permit",
        citation="",
        actor=w["reviewer"],
    )
    before = _text(_letter(req, first))
    _ack(req, w["owner"])
    assert _text(_letter(req, first)) == before and an.LETTER_ACK_TITLE in before
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    text = _text(_letter(req, final))
    assert an.HEADING in text and an.LETTER_ACK_TITLE not in text and OLD not in text
    assert "scan the code with your phone" in text  # the email box has its code again
