"""Paper amendment ballots (release 2 of amendment voting, owner 2026-12-18).

The cover letter travels with a black-and-white booklet and the home's coded
paper ballot; the QR code opens the one public page, which takes a photo of
the signed ballot and nothing else; emailed scans are matched by reference
or QR code; the teller adds ballots that came by mail; only the teller reads
and checks them; the first ballot received for a home counts; the teller
certifies only once every paper ballot is checked. Fictional data only.
"""

from __future__ import annotations

import re

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from arc.tests.test_paper_inbox import (
    ARC_ADDR,
    REPLY,
    deliver,
    png_bytes,
    qr_png,
    raw_email,
)
from audit.models import AuditEvent
from comms.models import InboxState
from community import services as community
from community.tests.factories import LotFactory, days_ago
from core import features
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from core.tests.test_url_matrix import OLD_EMAIL_LINKS, PUBLIC
from governance import amendment_paper as paper
from governance import amendments
from governance.models import Ballot
from governance.models_amendment_paper import (
    AmendmentPaperCheck,
    AmendmentPaperScan,
    PaperOutcome,
    PaperSource,
)
from governance.tests.test_amendments import (
    _after_close,
    _ballot,
    _change,
    _events,
    _open,
)
from governance.tests.test_amendments import w as amendment_world  # noqa: F401

pytestmark = pytest.mark.django_db
PHOTO_PAGES = {"amendment_photo_start", "amendment_photo", "amendment_photo_done"}


@pytest.fixture
def pw(amendment_world, settings):  # noqa: F811
    """The amendment world plus a home whose only owner has no login and no
    email (it gets the letter, the booklet and the coded ballot)."""
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    w = amendment_world
    paper_lot = LotFactory(street_address="4 Paper Way")
    person = community.record_person(display_name="Pat Paper (demo)", email="", actor=SYSTEM)
    community.record_ownership(person=person, lot=paper_lot, start_date=days_ago(400), actor=SYSTEM)
    ballot = _open(w, _ballot(w, _change(), _change(section="3.3", current_text="A b c.")))
    w.update(
        {
            "ballot": ballot,
            "paper_lot": paper_lot,
            "paper_person": person,
            "teller": w["owners"][3],
            "ref": paper.reference_for(ballot, paper_lot),
        }
    )
    return w


def _png(name="ballot.png"):
    return SimpleUploadedFile(name, png_bytes(), content_type="image/png")


def _marks(ballot, *values):
    return {a.pk: v for a, v in zip(amendments.amendments(ballot), values, strict=True)}


def _scans():
    with system_access("t"):
        return list(AmendmentPaperScan.objects.order_by("pk"))


def _ballots(lot):
    with system_access("t"):
        return list(Ballot.objects.filter(lot=lot).order_by("vote_id"))


# --- The paper ---------------------------------------------------------------------------


def test_the_cover_letter_carries_the_booklet_and_the_homes_coded_ballot(pw):
    from comms import papermail
    from comms.models import Mailing

    mailing = Mailing.objects.unscoped("t").get(shared_values__amendment_ballot_id=pw["ballot"].pk)
    assert papermail.has_enclosure(mailing)  # a text-only print service can't take it
    assert "your home's paper ballot" in mailing.body
    assert "first ballot received for your home counts" in mailing.body
    (letter,) = papermail.letters(mailing)
    data, _pages = papermail.one_letter_pdf(mailing, letter)
    text = pdf_text(data)
    ref = pw["ref"].text
    assert "Proposed amendments" in text and "Official paper ballot" in text
    assert ref in text
    # Black and white (the print edition, owner 2026-12-21): removed words in
    # brackets, added in bold and underlined, a key, a type tag.
    assert "[three]" in text and "five" in text
    assert "[Words in square brackets] are taken out" in text
    assert "At a glance" in text and "Wording change" in text
    assert "[ ] FOR" in text and "[ ] AGAINST" in text
    assert "Signature of an owner" in text
    assert "first ballot received for your home counts" in text
    # A reprint carries the same reference.
    assert paper.reference_for(pw["ballot"], pw["paper_lot"]).pk == pw["ref"].pk
    assert pdf_text(papermail.one_letter_pdf(mailing, letter)[0]).count(ref) >= 1


