"""One path for letters (D-ONE-PATH, owner 2026-12-28): written here or uploaded as a PDF,
signed the same way, then mailed, emailed or only filed; a PDF signed under Signatures
goes on as a letter without anybody signing again. And the address an uploaded page shows
is compared with the recipient chosen (D-RIGHT-HOME). Fictional data only."""

from __future__ import annotations

import datetime
import json

import pytest
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.tests.test_print_mail import w  # noqa: F401
from community.models import Role
from community.tests.factories import make_member
from core import pdf_check, policy
from core.my_items import items_for
from documents import board_letters as bl
from documents import esign, esign_place, letter_address
from documents.models import Document, SignedDocument, SigningDraft, Visibility
from documents.tests.test_board_letters import board, board2, sign_all  # noqa: F401
from documents.tests.test_esign import fresh, person_of
from documents.tests.test_letter_ways import act, chose, key, page_of

pytestmark = pytest.mark.django_db

VENDOR = ("Example Lawn Company", "20 Example Road", "Anytown, PA 19380")
ASSOCIATION = ("Example Farms HOA", "9 Office Park", "Anytown, PA 19380")


def letter_pdf(to=VENDOR, *, at=(72, 620), sender=ASSOCIATION, logo=False, pages=1) -> bytes:
    """A letter as a word processor saves it: a font of its own, the sender at the top
    left and the recipient under it."""
    font = (
        b"<< /Type /Font /Subtype /TrueType /BaseFont /ExampleSerif /Encoding /WinAnsiEncoding >>"
    )
    ops = []

    def line(x, y, text):
        ops.append(f"BT /F1 11 Tf {x} {y} Td ({text}) Tj ET")

    for n, text in enumerate(sender):
        line(54, 760 - 13 * n, text)
    for n, text in enumerate(to):
        line(at[0], at[1] - 14 * n, text)
    line(400, 700, "December 28, 2026")
    line(54, 500, "Please send the certificate of insurance by January 15.")
    if logo:
        ops.append("54 700 40 20 re f")
    body = "\n".join(ops).encode()
    kids = " ".join(f"{5 + 2 * n} 0 R" for n in range(pages))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>".encode(),
        font,
        b"<< >>",
    ]
    for n in range(pages):
        stream = body if n == 0 else b"BT /F1 11 Tf 54 700 Td (More of the letter.) Tj ET"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {6 + 2 * n} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
    out, places = bytearray(b"%PDF-1.4\n"), []
    for n, found in enumerate(objects, start=1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, found)
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % x for x in places)
    out += b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, start)
    return bytes(out)


def scan_pdf() -> bytes:
    """A page nobody can read words on."""
    return (
        letter_pdf(to=(), sender=())
        .replace(b"Tj", b"Tr", 0)
        .replace(b"(December 28, 2026)", b"(.................)")
        .replace(
            b"(Please send the certificate of insurance by January 15.)",
            b"(.......................................................)",
        )
    )


def upload(data: bytes, name="letter.pdf"):
    return SimpleUploadedFile(name, data, content_type="application/pdf")


def fields(board2, to=VENDOR, **changes):  # noqa: F811
    return {
        "recipient_name": to[0],
        "recipient_address": "\n".join(to[1:]),
        "subject": "Certificate of insurance",
        "salutation": "",
        "body": "",
        "closing": "",
        "certified_note": False,
        "signers": [f"person:{person_of(board2).pk}"],
        **changes,
    }


def uploaded(client, board, board2, data=None, preset="last_left", **changes):  # noqa: F811
    """An uploaded letter, agreed and signed."""
    made = bl.create(actor=board, file=upload(data or letter_pdf()), **fields(board2, **changes))
    bl.agree(made, actor=board2, version_number=1)
    sign_all(client, bl.send_for_signing(made, actor=board, spot_preset=preset), [board2])
    assert bl.state(made).status == bl.SIGNED
    mail.outbox.clear()
    return made


def sent_pdfs(w) -> list[bytes]:  # noqa: F811
    marker = b"Content-Type: application/pdf\r\n\r\n"
    return [
        c["data"][c["data"].index(marker) + len(marker) : c["data"].rindex(b"\r\n--")]
        for c in w["fake"].letters()
    ]


def sent_to(w) -> list[str]:  # noqa: F811
    found = [json.loads(c["data"]) for c in w["fake"].calls if c["url"].endswith("/contacts")]
    return [c["addressLine1"] for c in found if c["addressLine1"] != ASSOCIATION[1]]


