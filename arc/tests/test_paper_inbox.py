"""0.71.0 part D: paper ARC forms through the association inbox.

The printed form's reference (large type, QR code, the inbox address and the
instructions), matching by subject, text or QR code, triage for anything
else, the reviewer's check before anything counts (scoped; never the
requesting owner, a recused person, the manager or the person who emailed
it), audit, and outside input that never stops the Inbox. Fictional data only.
"""

from __future__ import annotations

import base64
import datetime
import io

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from arc import paper, paper_qr, signoffs
from arc import services as arc
from arc.models import (
    ArcPaperCheck,
    ArcPaperReference,
    ArcPaperScan,
    PaperFormKind,
    PaperScanState,
    SignoffChannel,
    SignoffRequest,
    SignoffResponse,
    SignoffState,
)
from arc.signoff_views import SIGNED_FORM
from audit.models import AuditEvent
from comms import inbox, inbox_reader
from comms.models import (
    InboundEmail,
    InboxAction,
    InboxActionKind,
    InboxState,
    InboxTopicAddress,
    InboxTopicKind,
)
from comms.tests.fake_imap import FakeMailbox
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, days_ago, make_member
from core import features
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from documents.attachments import attachments_for

pytestmark = pytest.mark.django_db

DOMAIN = "oakcreek.example"
REPLY = f"board@{DOMAIN}"
ARC_ADDR = f"arc@{DOMAIN}"
NEIGHBOR_ADDR = "pat.paper@mail.example"
REVIEWER_ADDR = "robin.reviewer@mail.example"
AUTH_OK = (
    "mx.mailhost.example; spf=pass smtp.mailfrom={d}; dkim=pass header.d={d}; "
    "dmarc=pass header.from={d}"
)


# --- Fixtures --------------------------------------------------------------------------------


@pytest.fixture
def w(settings, monkeypatch):
    from core import credential_checks

    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    settings.INBOX_IMAP_HOST = "imap.mailhost.example"
    settings.INBOX_IMAP_PORT = 993
    settings.INBOX_IMAP_USER = REPLY
    settings.INBOX_IMAP_PASSWORD = "fictional-password"  # nosec B105 (test only)
    settings.INBOX_IMAP_FOLDER = "INBOX"
    settings.INBOX_REPLY_ADDRESS = REPLY
    settings.INBOX_AUTHSERV_ID = "mx.mailhost.example"
    features.set_feature(inbox.FEATURE, True, actor=SYSTEM)
    with system_access("test"):
        InboxTopicAddress.objects.create(
            local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
        )
    applicant_lot, left_lot, right_lot, far_lot = (LotFactory() for _ in range(4))
    board = make_member(board=True)
    applicant = make_member(lots=[applicant_lot])
    left_owner = make_member(lots=[left_lot])
    paper_person = community.record_person(
        display_name="Pat Paper", email=NEIGHBOR_ADDR, actor=SYSTEM
    )
    community.record_ownership(
        person=paper_person, lot=right_lot, start_date=days_ago(400), actor=SYSTEM
    )
    signoffs.set_neighbors(applicant_lot, left=left_lot, right=right_lot, actor=board)
    req = arc.create_request(
        lot=applicant_lot, title="Rear fence", description="4 ft aluminum", actor=applicant
    )
    signoffs.prepare_signoffs(req, actor=applicant)
    arc.ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state="neighbors")
    req.refresh_from_db()
    with system_access("t"):
        right = SignoffRequest.objects.get(arc_request=req, lot=right_lot)
        left = SignoffRequest.objects.get(arc_request=req, lot=left_lot)
        SignoffRequest.objects.filter(pk__in=[right.pk, left.pk]).update(sent_at=timezone.now())
    return {
        "board": board,
        "board2": make_member(board=True),
        "reviewer": make_member(roles=[Role.ARC_REVIEWER], email=REVIEWER_ADDR),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        # An ARC reviewer who owns the left neighbor's home: recused.
        "recused_reviewer": make_member(lots=[left_lot], roles=[Role.ARC_REVIEWER]),
        "applicant": applicant,
        "left_owner": left_owner,
        "outsider": make_member(lots=[far_lot]),
        "req": req,
        "right": right,
        "left": left,
        "applicant_lot": applicant_lot,
        "far_lot": far_lot,
    }