def test_the_qr_link_is_a_keyed_hash_never_stored(pw):
    token = paper.photo_token(pw["ref"])
    assert paper.find_by_token(token).pk == pw["ref"].pk
    assert pw["ref"].code not in token
    number, mac = token.split("-", 1)
    flipped = mac[:-1] + ("B" if mac[-1] == "A" else "A")
    assert paper.find_by_token(f"{number}-{flipped}") is None
    other = paper.reference_for(pw["ballot"], LotFactory())
    assert paper.find_by_token(f"{other.pk}-{mac}") is None
    assert paper.find_by_token("not-a-token") is None
    assert paper.resolve(pw["ref"].pk, pw["ref"].code).pk == pw["ref"].pk
    assert paper.resolve(pw["ref"].pk, "ABCDEFGH") is None


def test_a_retired_key_still_opens_a_printed_link(pw, settings):
    token = paper.photo_token(pw["ref"])
    settings.SECRET_KEY_FALLBACKS = [settings.SECRET_KEY]
    settings.SECRET_KEY = "another-ci-only-not-a-secret-key-0123456789"  # nosec B105
    assert paper.find_by_token(token).pk == pw["ref"].pk


# --- The public photo page ------------------------------------------------------------------


def _open_link(client, ref):
    return client.get(reverse("amendment_photo_start", args=[paper.photo_token(ref)]))


def test_the_photo_link_swaps_the_token_for_a_session_and_shows_nothing_else(pw):
    client = Client()
    token = paper.photo_token(pw["ref"])
    r = _open_link(client, pw["ref"])
    assert r.status_code == 302 and r["Location"] == reverse("amendment_photo")
    assert token not in r["Location"]
    assert r["Referrer-Policy"] == "no-referrer"
    assert "no-store" in r["Cache-Control"]
    assert "_auth_user_id" not in client.session
    page = client.get(reverse("amendment_photo"))
    body = page.content.decode()
    assert page.status_code == 200
    assert pw["ref"].text in body and pw["ballot"].title in body
    assert token not in body
    assert "Pat Paper" not in body and "4 Paper Way" not in body
    assert "<script" not in body and 'class="sidebar"' not in body
    csp = page["Content-Security-Policy"]
    assert "script-src 'none'" in csp and "default-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert page["Referrer-Policy"] == "same-origin"
    # Voting online signs in first.
    assert amendments.page_url(pw["ballot"]) in body


def test_a_photo_is_received_for_the_teller_and_the_session_ends(pw):
    client = Client()
    _open_link(client, pw["ref"])
    r = client.post(reverse("amendment_photo"), {"file": _png()})
    assert r.status_code == 302 and r["Location"] == reverse("amendment_photo_done")
    assert client.get(reverse("amendment_photo_done")).status_code == 200
    (scan,) = _scans()
    assert scan.source == PaperSource.PHOTO and scan.lot_id == pw["paper_lot"].pk
    assert len(paper.files(scan)) == 1
    assert _events("amendment.paper_received") == 1
    # The session is gone: a second post gets the neutral answer.
    again = client.post(reverse("amendment_photo"), {"file": _png()})
    assert again.status_code == 404
    assert len(_scans()) == 1


def test_wrong_expired_and_closed_links_get_the_same_answer(pw):
    token = paper.photo_token(pw["ref"])
    number = token.split("-", 1)[0]
    wrong = Client().get(reverse("amendment_photo_start", args=[f"{number}-{'A' * 43}"]))
    no_session = Client().get(reverse("amendment_photo"))
    with _after_close(pw):
        closed = Client().get(reverse("amendment_photo_start", args=[token]))
    for r in (wrong, no_session, closed):
        assert r.status_code == 404
        assert "This link can't be used" in r.content.decode()


def test_the_photo_page_takes_only_pictures_and_pdfs_and_only_a_few(pw):
    client = Client()
    _open_link(client, pw["ref"])
    r = client.post(
        reverse("amendment_photo"),
        {"file": SimpleUploadedFile("x.html", b"<html><script>1</script>", "text/html")},
    )
    assert r.status_code == 302 and r["Location"] == reverse("amendment_photo")
    assert _scans() == []
    for _ in range(paper.MAX_PHOTOS):
        paper.add_photo(pw["ref"], _png())
    with pytest.raises(paper.PaperBallotError, match="already been received"):
        paper.add_photo(pw["ref"], _png())