# --- Upload, agree, sign ------------------------------------------------------------------------


def test_an_uploaded_letter_is_signed_as_it_is_and_mailed_without_its_addresses(
    client,
    w,  # noqa: F811
    board,  # noqa: F811
    board2,  # noqa: F811
):
    data = letter_pdf()
    letter = uploaded(client, board, board2, data)
    st = bl.state(letter)
    assert st.version.uploaded.sha256 == st.envelope.original_sha256
    assert st.signed.pages == 1  # the one-page result, as for a letter written here
    signed = bl.signed_bytes(st)
    copy = bl.mail_copy(st)
    assert not copy.address_page and copy.removed == (*ASSOCIATION, *VENDOR)
    bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    (mailed,) = sent_pdfs(w)
    text = pdf_check.read(mailed)[0].runs
    words = " ".join(run.text for run in text)
    assert VENDOR[0] not in words and ASSOCIATION[1] not in words
    assert "certificate of insurance" in words and "December 28, 2026" in words
    assert sent_to(w) == [VENDOR[1]]
    # The signed original is what it was, addresses and all.
    assert bl.signed_bytes(bl.state(letter)) == signed
    assert VENDOR[0] in " ".join(run.text for run in pdf_check.read(signed)[0].runs)


def test_the_page_says_what_is_left_out_and_who_it_goes_to(client, w, board, board2):  # noqa: F811
    letter = uploaded(client, board, board2)
    page = page_of(client, board, letter)
    assert 'data-testid="letter-removed"' in page and "<li>20 Example Road</li>" in page
    assert "Goes to <strong>Example Lawn Company, 20 Example Road, Anytown, PA 19380" in page
    assert 'data-testid="address-compared"' not in page
    seen = client.get(reverse("board_letter_preview", args=[letter.pk]) + "?mailed=1")
    assert seen["Content-Type"] == "application/pdf"
    assert pdf_check.address_zone_empty(seen.content)


@pytest.mark.parametrize(
    "data",
    [
        letter_pdf(logo=True),
        letter_pdf(sender=(*ASSOCIATION, "RE: your contract")),
        letter_pdf(sender=(*ASSOCIATION, "$")),
        letter_pdf(sender=(*ASSOCIATION, "20%")),
        letter_pdf(sender=(*ASSOCIATION, "%")),
        letter_pdf(sender=(*ASSOCIATION, "/")),
    ],
    ids=["a drawing", "other words", "a mark", "an amount", "a percent sign", "a slash"],
)
def test_anything_else_in_the_address_place_keeps_the_page_and_adds_one(
    client,
    w,  # noqa: F811
    board,  # noqa: F811
    board2,  # noqa: F811
    data,
):
    letter = uploaded(client, board, board2, data)
    copy = bl.mail_copy(bl.state(letter))
    assert copy.address_page and copy.removed == ()
    bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    assert b"insert_blank_page" in w["fake"].letters()[0]["data"]
    words = " ".join(run.text for run in pdf_check.read(sent_pdfs(w)[0])[0].runs)
    assert VENDOR[1] in words  # nothing was left out


def test_signature_places_are_clicked_before_it_goes_out(client, w, board, board2):  # noqa: F811
    letter = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    bl.agree(letter, actor=board2, version_number=1)
    fresh(client, board)
    text = act(client, letter, "send", spot_preset=esign_place.PLACE, order="any")
    draft = SigningDraft.objects.get()
    assert bl.state(letter).status == bl.AGREED and "signature" in text.lower()
    __signers, _warnings, seen = esign_place.signers_now(draft)
    places = json.dumps([{"person": person_of(board2).pk, "page": 1, "x": 0.1, "y": 0.8}])
    esign_place.send(draft, actor=board, places=places, seen=seen)
    st = bl.state(letter)
    assert st.status == bl.SIGNING and st.envelope.version_id == st.version.uploaded_id


def test_a_letter_changed_while_its_places_are_clicked_is_not_sent(w, board, board2):  # noqa: F811
    letter = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    bl.agree(letter, actor=board2, version_number=1)
    draft = bl.send_for_signing(letter, actor=board, spot_preset=esign_place.PLACE)
    changed = letter_pdf(pages=2)
    bl.revise(letter, actor=board, file=upload(changed), **fields(board2))
    __signers, _warnings, seen = esign_place.signers_now(draft)
    places = json.dumps([{"person": person_of(board2).pk, "page": 1, "x": 0.1, "y": 0.8}])
    with pytest.raises(esign.EsignError, match="changed"):
        esign_place.send(draft, actor=board, places=places, seen=seen)
    assert bl.state(letter).status == bl.DRAFT


