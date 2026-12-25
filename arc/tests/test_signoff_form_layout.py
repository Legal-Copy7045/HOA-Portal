"""The printed alteration request form (owner 2026-12-02): a clean two-column
form with tick boxes in columns, no objection option for neighbors, lines
inside the margins; and a paper answer only ever records an acknowledgement."""

import re

import pytest
from django.urls import reverse

from arc import form_pdf, signoffs
from arc.models import SignoffRequest, SignoffResponse
from arc.tests import test_signoffs
from community.models import Role
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db

w = test_signoffs.w  # the shared fixture
_reading = test_signoffs._reading


def _form(w):
    signoffs.prepare_signoffs(w["req"], actor=w["applicant"])
    return signoffs.signoff_form_pdf(w["req"])


def test_the_form_has_no_objection_option_and_tells_neighbors_where_to_object(w):
    text = pdf_text(_form(w))
    assert "ALTERATION REQUEST FORM" in text
    assert "object" not in text.replace(form_pdf.NEIGHBOR_NOTE, "").lower()
    assert "No objection" not in text and "[  ]" not in text
    note = "If you object, please say so in the owners' portal or contact the board."
    assert note in " ".join(text.split("\n"))
    assert "Right neighbor: Pat Paper" in text
    assert text.count("Reference: SO-") == 2


def _runs(data: bytes) -> list[str]:
    """Each piece of text as drawn (one Text item each)."""
    raw = data.decode("latin-1")
    return [re.sub(r"\\(.)", r"\1", r) for r in re.findall(r"\(((?:\\.|[^\\)])*)\) Tj", raw)]


def test_the_fields_are_a_label_and_value_table(w):
    runs = _runs(_form(w))
    # Label and value are separate pieces, never "label: value" run together.
    assert "Name of owner requesting approval" in runs
    assert "Approximate date to begin alteration" in runs
    assert w["req"].applicant.display_name in runs
    assert not any(r.startswith("1.  Name of owner") for r in runs)
    # Each tick-box option prints whole, as one piece.
    for option in ("Front", "Side", "Rear", "Other"):
        assert option in runs, option


def test_nothing_is_drawn_outside_the_margins(w):
    raw = _form(w).decode("latin-1")
    xs = [float(x) for x in re.findall(r"BT\n([\d.]+) [\d.]+ Td", raw)]
    assert xs and min(xs) >= form_pdf.LEFT - 0.5
    # The form's own rules and writing lines (drawn gray), all inside the margins.
    lines = re.findall(r"0\.5 G\n0\.5 w\n([\d.]+) [\d.]+ m\n([\d.]+) [\d.]+ l", raw)
    assert len(lines) > 10
    for x1, x2 in lines:
        for x in (float(x1), float(x2)):
            assert form_pdf.LEFT - 0.5 <= x <= form_pdf.RIGHT + 0.5


def test_sections_are_kept_together(w):
    data = _form(w).decode("latin-1")
    pages = re.findall(r"stream\n(.*?)\nendstream", data, re.S)
    by_page = [_runs(p.encode("latin-1")) for p in pages]
    for heading, first in (
        ("Conditions", "In order for this review"),
        ("Additional information", "The plans and photos uploaded"),
    ):
        page = next(p for p in by_page if heading in p)
        assert any(r.startswith(first) for r in page), heading
    # Item 8's heading is on the page of the first neighbor's block.
    page = next(p for p in by_page if any(r.startswith("Signature of the nearest") for r in p))
    assert any(r.startswith("Left neighbor") for r in page)


def test_a_long_scope_flows_with_its_heading(w):
    req = w["req"]
    type(req).objects.unscoped("t").filter(pk=req.pk).update(description="Rail. " * 300)
    req.refresh_from_db()
    text = pdf_text(signoffs.signoff_form_pdf(req))
    assert "Scope of alteration" in text and "Page 2 of" in text


def test_the_board_can_not_record_an_objection_from_paper(w):
    signoffs.prepare_signoffs(w["req"], actor=w["applicant"])
    with system_access("t"):
        signoff = SignoffRequest.objects.get(lot=w["paper_lot"])
    manager = make_member(roles=[Role.MANAGER])
    for channel in ("paper", "ai"):
        with pytest.raises(signoffs.SignoffError, match="owners' portal or to the board"):
            signoffs.respond(
                signoff,
                position="objected",
                signer_name="Pat Paper",
                channel=channel,
                actor=SYSTEM if channel == "ai" else manager,
            )
    with system_access("t"):
        assert not SignoffResponse.objects.filter(signoff=signoff).exists()


def test_the_paper_form_in_the_portal_records_an_acknowledgement(client, w):
    signoffs.prepare_signoffs(w["req"], actor=w["applicant"])
    with system_access("t"):
        signoff = SignoffRequest.objects.get(lot=w["paper_lot"])
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert 'name="position"' not in page.split("Enter a paper acknowledgment")[1]
    client.post(
        reverse("arc_signoff_action", args=[w["req"].pk, "paper"]),
        {"signoff": signoff.pk, "position": "objected", "signer_name": "Pat Paper"},
    )
    with system_access("t"):
        answer = SignoffResponse.objects.get(signoff=signoff)
    assert answer.position == "acknowledged" and answer.channel == "paper"


def test_an_objection_marked_on_an_older_form_is_flagged_not_recorded(w, settings, client):
    from community import services as community

    community.set_rule(
        key="arc.signoff_auto_confirm", value="true", citation="Board resolution", actor=SYSTEM
    )
    reading = _reading(
        w,
        settings,
        lambda w: [
            {
                "lot": w["paper_lot"],
                "signer_name": "Pat Paper",
                "confidence": 97,
                "objection_marked": True,
            }
        ],
    )
    proposal = reading.proposals.get()
    assert proposal.state == "pending"  # never confirmed automatically
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert 'data-testid="objection-marked"' in page
    response = signoffs.confirm_proposal(proposal, actor=w["board"])
    assert response.position == "acknowledged"  # never "no objection" (BUG-001)


def test_the_reader_asks_for_signatures_not_positions():
    from core import ai

    assert "position" not in ai.SCHEMA["items"]["properties"]
    assert "objection_marked" in ai.SCHEMA["items"]["properties"]


def test_a_form_without_neighbors_has_blank_blocks_and_no_objection(w):
    with system_access("t"):
        SignoffRequest.objects.filter(arc_request=w["req"]).update(state="withdrawn")
    text = pdf_text(signoffs.signoff_form_pdf(w["req"]))
    assert "Left neighbor: name and address" in text
    assert "Right neighbor: name and address" in text
    assert "object" not in text.replace(form_pdf.NEIGHBOR_NOTE, "").lower()


def test_files_in_the_portal_are_not_said_to_be_attached_to_the_paper(w):
    """Owner 2026-12-04 ("Enclosures by letter"): a copy without the plans and
    photos (the mailed one) never says they are attached; it says where they are."""
    text = " ".join(pdf_text(_form(w)).split())
    assert "attached" not in text and "Attachment 1" not in text
    assert "not printed with this copy" in text and "sign in to the owners' portal" in text