def test_a_signed_in_owner_scanning_the_code_goes_to_the_ballot(pw, client):
    client.force_login(pw["owners"][0])
    r = _open_link(client, pw["ref"])
    assert r.status_code == 302
    assert r["Location"] == amendments.page_url(pw["ballot"])
    assert _scans() == []


def test_the_photo_session_reaches_nothing_else(pw):
    from operations.tests.test_vendor_onboarding_public import _all_urls

    client = Client()
    _open_link(client, pw["ref"])
    login = reverse("account_login")
    for name, url in sorted(_all_urls().items()):
        if name in PHOTO_PAGES or name in PUBLIC | OLD_EMAIL_LINKS or name.startswith("account_"):
            continue
        response = client.get(url)
        assert b"Pat Paper" not in response.content, name
        if response.status_code in (301, 302):
            assert response["Location"].startswith(login), name
            continue
        assert response.status_code in (400, 403, 404, 405), (name, response.status_code)
    assert "_auth_user_id" not in client.session


# --- First received counts ------------------------------------------------------------------


def test_a_waiting_paper_ballot_blocks_voting_online_and_counts_first(pw, client):
    owner = pw["owners"][0]
    (lot_id,) = [lot.pk for lot in amendments.ballot_page(pw["ballot"], owner)["lots"]]
    with system_access("t"):
        from community.models import Lot

        lot = Lot.objects.get(pk=lot_id)
    ref = paper.reference_for(pw["ballot"], lot)
    scan = paper.add_photo(ref, _png())
    page = amendments.ballot_page(pw["ballot"], owner)
    assert page["lots"] == [] and [x.pk for x in page["paper_waiting"]] == [lot_id]
    with pytest.raises(amendments.AmendmentError, match="paper ballot for this home"):
        amendments.cast(
            pw["ballot"], lot_id=lot_id, choices=_marks(pw["ballot"], "for", "for"), actor=owner
        )
    client.force_login(owner)
    shown = client.get(amendments.page_url(pw["ballot"])).content.decode()
    assert "can't vote online now" in shown
    signer = paper.owners_at(scan)[0]
    row = paper.check(
        scan,
        actor=pw["teller"],
        signer_id=signer.pk,
        signer_name="Signed as written",
        marks=_marks(pw["ballot"], "for", "blank"),
    )
    assert row.outcome == PaperOutcome.COUNTED and len(row.ballot_ids) == 1
    (counted,) = _ballots(lot)
    assert counted.cast_at == scan.received_at and counted.cast_by_id == pw["teller"].pk
    assert counted.person_id == signer.pk and counted.option.label == "For"
    # The blank question stays open online for the home.
    amendments.cast(
        pw["ballot"], lot_id=lot_id, choices=_marks(pw["ballot"], "", "against"), actor=owner
    )
    assert len(_ballots(lot)) == 2


def test_a_home_that_voted_online_first_keeps_its_online_ballot(pw):
    owner = pw["owners"][0]
    (lot,) = amendments.ballot_page(pw["ballot"], owner)["lots"]
    amendments.cast(
        pw["ballot"], lot_id=lot.pk, choices=_marks(pw["ballot"], "against", ""), actor=owner
    )
    scan = paper.add_photo(paper.reference_for(pw["ballot"], lot), _png())
    row = paper.check(
        scan,
        actor=pw["teller"],
        signer_id=paper.owners_at(scan)[0].pk,
        signer_name="X",
        marks=_marks(pw["ballot"], "for", "for"),
    )
    assert row.outcome == PaperOutcome.COUNTED  # question 2 was still open
    (first, second) = amendments.amendments(pw["ballot"])
    assert row.not_counted == [first.pk]
    labels = {b.vote_id: b.option.label for b in _ballots(lot)}
    assert labels == {first.vote_id: "Against", second.vote_id: "For"}