def test_a_changed_pdf_is_agreed_again(board, board2):  # noqa: F811
    letter = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    bl.agree(letter, actor=board2, version_number=1)
    with pytest.raises(bl.LetterError, match="Nothing changed"):
        bl.revise(letter, actor=board, **fields(board2))
    bl.revise(letter, actor=board, file=upload(letter_pdf(pages=2)), **fields(board2))
    assert bl.state(letter).status == bl.DRAFT
    with pytest.raises(bl.LetterError, match="Only agreed"):
        bl.send_for_signing(letter, actor=board)


def test_the_form_takes_a_pdf_and_only_a_pdf(client, board, board2):  # noqa: F811
    fresh(client, board)
    url = reverse("board_letter_new") + "?upload=1"
    page = client.get(url).content.decode()
    assert 'name="file"' in page and 'name="body"' not in page and "Write it here" in page
    data = {k: v for k, v in fields(board2).items() if isinstance(v, str)}
    data["signer_1"] = f"person:{person_of(board2).pk}"
    answer = client.post(url, {**data, "file": upload(b"PK not a pdf", "letter.docx")}, follow=True)
    assert "as a PDF" in answer.content.decode() and not bl.letters(board).exists()
    answer = client.post(url, {**data, "file": upload(letter_pdf())}, follow=True)
    assert 'data-testid="letter-uploaded"' in answer.content.decode()
    made = bl.letters(board).get()
    assert made.versions.get().uploaded.document.visibility == Visibility.BOARD


# --- The address on the page ----------------------------------------------------------------


def test_a_letter_addressed_to_somebody_else_is_not_saved(w, board, board2):  # noqa: F811
    other = ("Jamie Sample", "2 Beta Way", "Anytown, PA 19380")
    with pytest.raises(bl.LetterError, match="Jamie Sample, 2 Beta Way"):
        bl.create(actor=board, file=upload(letter_pdf(other)), **fields(board2))
    assert not Document.objects.unscoped("test").filter(title__startswith="Letter:").exists()


def test_a_page_that_cannot_be_read_waits_for_a_person(client, w, board, board2):  # noqa: F811
    letter = uploaded(client, board, board2, scan_pdf())
    page = page_of(client, board, letter)
    assert 'data-testid="address-compared"' in page
    text = act(client, letter, "mail_service", mail_class=bl.FIRST_CLASS)
    assert "read on the letter" in text and w["fake"].letters() == []
    act(client, letter, "mail_service", mail_class=bl.FIRST_CLASS, address_compared="on")
    assert sent_to(w) == [VENDOR[1]]


@pytest.mark.parametrize(
    ("to", "kind"),
    [
        (VENDOR, letter_address.SAME),
        (("EXAMPLE LAWN COMPANY", "20 Example Road", "Anytown, PA  19380"), letter_address.SAME),
        (("Lawn Office", "20 Example Road", "Anytown, PA 19380"), letter_address.UNREAD),
        ((VENDOR[0], "12 Example Road", "Anytown, PA 19380"), letter_address.OTHER),
        ((VENDOR[0], "20 Example Road", "Othertown, PA 19000"), letter_address.OTHER),
        (("Jamie Sample", "2 Beta Way", "Anytown, PA 19380"), letter_address.OTHER),
        ((), letter_address.UNREAD),
    ],
)
def test_who_a_page_is_addressed_to(w, to, kind):  # noqa: F811
    from comms.postgrid import parse_address

    chosen = parse_address(VENDOR[0], list(VENDOR[1:]), company=True)
    assert letter_address.read(letter_pdf(to), chosen).kind == kind


def test_postgrid_writing_down_somebody_else_stops_the_letter(client, w, board, board2):  # noqa: F811
    letter = uploaded(client, board, board2)
    w["fake"].records = {"addressLine1": "2 BETA WY", "firstName": "JAMIE", "companyName": ""}
    with pytest.raises(bl.LetterError, match="another name or address"):
        bl.mail_by_service(letter, actor=board, mail_class=bl.CERTIFIED)
    assert len(w["fake"].letters()) == 1  # the second piece was never asked for
    assert [c for c in w["fake"].calls if c["method"] == "DELETE"]
    assert bl.state(letter).status == bl.SIGNED
    event = AuditEvent.objects.get(action="board_letter.wrong_recipient")
    assert set(event.metadata) == {"letter_id", "order_id"}
    w["fake"].records = {}
    bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)