def qr_png(text: str, scale: int = 6) -> bytes:
    import segno

    buf = io.BytesIO()
    segno.make(text, error="m", micro=False).save(buf, kind="png", scale=scale, border=4)
    return buf.getvalue()


def png_bytes(size=(40, 40)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", size, 255).save(buf, "PNG")
    return buf.getvalue()


def pdf_of_image(png: bytes) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.open(io.BytesIO(png)).convert("RGB").save(buf, "PDF")
    return buf.getvalue()


_n = iter(range(1, 100_000))


def raw_email(
    *,
    to=ARC_ADDR,
    sender=NEIGHBOR_ADDR,
    subject="Signed form",
    body="Here is the signed form.",
    files=(),
    date="Thu, 03 Dec 2026 10:00:00 -0500",
) -> bytes:
    domain = sender.rpartition("@")[2]
    n = next(_n)
    lines = [
        f"Authentication-Results: {AUTH_OK.format(d=domain)}",
        "Received: from mail.example by mx.mailhost.example; Thu, 03 Dec 2026 10:00:01 -0500",
        f"From: Pat Paper <{sender}>",
        f"To: {to}",
        f"Subject: {subject}",
        f"Date: {date}",
        f"Message-ID: <paper{n}@mail.example>",
        "MIME-Version: 1.0",
    ]
    if not files:
        lines += ["Content-Type: text/plain; charset=utf-8", "", body]
        return "\r\n".join(lines).encode()
    parts = [f"--b\r\nContent-Type: text/plain\r\n\r\n{body}\r\n"]
    for name, ctype, data in files:
        encoded = base64.b64encode(data).decode()
        parts.append(
            f"--b\r\nContent-Type: {ctype}\r\nContent-Transfer-Encoding: base64\r\n"
            f'Content-Disposition: attachment; filename="{name}"\r\n\r\n{encoded}\r\n'
        )
    lines += ['Content-Type: multipart/mixed; boundary="b"', ""]
    return ("\r\n".join(lines) + "\r\n" + "".join(parts) + "--b--\r\n").encode()


def deliver(*raws) -> dict:
    box = FakeMailbox()
    for raw in raws:
        box.deliver(raw)
    return inbox_reader.poll(factory=box.factory())


def emails():
    with system_access("t"):
        return list(InboundEmail.objects.order_by("pk"))


def scans():
    with system_access("t"):
        return list(ArcPaperScan.objects.order_by("pk"))


def ref_of(w) -> str:
    return paper.reference_for_request(w["req"]).text


def scan_png(w):
    return [("form.png", "image/png", png_bytes())]


def received(w, **kw):
    """One emailed form with the reference in the subject, matched."""
    kw.setdefault("subject", f"Signed form {ref_of(w)}")
    kw.setdefault("files", scan_png(w))
    deliver(raw_email(**kw))
    found = scans()
    assert len(found) == 1
    return found[-1]


# --- The printed form ------------------------------------------------------------------------


def test_the_printed_form_carries_the_reference_qr_address_and_instructions(w):
    text = pdf_text(signoffs.signoff_form_pdf(w["req"]))
    ref = ref_of(w)
    assert ref.startswith(f"ARC-{w['req'].pk}-") and len(ref.rsplit("-", 1)[1]) == 8
    assert ref in text
    assert ARC_ADDR in text  # the ARC topic address, else the reply address
    assert "scan or photograph" in text and "in the subject" in text
    assert "answer online" in text and "/signoffs/" in text
    # The QR code holds exactly the reference.
    block = paper.form_paper_block(paper.reference_for_request(w["req"]))
    from core.qr import matrix

    assert block["qr"] == matrix(ref)
    # A reprint carries the same reference (forms already mailed still match).
    signoffs.signoff_form_pdf(w["req"])
    with system_access("t"):
        assert ArcPaperReference.objects.filter(arc_request=w["req"]).count() == 1


def test_without_the_inbox_the_form_gives_no_email_address(w, settings):
    features.set_feature(inbox.FEATURE, False, actor=SYSTEM)
    text = pdf_text(signoffs.signoff_form_pdf(w["req"]))
    assert ref_of(w) in text and ARC_ADDR not in text and "@" + DOMAIN not in text


def test_the_reference_is_append_only(w):
    ref = paper.reference_for_request(w["req"])
    with pytest.raises(AppendOnlyError):
        ref.save()
    with system_access("t"), pytest.raises(AppendOnlyError):
        ArcPaperReference.objects.filter(pk=ref.pk).update(code="AAAAAAAA")


def test_the_qr_on_a_rendered_reference_decodes_back():
    assert paper_qr.qr_texts(qr_png("ARC-7-ABCDEFGH"), "image/png") == ["ARC-7-ABCDEFGH"]
    pdf_bytes = pdf_of_image(qr_png("ARC-7-ABCDEFGH"))
    assert paper_qr.qr_texts(pdf_bytes, "application/pdf") == ["ARC-7-ABCDEFGH"]


# --- Matching --------------------------------------------------------------------------------


def test_a_reference_in_the_subject_files_it_on_the_request_but_counts_nothing(w):
    scan = received(w)
    assert scan.arc_request_id == w["req"].pk and scan.found_in == "subject"
    email = emails()[0]
    assert inbox.current_state(email) == InboxState.FILED
    with system_access("t"):
        action = InboxAction.objects.get(email=email, kind=InboxActionKind.ARC_PAPER)
        # Nothing counts from an unread scan.
        assert not SignoffResponse.objects.filter(signoff__arc_request=w["req"]).exists()
    assert action.subject_kind == "arc" and action.subject_id == w["req"].pk
    assert paper.waiting_count(w["req"]) == 1
    event = AuditEvent.objects.get(action="arc.paper_received")
    assert event.metadata["found_in"] == "subject" and NEIGHBOR_ADDR not in str(event.metadata)


def test_a_reference_in_the_text_matches(w):
    scan = received(w, subject="Form", body=f"Signed, reference {ref_of(w).lower()} thanks")
    assert scan.found_in == "text"


@pytest.mark.parametrize("kind", ["png", "pdf"])
def test_a_reference_in_the_qr_code_of_the_scan_matches(w, kind):
    image = qr_png(ref_of(w))
    files = (
        [("scan.png", "image/png", image)]
        if kind == "png"
        else [("scan.pdf", "application/pdf", pdf_of_image(image))]
    )
    scan = received(w, subject="Signed form", body="See attached.", files=files)
    assert scan.found_in == "qr"


def test_a_wrong_code_goes_to_triage(w):
    ref = ref_of(w)
    wrong = ref[:-1] + ("B" if ref[-1] != "B" else "C")
    deliver(raw_email(subject=f"Form {wrong}", files=scan_png(w)))
    assert scans() == []
    assert inbox.current_state(emails()[0]) == InboxState.INBOX
    assert AuditEvent.objects.get(action="arc.paper_unmatched").metadata["reason"] == "wrong_code"


def test_a_guessed_reference_for_another_request_goes_to_triage(w):
    other_lot = w["far_lot"]
    other = arc.create_request(lot=other_lot, title="Shed", description="8x10", actor=w["outsider"])
    paper.reference_for_request(other)
    # The first request's code with the other request's number.
    code = ref_of(w).rsplit("-", 1)[1]
    deliver(raw_email(subject=f"ARC-{other.pk}-{code}", files=scan_png(w)))
    assert scans() == []


def test_two_different_references_are_ambiguous_and_go_to_triage(w):
    other = arc.create_request(
        lot=w["far_lot"], title="Shed", description="8x10", actor=w["outsider"]
    )
    two = f"{ref_of(w)} and {paper.reference_for_request(other).text}"
    deliver(raw_email(subject=two, files=scan_png(w)))
    assert scans() == []
    assert AuditEvent.objects.get(action="arc.paper_unmatched").metadata["reason"] == "ambiguous"


def test_a_plain_request_number_is_not_a_reference(w):
    deliver(raw_email(subject=f"About ARC-{w['req'].pk} FOLLOWUP", files=scan_png(w)))
    assert scans() == []
    assert not AuditEvent.objects.filter(action="arc.paper_unmatched").exists()


def test_without_a_clean_file_it_is_never_filed(w, monkeypatch):
    from documents import scanning
    from documents.models import ScanResult

    monkeypatch.setattr(
        scanning, "scan", lambda f: scanning.ScanOutcome(ScanResult.INFECTED, "clamd")
    )
    deliver(raw_email(subject=f"Form {ref_of(w)}", files=scan_png(w)))
    assert scans() == []
    assert inbox.current_state(emails()[0]) == InboxState.INBOX
    assert AuditEvent.objects.get(action="arc.paper_unmatched").metadata["reason"] == (
        "no_clean_file"
    )


def test_a_form_for_a_withdrawn_request_goes_to_triage(w):
    ref = ref_of(w)
    arc.ArcRequest.objects.unscoped("t").filter(pk=w["req"].pk).update(state="withdrawn")
    deliver(raw_email(subject=ref, files=scan_png(w)))
    assert scans() == []


def test_the_email_date_header_drives_nothing(w):
    scan = received(w, date="Mon, 01 Jan 1990 00:00:00 +0000")
    assert abs((scan.created_at - timezone.now()).total_seconds()) < 120


# --- Outside input never stops the Inbox ------------------------------------------------------


def test_bad_qr_bad_files_and_huge_images_never_stop_the_inbox(w, monkeypatch):
    monkeypatch.setattr(paper_qr, "MAX_PIXELS", 10_000)  # 100 x 100
    huge = png_bytes((400, 400))
    broken_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200  # passes the type check, not a picture
    broken_pdf = b"%PDF-1.4\n%garbage\n" + b"\x00" * 300
    result = deliver(
        raw_email(files=[("big.png", "image/png", huge)]),
        raw_email(files=[("broken.png", "image/png", broken_png)]),
        raw_email(files=[("broken.pdf", "application/pdf", broken_pdf)]),
        raw_email(subject=f"Signed {ref_of(w)}", files=scan_png(w)),
    )
    assert result["state"] == "ok" and result["failed"] == 0 and result["held"] == 4
    assert len(scans()) == 1  # the last one still matched
    assert paper_qr.qr_texts(huge, "image/png") == []
    assert paper_qr.qr_texts(b"x" * (paper_qr.MAX_BYTES + 1), "image/png") == []


def test_an_error_while_matching_leaves_the_email_in_the_inbox(w, monkeypatch):
    def boom(email):
        raise RuntimeError("matcher broke")

    monkeypatch.setattr(paper, "from_inbox", boom)
    result = deliver(raw_email(subject=ref_of(w), files=scan_png(w)), raw_email())
    assert result["state"] == "ok" and result["held"] == 2
    assert all(inbox.current_state(e) == InboxState.INBOX for e in emails())


def test_long_text_and_many_references_are_bounded(w):
    noise = " ".join(f"ARC-{i}-ABCDEFGH" for i in range(50_000, 50_100))
    found = paper.candidates_in(noise, "text")
    assert len(found) == paper.MAX_CANDIDATES
    assert paper.candidates_in("x" * 100_000 + ref_of(w), "text") == []  # past the limit


# --- The reviewer's check --------------------------------------------------------------------


def _rows(w, **kw):
    row = {"signoff_id": w["right"].pk, "signer_name": "Pat Paper", "signed_on": ""}
    row.update(kw)
    return [paper.Row(**row)]


def test_a_reviewer_confirms_and_only_then_it_counts(w):
    scan = received(w)
    check = paper.confirm(scan, w["reviewer"], _rows(w, comment="Fine by me"))
    with system_access("t"):
        response = SignoffResponse.objects.get(signoff=w["right"])
        w["right"].refresh_from_db()
    assert response.position == SignoffState.ACKNOWLEDGED  # never "no objection"
    assert response.channel == SignoffChannel.PAPER and response.recorded_by == w["reviewer"]
    assert response.comment == "Fine by me" and response.signed_on == timezone.localdate()
    assert w["right"].state == SignoffState.ACKNOWLEDGED
    evidence = attachments_for(w["req"]).get(pk=check.evidence_attachment_id)
    assert evidence.label == SIGNED_FORM and response.evidence_attachment_id == evidence.pk
    assert check.outcome == PaperScanState.CONFIRMED and paper.waiting_count(w["req"]) == 0
    event = AuditEvent.objects.get(action="arc.paper_confirmed")
    assert event.actor == w["reviewer"] and event.metadata["acknowledged"] == 1
    assert AuditEvent.objects.filter(action="arc.signoff_answered").exists()
    with pytest.raises(AppendOnlyError):
        check.save()


def test_an_objection_written_on_the_form_is_flagged_not_counted_as_objection(w, monkeypatch):
    scan = received(w)
    told = []
    monkeypatch.setattr("arc.notify.late_acknowledgement", lambda req, **kw: told.append(kw))
    # Whatever the order of the rows, the request goes on after the last of them:
    # the committee gets it with the objection, not an email about a new one.
    clean = _rows(w, signoff_id=w["left"].pk, signer_name="Lee Left")
    paper.confirm(scan, w["board"], clean + _rows(w, objection=True))
    w["req"].refresh_from_db()
    assert w["req"].state == "submitted" and told == []
    rows = {r.pk: r for r in signoffs.summary(w["req"])["rows"]}
    assert rows[w["right"].pk].objection_marked
    assert rows[w["right"].pk].state == SignoffState.ACKNOWLEDGED
    assert AuditEvent.objects.filter(action="arc.signoff_objection_marked").exists()


def test_a_form_is_checked_once(w):
    scan = received(w)
    paper.confirm(scan, w["reviewer"], _rows(w))
    with pytest.raises(paper.PaperError):
        paper.confirm(scan, w["board"], _rows(w))


def test_nobody_makes_it_count_alone_from_their_own_email(w):
    scan = received(w, sender=REVIEWER_ADDR)
    with pytest.raises(paper.PaperError):
        paper.confirm(scan, w["reviewer"], _rows(w))
    assert AuditEvent.objects.get(action="arc.paper_check_refused").metadata["reason"] == (
        "own_email"
    )
    # Another reviewer or board member checks it.
    paper.confirm(scan, w["board"], _rows(w))


@pytest.mark.parametrize("who", ["manager", "auditor", "applicant", "left_owner", "outsider"])
def test_only_reviewers_and_the_board_may_check(w, who):
    scan = received(w)
    with pytest.raises(PermissionDenied):
        paper.confirm(scan, w[who], _rows(w))


def test_a_recused_reviewer_may_not_check(w):
    scan = received(w)
    with pytest.raises(PermissionDenied):
        paper.confirm(scan, w["recused_reviewer"], _rows(w))
    assert AuditEvent.objects.filter(action="policy.own_matter_refused").exists()


def test_the_requesting_owner_on_the_board_may_not_check_their_own(w):
    # A board member who is the applicant (own matter, core.conflicts).
    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    req = arc.create_request(lot=lot, title="Deck", description="Cedar", actor=board_owner)
    ref = paper.reference_for_request(req).text
    deliver(raw_email(subject=ref, files=scan_png(w)))
    scan = scans()[-1]
    assert not paper.may_check(board_owner, req)
    with pytest.raises(PermissionDenied):
        paper.keep_only(scan, board_owner)


def test_bad_rows_are_refused_before_anything_is_recorded(w):
    scan = received(w)
    tomorrow = timezone.localdate() + datetime.timedelta(days=1)
    for rows in (
        [],
        _rows(w, signer_name=""),
        _rows(w, signed_on=tomorrow.isoformat()),
        _rows(w, signed_on="not a date"),
        _rows(w, signoff_id=999_999),
    ):
        with pytest.raises(paper.PaperError):
            paper.confirm(scan, w["reviewer"], rows)
    with system_access("t"):
        assert not SignoffResponse.objects.filter(signoff__arc_request=w["req"]).exists()
        assert not ArcPaperCheck.objects.exists()


def test_keep_only_records_nothing(w):
    scan = received(w)
    check = paper.keep_only(scan, w["reviewer"], note="Owner's own pages")
    assert check.outcome == PaperScanState.FILED
    assert attachments_for(w["req"]).filter(label=SIGNED_FORM).count() == 1
    with system_access("t"):
        assert not SignoffResponse.objects.filter(signoff__arc_request=w["req"]).exists()


def test_return_to_the_inbox(w):
    scan = received(w)
    with pytest.raises(paper.PaperError):
        paper.return_to_inbox(scan, w["reviewer"], note="")
    paper.return_to_inbox(scan, w["reviewer"], note="Another street's form")
    assert inbox.current_state(scan.email) == InboxState.INBOX
    assert not attachments_for(w["req"]).filter(label=SIGNED_FORM).exists()
    assert AuditEvent.objects.filter(action="arc.paper_returned").exists()


# --- Pages -----------------------------------------------------------------------------------


def test_the_owner_sees_the_status_and_no_check_form(client, w):
    received(w)
    client.force_login(w["applicant"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert "Paper form received, being checked" in page
    assert 'data-testid="paper-confirm-form"' not in page


def test_the_reviewer_checks_on_the_request_page(client, w):
    scan = received(w)
    client.force_login(w["reviewer"])
    page = client.get(reverse("arc_detail", args=[w["req"].pk])).content.decode()
    assert 'data-testid="paper-confirm-form"' in page
    assert "Paper form received, check it" in page
    file_id = scan.attachment_ids[0]
    got = client.get(reverse("arc_paper_file", args=[w["req"].pk, scan.pk, file_id]))
    assert got.status_code == 200 and got["Cache-Control"] == "private, no-store"
    url = reverse("arc_paper_check", args=[w["req"].pk, scan.pk, "confirm"])
    response = client.post(
        url,
        {
            "signoff": [str(w["right"].pk)],
            f"name_{w['right'].pk}": "Pat Paper",
            f"signed_on_{w['right'].pk}": timezone.localdate().isoformat(),
        },
    )
    assert response.status_code == 302
    with system_access("t"):
        assert SignoffResponse.objects.filter(signoff=w["right"]).count() == 1


@pytest.mark.parametrize("outcome", ["return", "keep"])
def test_the_scan_file_is_served_only_while_it_waits_for_its_check(client, w, outcome):
    """Security review 0.71.0: once checked, the email's files are no longer
    served through the request: a form returned to the Inbox was not for this
    request (its files are the Inbox's to show), and a kept or confirmed one
    lives on the request as its signed form."""
    scan = received(w)
    file_url = reverse("arc_paper_file", args=[w["req"].pk, scan.pk, scan.attachment_ids[0]])
    client.force_login(w["reviewer"])
    assert client.get(file_url).status_code == 200
    if outcome == "return":
        paper.return_to_inbox(scan, w["board"], note="Another street's form")
    else:
        paper.keep_only(scan, w["board"])
    assert client.get(file_url).status_code == 404


@pytest.mark.parametrize("who", ["applicant", "left_owner", "outsider", "manager", "auditor"])
def test_check_and_file_pages_refuse_everyone_else(client, w, who):
    scan = received(w)
    client.force_login(w[who])
    file_url = reverse("arc_paper_file", args=[w["req"].pk, scan.pk, scan.attachment_ids[0]])
    assert client.get(file_url).status_code in (403, 404)
    url = reverse("arc_paper_check", args=[w["req"].pk, scan.pk, "confirm"])
    assert client.post(url, {"signoff": [str(w["right"].pk)]}).status_code in (403, 404)
    with system_access("t"):
        assert not SignoffResponse.objects.filter(signoff__arc_request=w["req"]).exists()


def test_a_recused_reviewer_gets_no_form_and_no_file(client, w):
    scan = received(w)
    client.force_login(w["recused_reviewer"])
    file_url = reverse("arc_paper_file", args=[w["req"].pk, scan.pk, scan.attachment_ids[0]])
    assert client.get(file_url).status_code == 404
    url = reverse("arc_paper_check", args=[w["req"].pk, scan.pk, "keep"])
    assert client.post(url, {}).status_code in (403, 404)


def test_the_scan_must_belong_to_the_request_in_the_address(client, w):
    scan = received(w)
    other = arc.create_request(
        lot=w["far_lot"], title="Shed", description="8x10", actor=w["outsider"]
    )
    client.force_login(w["reviewer"])
    url = reverse("arc_paper_file", args=[other.pk, scan.pk, scan.attachment_ids[0]])
    assert client.get(url).status_code == 404


def test_my_items_asks_reviewers_to_check(client, w):
    received(w)
    from core.my_items import items_for

    titles = [i.title for i in items_for(w["reviewer"])]
    assert any("Paper form received" in t for t in titles)
    assert not any("Paper form received" in t for t in [i.title for i in items_for(w["manager"])])


# --- Blank paper applications ----------------------------------------------------------------


def test_staff_print_a_blank_application_and_owners_cannot(client, w):
    client.force_login(w["applicant"])
    assert client.get(reverse("arc_paper_application")).status_code == 403
    client.force_login(w["manager"])
    assert client.get(reverse("arc_paper_application")).status_code == 200
    response = client.post(
        reverse("arc_paper_application"),
        {"lot": w["far_lot"].label, "person": str(w["outsider"].person.pk)},
    )
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    with system_access("t"):
        ref = ArcPaperReference.objects.get(kind=PaperFormKind.APPLICATION)
    assert ref.lot == w["far_lot"] and ref.person == w["outsider"].person
    text = pdf_text(response.content)
    assert ref.text in text and ARC_ADDR in text and w["outsider"].person.display_name in text
    assert AuditEvent.objects.filter(action="arc.paper_application_printed").exists()


def test_an_arc_reviewers_blank_application_is_truly_blank(client, w):
    """Owner 2026-12-08: naming the owner reads the register (lot.view_all), so an
    ARC reviewer gets no owner picker and no register data; a person posted anyway
    is never printed or recorded."""
    client.force_login(w["reviewer"])
    page = client.get(reverse("arc_paper_application")).content.decode()
    assert 'name="person"' not in page
    assert 'data-testid="paper-application-blank-owner"' in page
    assert w["outsider"].person.display_name not in page
    response = client.post(
        reverse("arc_paper_application"),
        {"lot": w["far_lot"].label, "person": str(w["outsider"].person.pk)},
    )
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    with system_access("t"):
        ref = ArcPaperReference.objects.get(kind=PaperFormKind.APPLICATION)
    assert ref.lot == w["far_lot"] and ref.person is None
    assert w["outsider"].person.display_name not in pdf_text(response.content)
    event = AuditEvent.objects.get(action="arc.paper_application_printed")
    assert event.actor_id == w["reviewer"].pk and event.metadata["person_named"] is False


@pytest.mark.parametrize("who", ["board", "manager"])
def test_the_board_and_manager_still_name_the_owner_on_a_blank_application(client, w, who):
    client.force_login(w[who])
    page = client.get(reverse("arc_paper_application")).content.decode()
    assert 'name="person"' in page and w["outsider"].person.display_name in page


def _blank_application_text(client, user, lot):
    client.force_login(user)
    response = client.post(reverse("arc_paper_application"), {"lot": lot.label})
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    return pdf_text(response.content)


def test_an_arc_reviewers_blank_application_leaves_the_neighbors_names_blank(client, w):
    """Review 0.85.0 finding 5: the reviewer's form gives the neighbors' homes by
    address only; no owner name comes from the register."""
    with system_access("t"):
        lot = w["req"].lot
        left_lot = w["left"].lot
        right_lot = w["right"].lot
    text = _blank_application_text(client, w["reviewer"], lot)
    assert left_lot.legal_label in text and right_lot.legal_label in text
    assert w["left_owner"].person.display_name not in text
    assert "Pat Paper" not in text


@pytest.mark.parametrize("who", ["board", "manager"])
def test_the_board_and_managers_blank_application_still_names_the_neighbors(client, w, who):
    with system_access("t"):
        lot = w["req"].lot
    text = _blank_application_text(client, w[who], lot)
    assert w["left_owner"].person.display_name in text and "Pat Paper" in text


def test_the_service_refuses_an_arc_reviewer_naming_an_owner(w):
    with pytest.raises(PermissionDenied):
        paper.issue_application_reference(w["far_lot"], w["outsider"].person, w["reviewer"])
    with system_access("t"):
        assert not ArcPaperReference.objects.filter(kind=PaperFormKind.APPLICATION).exists()
    ref = paper.issue_application_reference(w["far_lot"], None, w["reviewer"])
    assert ref.person is None


def test_a_blank_application_only_names_an_owner_of_that_home(w):
    with pytest.raises(paper.PaperError):
        paper.issue_application_reference(w["far_lot"], w["applicant"].person, w["manager"])


def test_an_emailed_application_waits_in_the_inbox_until_staff_save_it(client, w):
    ref = paper.issue_application_reference(w["far_lot"], w["outsider"].person, w["manager"])
    deliver(raw_email(subject=f"My application {ref.text}", files=scan_png(w)))
    email = emails()[0]
    # Not filed and nothing made: it waits for a person.
    assert inbox.current_state(email) == InboxState.INBOX
    assert scans()[0].arc_request_id is None
    before = arc.ArcRequest.objects.unscoped("t").count()
    client.force_login(w["reviewer"])
    page = client.get(reverse("inbox_email", args=[email.pk])).content.decode()
    assert 'data-testid="paper-application"' in page and ref.text in page
    # The board saves it (ARC reviewers do not see the homes register, 0.70.0).
    client.force_login(w["board"])
    form = client.get(reverse("inbox_new_item", args=[email.pk]) + "?kind=arc").content.decode()
    assert f'value="{w["far_lot"].pk}" selected' in form
    assert arc.ArcRequest.objects.unscoped("t").count() == before
    # The sender is not confirmed as the owner: only as filed by staff.
    data = {
        "kind": "arc",
        "person": str(w["outsider"].person.pk),
        "lot": str(w["far_lot"].pk),
        "title": "Shed",
        "description": "8x10 shed",
    }
    client.post(reverse("inbox_new_item", args=[email.pk]), data)
    assert arc.ArcRequest.objects.unscoped("t").count() == before
    client.post(reverse("inbox_new_item", args=[email.pk]), {**data, "confirmed": "1"})
    made = arc.ArcRequest.objects.unscoped("t").order_by("-pk").first()
    assert made.applicant == w["outsider"].person and made.state == "submitted"
    assert made.description.startswith("(Filed by staff") and made.complete_at is None