def test_paper_ballots_are_checked_in_the_order_received(pw):
    first = paper.add_photo(pw["ref"], _png())
    second = paper.add_photo(pw["ref"], _png())
    signer = pw["paper_person"].pk
    marks = _marks(pw["ballot"], "for", "for")
    with pytest.raises(paper.PaperBallotError, match="earlier paper ballot"):
        paper.check(second, actor=pw["teller"], signer_id=signer, signer_name="P", marks=marks)
    assert (
        paper.check(
            first, actor=pw["teller"], signer_id=signer, signer_name="P", marks=marks
        ).outcome
        == PaperOutcome.COUNTED
    )
    later = paper.check(
        second,
        actor=pw["teller"],
        signer_id=signer,
        signer_name="P",
        marks=_marks(pw["ballot"], "against", "against"),
    )
    assert later.outcome == PaperOutcome.KEPT and later.ballot_ids == []
    assert {b.option.label for b in _ballots(pw["paper_lot"])} == {"For"}


def test_a_ballot_that_is_not_valid_counts_nothing_and_the_home_may_vote_again(pw):
    scan = paper.add_photo(pw["ref"], _png())
    with pytest.raises(paper.PaperBallotError, match="Say why"):
        paper.reject(scan, actor=pw["teller"], note=" ")
    row = paper.reject(scan, actor=pw["teller"], note="Not signed")
    assert row.outcome == PaperOutcome.INVALID
    assert paper.waiting_lot_ids(pw["ballot"]) == set()
    assert _ballots(pw["paper_lot"]) == []
    with pytest.raises(paper.PaperBallotError, match="already been checked"):
        paper.reject(scan, actor=pw["teller"], note="Again")


def test_the_signer_must_be_an_owner_and_every_question_read(pw):
    scan = paper.add_photo(pw["ref"], _png())
    marks = _marks(pw["ballot"], "for", "for")
    with pytest.raises(paper.PaperBallotError, match="which owner"):
        paper.check(
            scan, actor=pw["teller"], signer_id=pw["owners"][0].pk, signer_name="X", marks=marks
        )
    with pytest.raises(paper.PaperBallotError, match="name as it is signed"):
        paper.check(
            scan, actor=pw["teller"], signer_id=pw["paper_person"].pk, signer_name=" ", marks=marks
        )
    with pytest.raises(paper.PaperBallotError, match="amendment 2"):
        paper.check(
            scan,
            actor=pw["teller"],
            signer_id=pw["paper_person"].pk,
            signer_name="P",
            marks=_marks(pw["ballot"], "for", "maybe"),
        )
    assert paper.waiting_lot_ids(pw["ballot"]) == {pw["paper_lot"].pk}


# --- Only the teller --------------------------------------------------------------------------


def test_only_the_teller_reads_and_checks_paper_ballots(pw, client):
    scan = paper.add_photo(pw["ref"], _png())
    marks = _marks(pw["ballot"], "for", "for")
    for who in (pw["board"], pw["manager"], pw["owners"][0]):
        with pytest.raises(PermissionDenied):
            paper.check(
                scan, actor=who, signer_id=pw["paper_person"].pk, signer_name="P", marks=marks
            )
        client.force_login(who)
        detail = reverse("amendment_paper_scan", args=[pw["ballot"].pk, scan.pk])
        assert client.get(detail).status_code == 404
        (f,) = paper.files(scan)
        url = reverse("amendment_paper_file", args=[pw["ballot"].pk, scan.pk, f.pk])
        assert client.get(url).status_code == 404
    # The board sees counts only.
    client.force_login(pw["board"])
    page = client.get(amendments.page_url(pw["ballot"])).content.decode()
    assert "Paper ballots received: 1, checked by the teller: 0" in page
    assert pw["ref"].text not in page
    # The teller sees the list, the file and the check form.
    client.force_login(pw["teller"])
    page = client.get(amendments.page_url(pw["ballot"])).content.decode()
    assert pw["ref"].text in page and 'data-testid="paper-scan"' in page
    detail = client.get(reverse("amendment_paper_scan", args=[pw["ballot"].pk, scan.pk]))
    assert detail.status_code == 200 and "Which owner signed it" in detail.content.decode()
    (f,) = paper.files(scan)
    got = client.get(reverse("amendment_paper_file", args=[pw["ballot"].pk, scan.pk, f.pk]))
    assert got.status_code == 200 and got["Cache-Control"] == "private, no-store"
    form = {"action": "count", "signer": pw["paper_person"].pk, "signer_name": "Pat P."}
    form.update({f"q{a.pk}": "for" for a in amendments.amendments(pw["ballot"])})
    r = client.post(reverse("amendment_paper_scan", args=[pw["ballot"].pk, scan.pk]), form)
    assert r.status_code == 302
    assert (
        AmendmentPaperCheck.objects.unscoped("test").get(scan=scan).outcome == PaperOutcome.COUNTED
    )