def test_a_file_that_is_not_the_one_signed_is_never_mailed(client, w, board, board2, monkeypatch):  # noqa: F811
    letter = uploaded(client, board, board2)
    version = bl.state(letter).signed.version
    store, name = version.file.storage, version.file.name
    store.delete(name)
    other = letter_pdf(("Jamie Sample", "2 Beta Way", "Anytown, PA 19380"))
    assert store.save(name, ContentFile(other)) == name
    with pytest.raises(bl.LetterError, match="not the one that was kept"):
        bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    assert w["fake"].letters() == []
    assert 'data-testid="letter-file-problem"' in page_of(client, board, letter)


# --- To an owner, with an attachment -------------------------------------------------------


def test_an_uploaded_letter_goes_the_way_its_owner_chose(client, w, board, board2):  # noqa: F811
    from documents import mail_attachments

    chose(w["owner_a"], True)
    name = person_of(w["owner_a"]).display_name
    extra = mail_attachments.add(upload(letter_pdf(pages=2), "rules.pdf"), actor=board)
    letter = uploaded(
        client,
        board,
        board2,
        letter_pdf((name, "1 Alpha Way", "Anytown, PA 19380")),
        to=(name, "1 Alpha Way", "Anytown, PA 19380"),
        owner=key(w["owner_a"], w["lot_a"]),
        attachment=extra,
    )
    assert bl.state(letter).signed.pages == 1  # the attachment is not part of what is signed
    bl.email_to_owner(letter, actor=board)
    (message,) = mail.outbox
    assert [a[0] for a in message.attachments] == [f"letter-{letter.ref}.pdf", "rules.pdf"]
    bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    assert len(pdf_check.read(sent_pdfs(w)[0])) == 3


# --- Only file it -------------------------------------------------------------------------------


def test_a_signed_letter_can_only_be_filed_and_still_be_sent_later(client, w, board, board2):  # noqa: F811
    letter = uploaded(client, board, board2)
    fresh(client, board)
    text = act(client, letter, "file")
    assert 'data-testid="letter-filed"' in text and bl.state(letter).status == bl.FILED
    assert mail.outbox == [] and w["fake"].letters() == []
    assert not [i for i in items_for(board) if letter.ref in i.title]
    assert not bl.open_letters(board).filter(pk=letter.pk).exists()
    with pytest.raises(bl.LetterError, match="already filed"):
        bl.file_only(letter, actor=board)
    bl.mailed_by_hand(letter, actor=board, mailed_on=None, mail_class=bl.FIRST_CLASS)
    assert bl.state(letter).status == bl.MAILED


def test_only_a_signed_letter_is_filed(board, board2):  # noqa: F811
    letter = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    with pytest.raises(bl.LetterError, match="Only a signed letter"):
        bl.file_only(letter, actor=board)


def test_a_pdf_signed_elsewhere_is_filed_without_a_signing_round(client, board, board2):  # noqa: F811
    fresh(client, board)
    url = reverse("signature_file")
    data = {
        "title": "Snow contract",
        "signed_by": "Alex Example and Jamie Sample",
        "signed_on": "2026-12-01",
        "category": "other",
    }
    tomorrow = timezone.localdate() + datetime.timedelta(days=1)
    answer = client.post(url, {**data, "signed_on": str(tomorrow), "file": upload(letter_pdf())})
    assert "in the future" in answer.content.decode()
    answer = client.post(url, {**data, "file": upload(letter_pdf())}, follow=True)
    assert "Nothing was sent" in answer.content.decode()
    document = Document.objects.unscoped("test").get(title="Snow contract")
    assert document.visibility == Visibility.BOARD and "Alex Example" in document.description
    assert mail.outbox == [] and not SignedDocument.objects.exists()


# --- Send this as a letter --------------------------------------------------------------------


def signed_there(client, board, board2, data=None):  # noqa: F811
    envelope = esign.send(
        actor=board,
        title="Notice to the lawn company",
        kind="general",
        lines=esign.parse_lines([f"person:{person_of(board2).pk}"]),
        file=upload(data or letter_pdf()),
        spot_preset="last_left",
    )
    sign_all(client, envelope, [board2])
    mail.outbox.clear()
    return envelope