def test_the_teller_never_checks_their_own_homes_ballot(pw):
    (lot,) = amendments.ballot_page(pw["ballot"], pw["teller"])["lots"]
    scan = paper.add_photo(paper.reference_for(pw["ballot"], lot), _png())
    with pytest.raises(paper.PaperBallotError, match="your own home"):
        paper.check(
            scan,
            actor=pw["teller"],
            signer_id=paper.owners_at(scan)[0].pk,
            signer_name="Me",
            marks=_marks(pw["ballot"], "for", "for"),
        )
    assert _events("amendment.paper_check_refused") == 1


def test_the_teller_adds_a_ballot_that_came_by_post(pw):
    with pytest.raises(PermissionDenied):
        paper.add_mailed(pw["ballot"], reference=pw["ref"].text, uploaded=_png(), actor=pw["board"])
    with pytest.raises(paper.PaperBallotError, match="not a reference of this ballot"):
        paper.add_mailed(
            pw["ballot"], reference="AMD-1-ABCDEFGH", uploaded=_png(), actor=pw["teller"]
        )
    scan = paper.add_mailed(
        pw["ballot"], reference=pw["ref"].text.lower(), uploaded=_png(), actor=pw["teller"]
    )
    assert scan.source == PaperSource.MAIL and scan.added_by_id == pw["teller"].pk


def test_two_ballots_mailed_the_same_day_are_checked_in_their_order(pw):
    """CodeRabbit no-login-pages F003: the later of two with the same arrival day could be
    checked first, and its choices then counted."""
    day = timezone.now()
    first, second = (
        paper.add_mailed(
            pw["ballot"], reference=pw["ref"].text, uploaded=_png(), actor=pw["teller"], arrived=day
        )
        for _ in range(2)
    )
    assert first.received_at == second.received_at
    with transaction.atomic(), pytest.raises(paper.PaperBallotError, match="earlier paper ballot"):
        paper._lock_unchecked(second)
    with transaction.atomic():
        paper._lock_unchecked(first)


# --- Closing and certifying -------------------------------------------------------------------


def test_the_teller_certifies_only_once_every_paper_ballot_is_checked(pw):
    scan = paper.add_photo(pw["ref"], _png())
    with _after_close(pw):
        late = paper.add_mailed(
            pw["ballot"], reference=pw["ref"].text, uploaded=_png(), actor=pw["teller"]
        )
        with pytest.raises(amendments.AmendmentError, match="2 paper ballots still wait"):
            amendments.certify(pw["ballot"], actor=pw["teller"])
        row = paper.check(
            scan,
            actor=pw["teller"],
            signer_id=pw["paper_person"].pk,
            signer_name="P",
            marks=_marks(pw["ballot"], "for", "against"),
        )
        assert row.outcome == PaperOutcome.COUNTED
        row = paper.check(
            late,
            actor=pw["teller"],
            signer_id=pw["paper_person"].pk,
            signer_name="P",
            marks=_marks(pw["ballot"], "for", "for"),
        )
        assert row.outcome == PaperOutcome.LATE and row.ballot_ids == []
        assert amendments.certify(pw["ballot"], actor=pw["teller"]) == 2
        results = amendments.results(pw["ballot"])
        assert [(r["for"], r["against"]) for r in results] == [(1, 0), (0, 1)]
        with pytest.raises(paper.PaperBallotError, match="already certified"):
            paper.add_mailed(
                pw["ballot"], reference=pw["ref"].text, uploaded=_png(), actor=pw["teller"]
            )