def test_a_pdf_signed_under_signatures_goes_on_as_a_letter(client, w, board, board2):  # noqa: F811
    envelope = signed_there(client, board, board2)
    fresh(client, board)
    detail = reverse("signature_detail", args=[envelope.pk])
    assert 'data-testid="become-letter"' in client.get(detail).content.decode()
    url = reverse("signature_letter", args=[envelope.pk])
    data = {
        "recipient_name": VENDOR[0],
        "recipient_address": "\n".join(VENDOR[1:]),
        "subject": "Certificate of insurance",
    }
    wrong = {**data, "recipient_address": "2 Beta Way\nAnytown, PA 19380"}
    text = client.post(url, wrong, follow=True).content.decode()
    assert "addressed to" in text and not bl.letters(board).exists()
    client.post(url, data, follow=True)
    letter = bl.letters(board).get()
    st = bl.state(letter)
    assert st.status == bl.SIGNED and st.envelope == envelope
    assert mail.outbox == []  # nobody is asked to sign again
    assert 'data-testid="become-letter"' not in client.get(detail).content.decode()
    bl.mail_by_service(letter, actor=board, mail_class=bl.FIRST_CLASS)
    assert sent_to(w) == [VENDOR[1]]
    with pytest.raises(bl.LetterError):
        bl.from_signing(
            envelope,
            actor=board,
            recipient_name=VENDOR[0],
            recipient_address="\n".join(VENDOR[1:]),
            subject="Again",
        )


def test_one_put_aside_by_mistake_can_be_made_a_letter_again(client, w, board, board2):  # noqa: F811
    envelope = signed_there(client, board, board2)
    who = {"recipient_name": VENDOR[0], "recipient_address": "\n".join(VENDOR[1:])}
    first = bl.from_signing(envelope, actor=board, subject="First", **who)
    bl.set_aside(first, actor=board, reason="The subject is wrong.")
    again = bl.from_signing(envelope, actor=board, subject="Second", **who)
    assert bl.of_signing(envelope) == again and bl.state(again).status == bl.SIGNED


def test_the_new_pages_are_the_boards_alone(client, w, board, board2):  # noqa: F811
    envelope = signed_there(client, board, board2)
    owner, manager = w["owner_a"], make_member(roles=[Role.MANAGER])
    for user in (owner, manager):
        fresh(client, user)
        for url in (
            reverse("signature_letter", args=[envelope.pk]),
            reverse("signature_file"),
            reverse("board_letter_new") + "?upload=1",
        ):
            assert client.get(url).status_code == 404
            assert client.post(url, {}).status_code == 404


def test_a_board_member_never_sends_an_uploaded_letter_to_their_own_home(client, w, board2):  # noqa: F811
    writer = make_member(board=True, lots=[w["lot_a"]])
    name = person_of(writer).display_name
    to = (name, "1 Alpha Way", "Anytown, PA 19380")
    third = make_member(board=True)
    letter = bl.create(actor=writer, file=upload(letter_pdf(to)), **fields(board2, to))
    bl.agree(letter, actor=third, version_number=1)
    with pytest.raises(bl.LetterError, match="another board member"):
        bl.send_for_signing(letter, actor=writer, spot_preset="last_left")


# --- What the first review found ----------------------------------------------------------------


def test_the_recipient_in_the_text_is_not_who_it_is_to(w):  # noqa: F811
    """A letter to a lawyer about somebody's home is not a letter to that person."""
    from comms.postgrid import parse_address
    from comms.recipient_check import text_names
    from core import pdf

    about = "Re: Jamie Sample, 2 Beta Way, Anytown, PA 19380"
    lawyer = ["Casey Law Office", "9 Court Street", "Westtown, PA 19000"]
    data = pdf.render([("normal", x) for x in (*lawyer, about)], title="Letter")
    jamie = parse_address("Jamie Sample", ["2 Beta Way", "Anytown, PA 19380"])
    assert text_names("\n".join((*lawyer, about)), jamie)
    found = letter_address.read(data, jamie)
    assert found.kind == letter_address.UNREAD and "Casey Law Office" in found.printed
    casey = parse_address(lawyer[0], lawyer[1:])
    assert letter_address.read(data, casey).kind == letter_address.SAME