def test_audit_records_counts_never_marks(pw):
    scan = paper.add_photo(pw["ref"], _png())
    paper.check(
        scan,
        actor=pw["teller"],
        signer_id=pw["paper_person"].pk,
        signer_name="Pat",
        marks=_marks(pw["ballot"], "for", "against"),
    )
    for e in AuditEvent.objects.filter(action__startswith="amendment.paper"):
        flat = repr(e.metadata)
        assert "for" not in flat.replace("found_in", "") and "against" not in flat
        assert "Pat" not in flat


# --- Email ------------------------------------------------------------------------------------


@pytest.fixture
def inbox_on(settings, monkeypatch):
    from comms import inbox
    from comms.models import InboxTopicAddress, InboxTopicKind
    from core import credential_checks

    monkeypatch.setattr(credential_checks, "resolve", lambda host: ["93.184.215.14"])
    settings.INBOX_IMAP_HOST = "imap.mailhost.example"
    settings.INBOX_IMAP_PORT = 993
    settings.INBOX_IMAP_USER = REPLY
    settings.INBOX_IMAP_PASSWORD = "fictional-password"  # nosec B105 (test only)
    settings.INBOX_IMAP_FOLDER = "INBOX"
    settings.INBOX_REPLY_ADDRESS = REPLY
    settings.INBOX_AUTHSERV_ID = "mx.mailhost.example"
    features.set_feature(inbox.FEATURE, True, actor=SYSTEM)
    with system_access("t"):
        InboxTopicAddress.objects.create(
            local_part="arc", kind=InboxTopicKind.ARC, arc_reviewers_see=True
        )


def _email_state(email_id):
    from comms import inbox
    from comms.models import InboundEmail

    with system_access("t"):
        return inbox.current_state(InboundEmail.objects.get(pk=email_id))


def test_an_emailed_scan_is_matched_by_its_reference_and_leaves_the_inbox(pw, inbox_on):
    files = [("ballot.png", "image/png", png_bytes())]
    deliver(raw_email(to=ARC_ADDR, subject=f"My ballot {pw['ref'].text}", files=files))
    (scan,) = _scans()
    assert scan.source == PaperSource.EMAIL and scan.lot_id == pw["paper_lot"].pk
    assert scan.received_at == scan.email.imported_at  # never the sender's Date header
    assert len(paper.files(scan)) == 1
    assert _email_state(scan.email_id) == InboxState.FILED
    # The teller sends one that is not a ballot back to the Inbox.
    paper.return_to_inbox(scan, actor=pw["teller"], note="A letter, not a ballot")
    assert _email_state(scan.email_id) == InboxState.INBOX


def test_an_emailed_scan_is_matched_by_its_qr_code(pw, inbox_on):
    files = [("scan.png", "image/png", qr_png(paper.photo_url(pw["ref"])))]
    deliver(raw_email(to=ARC_ADDR, subject="Ballot", files=files))
    (scan,) = _scans()
    assert scan.reference_id == pw["ref"].pk


def test_an_email_with_two_homes_ballots_stays_in_the_inbox(pw, inbox_on):
    """CodeRabbit no-login-pages F002: reading stopped at the first home's QR code and the
    second home's ballot was filed on it, with no record of its own."""
    other = LotFactory(street_address="77 Second Paper Lane")
    with system_access("t"):
        second = paper.reference_for(pw["ballot"], other)
    files = [
        ("one.png", "image/png", qr_png(paper.photo_url(pw["ref"]))),
        ("two.png", "image/png", qr_png(paper.photo_url(second))),
    ]
    deliver(raw_email(to=ARC_ADDR, subject=f"Ballots {pw['ref'].text}", files=files))
    assert _scans() == []
    event = AuditEvent.objects.get(action="amendment.paper_unmatched")
    assert event.metadata["reason"] == "ambiguous"


@pytest.mark.parametrize("why", ["too_large", "long_pdf", "drawn_page", "photo_not_kept"])
def test_an_email_with_a_file_nobody_could_read_stays_in_the_inbox(pw, inbox_on, monkeypatch, why):
    """The unread one may be another home's ballot; a single page is filed as before."""
    from arc import paper_qr

    good = qr_png(paper.photo_url(pw["ref"]))
    if why == "photo_not_kept":  # an iPhone photo that could not be converted
        other = ("two.heic", "image/heic", b"\x00\x00\x00\x18ftypheic" + bytes(40))
    elif why == "too_large":
        import io

        from PIL import Image

        monkeypatch.setattr(paper_qr, "MAX_PIXELS", Image.open(io.BytesIO(good)).size[0] ** 2 + 1)
        out = io.BytesIO()
        Image.new("RGB", (3000, 3000), "white").save(out, "PNG")
        other = ("two.png", "image/png", out.getvalue())
    else:
        import io

        from pypdf import PdfWriter

        writer = PdfWriter()
        # "drawn_page": no picture on it, so a drawn code would be missed (SIR-6154).
        for _ in range(paper_qr.MAX_PDF_PAGES + 1 if why == "long_pdf" else 1):
            writer.add_blank_page(width=612, height=792)
        out = io.BytesIO()
        writer.write(out)
        other = ("two.pdf", "application/pdf", out.getvalue())
    files = [("one.png", "image/png", good), other]
    deliver(raw_email(to=ARC_ADDR, subject="Ballots", files=files))
    assert _scans() == []
    event = AuditEvent.objects.get(action="amendment.paper_unmatched")
    assert event.metadata["reason"] == "unread_file"


def test_a_wrong_code_or_no_clean_file_stays_in_the_inbox(pw, inbox_on):
    wrong = re.sub(r"-[A-Z0-9]{8}$", "-ABCDEFGH", pw["ref"].text)
    deliver(  # one read of the mailbox (a second read starts after the last one)
        raw_email(
            to=ARC_ADDR, subject=f"Ballot {wrong}", files=[("b.png", "image/png", png_bytes())]
        ),
        raw_email(to=ARC_ADDR, subject=f"Ballot {pw['ref'].text}"),
    )
    assert _scans() == []
    reasons = sorted(
        e.metadata["reason"] for e in AuditEvent.objects.filter(action="amendment.paper_unmatched")
    )
    assert reasons == ["no_clean_file", "wrong_code"]


def test_an_owner_who_chose_email_gets_the_ballot_as_a_pdf(
    amendment_world,  # noqa: F811
    settings,
    django_capture_on_commit_callbacks,
):
    from community.models import ContactProfile

    w = amendment_world
    settings.PORTAL_BASE_URL = "https://portal.example.com"
    lot = LotFactory()
    person = community.record_person(
        display_name="Erin Email (demo)", email="erin.email@mail.example", actor=SYSTEM
    )
    community.record_ownership(person=person, lot=lot, start_date=days_ago(400), actor=SYSTEM)
    with system_access("t"):
        ContactProfile.objects.update_or_create(
            person=person,
            defaults={"electronic_notice_consent": True, "consent_changed_at": timezone.now()},
        )
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        _open(w, _ballot(w))
    (sent,) = [m for m in mail.outbox if "erin.email@mail.example" in m.to]
    (name, data, ctype) = sent.attachments[0]
    assert name == "amendment-ballot.pdf" and ctype == "application/pdf"
    assert "Official paper ballot" in pdf_text(data)


def test_my_items_ask_the_teller_to_check_paper_ballots(pw):
    from core.my_items import items_for

    paper.add_photo(pw["ref"], _png())
    titles = [i.title for i in items_for(pw["teller"])]
    assert f"Check paper ballots: {pw['ballot'].title}" in titles
    board_titles = [i.title for i in items_for(pw["board"])]
    assert not any(t.startswith("Check paper ballots") for t in board_titles)


def test_an_emailed_ballot_is_hidden_from_the_inbox_until_the_teller_returns_it(
    pw, inbox_on, client
):
    from comms.models import InboundEmail

    files = [("ballot.png", "image/png", png_bytes())]
    deliver(raw_email(to=ARC_ADDR, subject=f"My ballot {pw['ref'].text}", files=files))
    (scan,) = _scans()
    url = reverse("inbox_email", args=[scan.email_id])
    for who in (pw["board"], pw["manager"]):
        client.force_login(who)
        assert client.get(url).status_code == 404
    with system_access("t"):
        assert InboundEmail.objects.filter(pk=scan.email_id).exists()
    paper.return_to_inbox(scan, actor=pw["teller"], note="A letter, not a ballot")
    client.force_login(pw["board"])
    assert client.get(url).status_code == 200