@pytest.mark.parametrize(
    ("record", "page", "kind"),
    [
        ("1 Alpha Rd|Anytown, PA 19380-1234", "1 Alpha Road|Anytown, PA 19380", "same"),
        ("1 Alpha Way|Apt B|Anytown, PA 19380", "1 Alpha Way|Apt B|Anytown, PA 19380", "same"),
        ("1 Alpha Way, Apt 4|Anytown, PA 19380", "1 Alpha Way|Apt 4|Anytown, PA 19380", "same"),
        ("1 Alpha Way, Apt 4|Anytown, PA 19380", "1 Alpha Way|Apt 7|Anytown, PA 19380", "other"),
        ("1 Alpha Way|Anytown, PA 19380", "1 Alpha Way|Apt 7|Anytown, PA 19380", "other"),
        ("1 Alpha Way|Anytown, PA 19380", "1 Alpha Way, Anytown, PA 19380", "same"),
        ("C/O Sam Ray|1 Alpha Way|Anytown, PA 19380", "c/o Sam Ray|1 Alpha Way|Anytown, PA 19380",
         "same"),
        ("1 Alpha Way|Anytown, PA 19380", "Contract No. 12345", "unread"),
        # Only spelled another way: a person compares.
        ("12 Orchard Way|Anytown, PA 19380", "12 Orchrad Way|Anytown, PA 19380", "unread"),
        ("1 Alpha Way|Anytown, PA 19380", "1 N Alpha Way|Anytown, PA 19380", "unread"),
        ("1 Alpha Way|Anytown, PA 19380", "1 Alpha Way|Anytown, PA 19381", "unread"),
        ("1 Alpha Way|Anytown, PA 19380", "2 Alpha Way|Anytown, PA 19380", "other"),
    ],
)  # fmt: skip
def test_an_address_typed_another_way_is_the_same(w, record, page, kind):  # noqa: F811
    from comms.postgrid import parse_address
    from core import pdf

    to = parse_address("Pat Example", record.split("|"))
    lines = ["Pat Example", *page.split("|"), "", "Dear Pat,"]
    data = pdf.render([("normal", x) for x in lines if x], title="Letter")
    assert letter_address.read(data, to).kind == kind


@pytest.mark.parametrize(
    "first",
    [
        ["Casey Law Office", "9 Court Street", "Westtown, Pennsylvania 19000"],
        ["Casey Law Office", "9 Court Street", "Westtown"],
        ["Casey Law Office", "9 Court Street", "Westtown, PA 19000 USA"],
        ["Casey Law Office", "2 Oakfield Road", "Anytown, PA 19380"],  # ends like ours
    ],
)
def test_an_address_the_portal_cannot_read_first_is_told(w, monkeypatch, first):  # noqa: F811
    from comms.postgrid import parse_address
    from core import pdf

    ours = ["Example Association", "12 Oakfield Road", "Anytown, PA 19380"]
    monkeypatch.setattr(letter_address, "_ours", lambda: ours)
    jamie = ["Jamie Sample", "2 Beta Way", "Anytown, PA 19380"]
    to = parse_address(jamie[0], jamie[1:])

    def kind(*lines):
        data = pdf.render([("normal", x) for x in lines], title="Letter")
        return letter_address.read(data, to).kind

    assert kind(*ours, *jamie, "Dear Jamie,") == letter_address.SAME
    assert kind(*ours, *first, "Dear Casey,", "cc:", *jamie) != letter_address.SAME


def test_the_name_over_another_address_is_not_the_recipients(w, monkeypatch):  # noqa: F811
    from comms.postgrid import parse_address
    from core import pdf

    ours = ["Example Association", "9 Office Park", "Anytown, PA 19380"]
    monkeypatch.setattr(letter_address, "_ours", lambda: ours)

    def kind(to, *lines):
        data = pdf.render([("normal", x) for x in lines], title="Letter")
        return letter_address.read(data, parse_address(to[0], to[1:])).kind

    pat = ["Pat Example", *ours[1:]]  # gets their mail where the association does
    casey = ["Casey Sample", "20 Example Road", "Anytown, PA 19380"]
    # Pat is the sender; the letter is to Casey.
    assert kind(["Pat Example", *casey[1:]], *pat, *casey, "Dear Casey,") == "unread"
    assert kind(pat, *ours, *casey, "Dear Casey,", "cc:", *pat) != "same"
    assert kind(pat, *ours, *pat, "Dear Pat,") == "same"
    line = f"{ours[1]}, {ours[2]}"  # the letterhead's, and the return address
    assert kind(casey, ours[0], line, line, *casey, "Dear Casey,") == "same"


def test_only_whole_parts_of_an_address_are_left_out():
    runs = letter_address._runs(["Pat Example", "20 Example Road", "", "Anytown", "PA 19380"])
    for whole in ("patexample", "20exampleroad", "anytownpa19380"):
        assert whole in runs
    for piece in ("20", "19380", "example", "road"):  # "$20", "20%"
        assert piece not in runs


def test_a_file_the_malware_scan_holds_back_is_not_shown(board, board2, monkeypatch):  # noqa: F811
    from documents import services

    letter = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    assert bl.preview_pdf(letter, board).startswith(b"%PDF")
    monkeypatch.setattr(services, "downloadable", lambda version: False)
    with pytest.raises(bl.LetterError, match="malware scan"):
        bl.preview_pdf(letter, board)


def test_places_are_clicked_on_the_file_the_board_agreed(board, board2):  # noqa: F811
    letter = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    version = bl.state(letter).version
    document = version.uploaded.document
    version.uploaded_id += 1  # the library's file is another one by now
    with pytest.raises(esign.EsignError, match="newer version"):
        esign_place.start(
            actor=board,
            title="Letter",
            kind="general",
            lines=[f"person:{person_of(board).pk}"],
            document=document,
            letter_version=version,
        )
    assert not SigningDraft.objects.exists()


def test_a_home_sold_while_places_are_clicked_is_not_signed_for(w, board, board2):  # noqa: F811
    from documents.tests.test_right_recipient import sell

    person = person_of(w["owner_a"]).display_name
    to = (person, "1 Alpha Way", "Anytown, PA 19380")
    letter = bl.create(actor=board, file=upload(letter_pdf(to)), **fields(board2, to))
    bl.agree(letter, actor=board2, version_number=1)
    draft = bl.send_for_signing(letter, actor=board, spot_preset=esign_place.PLACE)
    sell(w["owner_a"], w["lot_a"])
    __signers, _warnings, seen = esign_place.signers_now(draft)
    places = json.dumps([{"person": person_of(board2).pk, "page": 1, "x": 0.1, "y": 0.8}])
    with pytest.raises(esign.EsignError, match="sold or left"):
        esign_place.send(draft, actor=board, places=places, seen=seen)
    assert bl.state(letter).status == bl.AGREED


def test_another_signing_of_the_same_pdf_is_not_the_letters(client, w, board, board2):  # noqa: F811
    """The board agreed who signs: a signing started from Signatures never takes its place,
    and a letter that ended doesn't stop the file from being signed again."""
    letter = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    bl.agree(letter, actor=board2, version_number=1)
    document = bl.state(letter).version.uploaded.document

    def send_from_signatures():
        draft = esign_place.start(
            actor=board,
            title="The same PDF",
            kind="general",
            lines=[f"person:{person_of(board).pk}"],
            document=document,
        )
        _signers, _warnings, seen = esign_place.signers_now(draft)
        places = json.dumps([{"person": person_of(board).pk, "page": 1, "x": 0.3, "y": 0.7}])
        return esign_place.send(draft, actor=board, places=places, seen=seen)

    envelope = send_from_signatures()
    assert bl.state(letter).status == bl.AGREED and bl.of_signing(envelope) is None
    bl.set_aside(letter, actor=board, reason="Not needed")
    assert send_from_signatures().pk != envelope.pk


def test_one_member_alone_makes_no_letter_when_two_are_asked(
    client,
    w,  # noqa: F811
    board,  # noqa: F811
    board2,  # noqa: F811
    monkeypatch,
):
    from core.tests.approval_before import before_0870

    def signed_by(user):
        envelope = esign.send(
            actor=board,
            title="Letter to the township",
            kind="general",
            lines=[("person", person_of(user).pk)],
            file=upload(letter_pdf()),
            spot_preset="last_left",
        )
        sign_all(client, envelope, [user])
        return envelope

    values = {
        "recipient_name": VENDOR[0],
        "recipient_address": "\n".join(VENDOR[1:]),
        "subject": "Insurance",
    }
    before_0870(monkeypatch, "board_letters.agree")
    alone = signed_by(board)
    with pytest.raises(bl.LetterError, match="Another board member sends it on"):
        bl.from_signing(alone, actor=board, **values)
    assert bl.state(bl.from_signing(alone, actor=board2, **values)).status == bl.SIGNED
    committee = signed_by(board2)  # signs, and isn't on the board anymore
    can = policy.can
    monkeypatch.setattr(
        policy, "can", lambda user, *a, **k: user.pk != board2.pk and can(user, *a, **k)
    )
    with pytest.raises(bl.LetterError, match="Another board member sends it on"):
        bl.from_signing(committee, actor=board, **values)
    monkeypatch.setattr(policy, "can", can)
    both = signed_by(board2)
    assert bl.state(bl.from_signing(both, actor=board, **values)).status == bl.SIGNED