def test_the_teller_cannot_add_their_own_homes_posted_ballot(pw):
    (lot,) = amendments.ballot_page(pw["ballot"], pw["teller"])["lots"]
    ref = paper.reference_for(pw["ballot"], lot)
    with pytest.raises(paper.PaperBallotError, match="your own home"):
        paper.add_mailed(pw["ballot"], reference=ref.text, uploaded=_png(), actor=pw["teller"])


# --- Aikido 2026-12-18 ------------------------------------------------------------------------


def test_a_recently_recovered_teller_cannot_add_or_count_paper_ballots(pw, monkeypatch):
    """D58: the recovery lock covers counting a paper ballot like voting."""
    import datetime

    from accounts import recovery

    scan = paper.add_photo(pw["ref"], _png())
    until = timezone.now() + datetime.timedelta(hours=24)
    monkeypatch.setattr(recovery, "locked_until", lambda user: until)
    with pytest.raises(paper.PaperBallotError):
        paper.check(
            scan,
            actor=pw["teller"],
            signer_id=pw["paper_person"].pk,
            signer_name="P",
            marks=_marks(pw["ballot"], "for", "for"),
        )
    with pytest.raises(paper.PaperBallotError):
        paper.reject(scan, actor=pw["teller"], note="Unsigned")
    with pytest.raises(paper.PaperBallotError):
        paper.add_mailed(
            pw["ballot"], reference=pw["ref"].text, uploaded=_png(), actor=pw["teller"]
        )
    assert not AmendmentPaperCheck.objects.unscoped("test").filter(scan=scan).exists()


def test_a_teller_no_longer_independent_loses_the_paper_list(pw, client, monkeypatch):
    from governance import statute_rules

    paper.add_photo(pw["ref"], _png())
    client.force_login(pw["teller"])
    assert (
        'data-testid="paper-scan"' in client.get(amendments.page_url(pw["ballot"])).content.decode()
    )
    monkeypatch.setattr(statute_rules, "_not_independent", lambda person: "now a director")
    page = client.get(amendments.page_url(pw["ballot"])).content.decode()
    assert 'data-testid="paper-scan"' not in page and pw["ref"].text not in page


def test_certifying_and_adding_paper_take_the_same_ballot_lock(pw, monkeypatch):
    """No paper ballot lands between the waiting check and the certificate."""
    from core import locks

    taken = []
    real = locks.lock

    def spy(model_or_table, *keys):
        taken.append((model_or_table, keys))
        return real(model_or_table, *keys)

    monkeypatch.setattr(locks, "lock", spy)
    paper.add_photo(pw["ref"], _png())
    assert taken[0] == (paper.BALLOT_LOCK, (pw["ballot"].pk,))
    taken.clear()
    with _after_close(pw):
        paper.add_mailed(
            pw["ballot"], reference=pw["ref"].text, uploaded=_png(), actor=pw["teller"]
        )
        assert taken[0] == (paper.BALLOT_LOCK, (pw["ballot"].pk,))
        taken.clear()
        with pytest.raises(amendments.AmendmentError, match="still wait"):
            amendments.certify(pw["ballot"], actor=pw["teller"])
        assert taken[0] == (paper.BALLOT_LOCK, (pw["ballot"].pk,))


@pytest.mark.parametrize(("pages", "filed"), [(1, 1), (2, 0)])
def test_one_file_of_several_pages_not_all_read_stays_in_the_inbox(pw, inbox_on, pages, filed):
    """#522: a page with no picture may be another home's ballot."""
    import io

    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    out = io.BytesIO()
    writer.write(out)
    files = [("ballot.pdf", "application/pdf", out.getvalue())]
    deliver(raw_email(to=ARC_ADDR, subject=f"My ballot {pw['ref'].text}", files=files))
    assert len(_scans()) == filed


def test_a_damaged_page_never_drops_the_codes_on_the_others(monkeypatch):
    """#522: counting the pictures raised, and the file had no code at all."""
    from arc import paper_qr

    monkeypatch.setattr(paper_qr, "_pdf_pictures", lambda data: iter([qr_png("https://a.test/x")]))
    assert paper_qr.read_texts(b"%PDF-1.4 damaged", "application/pdf") == (
        ["https://a.test/x"],
        False,
    )