def test_the_copy_to_send_by_hand_has_the_attachment(client, w, board, board2):  # noqa: F811
    from documents import esign_pdf, mail_attachments

    extra = mail_attachments.add(upload(letter_pdf(pages=2), "rules.pdf"), actor=board)
    letter = uploaded(client, board, board2, attachment=extra)
    page = page_of(client, board, letter)
    url = reverse("board_letter_signed", args=[letter.pk])
    assert page.count(f"{url}?send=1") == 2  # to print and to email
    assert esign_pdf.page_count(client.get(url).content) == 1
    assert esign_pdf.page_count(client.get(f"{url}?send=1").content) == 3


def test_a_letter_whose_file_is_damaged_still_opens(client, w, board, board2):  # noqa: F811
    def damage(version):
        store, name = version.file.storage, version.file.name
        store.delete(name)
        store.save(name, ContentFile(b"%PDF-1.4 something else"))

    agreed = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    bl.agree(agreed, actor=board2, version_number=1)
    damage(bl.state(agreed).version.uploaded)
    assert 'data-testid="letter-file-problem"' in page_of(client, board, agreed)
    signed = uploaded(client, board, board2)
    damage(bl.state(signed).signed.version)
    answer = client.get(reverse("board_letter_signed", args=[signed.pk]), follow=True)
    assert "not the one that was kept" in answer.content.decode()


def test_a_refusal_while_placing_signatures_is_on_record(client, w, board, board2, monkeypatch):  # noqa: F811
    from operations import one_approver

    letter = bl.create(actor=board, file=upload(letter_pdf()), **fields(board2))
    bl.agree(letter, actor=board2, version_number=1)
    draft = bl.send_for_signing(letter, actor=board, spot_preset=esign_place.PLACE)
    assert draft.letter_version == bl.state(letter).version
    monkeypatch.setattr(one_approver, "to_own", lambda version, actor: True)
    before = AuditEvent.objects.count()
    with pytest.raises(esign.EsignError):
        esign_place.send(draft, actor=board, places="[]", seen="")
    assert AuditEvent.objects.count() == before + 1


def test_a_letter_whose_file_is_gone_is_told(client, w, board, board2):  # noqa: F811
    letter = uploaded(client, board, board2)
    for version in (bl.state(letter).version.uploaded, bl.state(letter).signed.version):
        version.file.storage.delete(version.file.name)
    client.force_login(board)
    for name in ("board_letter_preview", "board_letter_signed"):
        answer = client.get(reverse(name, args=[letter.pk]), follow=True)
        assert answer.status_code == 200
        assert "read now" in answer.content.decode(), name


@pytest.mark.parametrize(
    ("left", "drawn", "overlap"), [(164, False, True), (250, False, False), (164, True, False)]
)
def test_a_typed_name_that_runs_into_the_next_signature(monkeypatch, left, drawn, overlap):
    """Then the certificate page stays, so each name can be read."""
    from types import SimpleNamespace as Made

    from documents import letter_sheet, signature_art

    def picture(png):
        if png != b"good":
            raise ValueError("not a picture")

    monkeypatch.setattr(signature_art, "logo_block", picture)

    def signer(name, x, adopted=None):
        signature = Made(typed_name=name, adopted_id=adopted, adopted=Made(png=b"good"))
        return Made(slot=Made(spot=(1, x, 100, 150, 30)), signature=signature)

    first = signer("Alexandria Montgomery", 54, adopted=1 if drawn else None)
    signers = Made(slots=[first, signer("Pat Ray", left)])
    assert letter_sheet._names_overlap(signers) is overlap
    if drawn:  # a damaged picture: the typed name prints after all
        first.signature.adopted.png = b"damaged"
        assert letter_sheet._names_overlap(signers) is True


@pytest.mark.parametrize("between", ["|", "\\267"], ids=["a bar", "a middle dot"])
def test_a_letterhead_address_on_one_line_is_left_out(client, w, board, board2, between):  # noqa: F811
    """What stands between the parts of an address is no mark of its own."""
    line = f"{ASSOCIATION[1]} {between} {ASSOCIATION[2]}"
    letter = uploaded(client, board, board2, letter_pdf(sender=(ASSOCIATION[0], line)))
    copy = bl.mail_copy(bl.state(letter))
    assert not copy.address_page
    seen = between.replace("\\267", "\u00b7")
    assert copy.removed[1].split() == f"{ASSOCIATION[1]} {seen} {ASSOCIATION[2]}".split()
