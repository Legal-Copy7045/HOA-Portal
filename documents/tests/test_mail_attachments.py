"""A PDF that goes with a mailing (D-MAIL-ATTACH, owner 2026-12-28): the upload, who may
open it, and a board letter, an announcement and a paper mailing that carry it, on paper
and by email. Fictional data only."""

from __future__ import annotations

import io
from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, TextStringObject

from audit.models import AuditEvent
from comms import combine, drafts, owner_comms, papermail, print_mail
from comms.models import Announcement, Mailing, OwnerCommunication, SavedDraft
from comms.tasks import email_announcement
from comms.tests.test_papermail import w  # noqa: F401 - the shared community fixture
from comms.tests.test_sends import fake  # noqa: F401
from community.tests.factories import make_member
from core import pdf as portal_pdf
from core import send_confirm
from core.email import EmailUnavailable
from core.scoping import system_access
from documents import board_letters as bl
from documents import esign, mail_attachments, pdf_sheets
from documents.models import Attachment, MailAttachment, ScanResult, SignedDocument
from documents.scanning import ScanOutcome
from documents.tests.test_board_letters import (  # noqa: F401
    WORDING,
    _at_high_security_level,
    board,
    board2,
)
from documents.tests.test_esign import fresh, person_of
from documents.tests.test_letter_ways import (  # noqa: F401
    act,
    home,
    key,
    owner,
    signed_letter,
)

pytestmark = pytest.mark.django_db

ANNOUNCE = {"title": "Pool opening", "body": "The pool opens on May 30.", "audience": "members"}
PAPER = {"subject": "Pool opening", "body": "The pool opens on May 30.", "audience": "paper"}


@pytest.fixture(autouse=True)
def _no_worker():
    with mock.patch("core.background._defer"), mock.patch("community.tasks.notify_board.defer"):
        yield


def make_pdf(*texts, wide=(), edit=None) -> bytes:
    pages = [[portal_pdf.Text(72, 500, t, size=20)] for t in texts]
    writer = PdfWriter(clone_from=io.BytesIO(portal_pdf.render_placed(pages, title="x")))
    for n in wide:
        writer.pages[n].mediabox.upper_right = (792, 612)
        writer.pages[n].cropbox.upper_right = (792, 612)
    if edit:
        edit(writer)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def upload(name="Transition checklist.pdf", data=None) -> SimpleUploadedFile:
    data = data or make_pdf("Checklist one", "Checklist two")
    return SimpleUploadedFile(name, data, "application/pdf")


def texts(data: bytes) -> list[str]:
    return [" ".join(p.extract_text().split()) for p in PdfReader(io.BytesIO(data)).pages]


# --- The upload -------------------------------------------------------------------------------


def test_an_upload_is_laid_out_again_scanned_and_kept_once(board):  # noqa: F811
    def script(writer):
        script = {"/S": NameObject("/JavaScript"), "/JS": TextStringObject("app.alert('x')")}
        writer.root_object[NameObject("/OpenAction")] = DictionaryObject(
            {NameObject(k): v for k, v in script.items()}
        )
        writer.add_attachment("inside.txt", b"hidden words")

    data = make_pdf("Checklist one", "Checklist two", edit=script)
    made = mail_attachments.add(upload(data=data), actor=board)
    assert made.words == "Transition checklist (2 pages)"
    name, kept, kind = mail_attachments.email_file(made)
    assert (name, kind) == ("Transition checklist.pdf", "application/pdf")
    assert texts(kept) == ["Checklist one", "Checklist two"]
    assert b"app.alert" not in kept and b"hidden words" not in kept
    assert b"JavaScript" not in kept and b"EmbeddedFile" not in kept
    assert mail_attachments.add(upload(data=data), actor=board) == made
    assert MailAttachment.objects.count() == Attachment.objects.count() == 1
    with system_access("t"):
        event = AuditEvent.objects.get(action="mail_attachment.added")
    assert event.metadata == {"attachment_id": made.pk, "pages": 2}


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("Transition_checklist (v2).pdf", "Transition checklist (v2)"),
        ("{owner_names} **bold**.pdf", "owner names bold"),
        ("C:\\Users\\x\\List.pdf", "List"),
        ("<b>.pdf", "b"),
        ("__.pdf", "Attachment"),
        ("\u0421\u043f\u0438\u0441\u043e\u043a.pdf", "Attachment"),  # letters the PDF fonts lack
        ("R\u00e9sum\u00e9.pdf", "R\u00e9sum\u00e9"),
    ],
)
def test_its_name_is_only_words(name, title):
    assert mail_attachments.title_of(name) == title


def test_what_cannot_go_with_a_mailing_is_refused_with_the_reason(board, monkeypatch):  # noqa: F811
    def refused(match, **kw):
        with pytest.raises(mail_attachments.AttachmentError, match=match):
            mail_attachments.add(upload(**kw), actor=board)

    refused("not added", name="list.docx", data=b"PK\x03\x04")
    refused("not added", data=b"hello")
    refused("can't be printed", data=b"%PDF-1.7 broken")
    refused("password", data=make_pdf("Secret", edit=lambda wr: wr.encrypt("pass")))
    refused("has 11 pages; at most 10", data=make_pdf(*["Page"] * 11))
    monkeypatch.setattr(mail_attachments, "MAX_BYTES", 10)
    refused("too large")
    assert not MailAttachment.objects.exists() and not Attachment.objects.exists()


@pytest.mark.parametrize(
    ("result", "words"),
    [(ScanResult.INFECTED, "flagged by the malware"), (ScanResult.ERROR, "did not answer")],
)
def test_an_upload_the_scanner_did_not_pass_is_not_kept(board, monkeypatch, result, words):  # noqa: F811
    monkeypatch.setattr(mail_attachments, "scan", lambda f: ScanOutcome(result, "clamd", "timeout"))
    with pytest.raises(mail_attachments.AttachmentError, match=words):
        mail_attachments.add(upload(), actor=board)
    assert not MailAttachment.objects.exists()


def test_only_who_writes_mailings_uploads(owner):  # noqa: F811
    with pytest.raises(PermissionDenied):
        mail_attachments.add(upload(), actor=owner)


def test_a_wide_page_lies_on_its_side_in_print_and_upright_on_a_screen(board):  # noqa: F811
    made = mail_attachments.add(upload(data=make_pdf("Up", "Wide", wide=[1])), actor=board)
    screen = PdfReader(io.BytesIO(mail_attachments.email_file(made)[1])).pages
    paper = PdfReader(io.BytesIO(mail_attachments.sheets(made))).pages
    assert [p.rotation for p in screen] == [0, 90]
    assert [p.rotation for p in paper] == [0, 0]
    assert {(p.mediabox.width, p.mediabox.height) for p in paper} == {(612, 792)}


def test_a_sheet_keeps_its_foot_free():
    for size in ((612, 792), (612, 1008), (300, 200), (2000, 2000)):
        _w, _h, scale, left, bottom = pdf_sheets.fit_mail(*size)
        assert scale <= 1 and left >= -0.01 and bottom >= pdf_sheets.MAIL_FOOT - 0.01


# --- Who may open it --------------------------------------------------------------------------


def opens(client, user, made) -> int:
    client.force_login(user)
    return client.get(reverse("mail_attachment", args=[made.pk])).status_code


def test_nobody_else_opens_an_attachment_until_it_goes_with_something_of_theirs(client, w, board):  # noqa: F811
    reader = make_member(lots=[w["lots"][0]])
    made = mail_attachments.add(upload(), actor=board)
    assert opens(client, board, made) == 200
    assert opens(client, w["board"], made) == 200  # any board member
    assert opens(client, w["manager"], made) == 404  # it may belong to a board letter
    assert opens(client, reader, made) == 404
    from comms import services

    services.publish_announcement(**{**ANNOUNCE, "audience": "board"}, actor=board, attachment=made)
    assert opens(client, reader, made) == 404
    news = services.publish_announcement(**ANNOUNCE, actor=board, attachment=made)
    assert opens(client, reader, made) == opens(client, w["manager"], made) == 200
    services.set_taken_down(news, down=True, actor=board)
    assert opens(client, reader, made) == 404


def test_the_form_takes_only_ones_own_upload_or_the_one_already_there(board, board2, w):  # noqa: F811
    made = mail_attachments.add(upload(), actor=board)
    assert mail_attachments.chosen(board, str(made.pk)) == made
    assert mail_attachments.chosen(board2, str(made.pk)) is None
    assert mail_attachments.chosen(board2, str(made.pk), kept=made.pk) == made
    assert mail_attachments.chosen(board, "7:x") is None


def test_the_manager_cannot_name_a_board_members_upload(client, board, w):  # noqa: F811
    made = mail_attachments.add(upload(), actor=board)
    client.force_login(w["manager"])
    page = client.post(
        reverse("paper_mail_new"), {**PAPER, "attachment_id": made.pk, "step": "create"}
    )
    assert "Choose the attachment again." in page.content.decode()
    assert not Mailing.objects.unscoped("t").exists()


# --- Paper mail -------------------------------------------------------------------------------


def paper(client, **data):
    return client.post(reverse("paper_mail_new"), {**PAPER, **data})


def test_a_mailing_prints_it_behind_every_letter(client, w):  # noqa: F811
    client.force_login(w["manager"])
    shown = paper(client, step="preview", attachment=upload()).content.decode()
    made = MailAttachment.objects.get()
    assert "Transition checklist (2 pages)" in shown  # the form keeps it
    assert f'name="attachment_id" value="{made.pk}"' in shown
    preview = texts(paper(client, step="preview_pdf", attachment_id=made.pk).content)
    paper(client, step="create", attachment_id=made.pk)
    mailing = Mailing.objects.unscoped("t").get()
    assert mailing.shared_values["attachment"] == made.pk
    assert mailing.body.endswith("Attached: Transition checklist (2 pages).")
    data, pages = papermail.letters_pdf(mailing, duplex=False)
    assert texts(data) == preview and pages == len(preview) == 3 * mailing.letters_count
    assert "Attached: Transition checklist (2 pages)." in preview[0]
    assert preview[1:3] == ["Checklist one", "Checklist two"] == preview[4:6]
    _data, pages = papermail.letters_pdf(mailing, duplex=True)
    assert pages == 4 * mailing.letters_count  # each letter starts on a front side
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert 'data-testid="paper-attachment"' in page and "paper-enclosure" not in page


def test_the_mail_service_gets_it_and_it_is_priced(w):  # noqa: F811
    made = mail_attachments.add(upload(data=make_pdf("Up", "Wide", wide=[1])), actor=w["board"])
    args = {"actor": w["board"], "defaults": papermail.source_defaults(), "body": "Hello."}
    plain = papermail.create_mailing(subject="Plain", **args)
    mailing = papermail.create_mailing(subject="With", attachment=made, **args)
    letter = papermail.letters(mailing)[0]
    one = print_mail.service_letter(mailing, letter)
    assert one.pages == len(texts(one.pdf)) == 3
    # Its page's price and what a send authorizes count the attachment too.
    assert [p.pages for p in print_mail.plan(mailing).pieces][:1] == [3]
    assert [p.pages for p in print_mail.plan(plain).pieces][:1] == [1]
    assert one.own_page == print_mail.service_letter(plain, letter).own_page
    assert papermail.has_enclosure(mailing) and not papermail.has_enclosure(plain)
    assert combine.why_not(mailing).startswith("It has an attachment")
    assert "{" not in papermail.rendered_text(mailing, letter)["body"]


def test_a_delinquency_notice_takes_none(client, w):  # noqa: F811
    made = mail_attachments.add(upload(), actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_new") + "?template=first").content.decode()
    assert 'name="attachment"' not in page
    with pytest.raises(papermail.PaperMailError, match="can't go with"):
        papermail.create_mailing(
            actor=w["board"],
            defaults=papermail.source_defaults(template="first"),
            subject="x",
            body="y",
            attachment=made,
        )


# --- Announcements ----------------------------------------------------------------------------


def announce(client, **data):
    return client.post(
        reverse("announcements"), {**ANNOUNCE, send_confirm.FIELD: send_confirm.YES, **data}
    )


def test_a_mailed_announcement_carries_it_by_email_and_on_paper(client, w):  # noqa: F811
    client.force_login(w["manager"])
    preview = texts(
        announce(client, also_mail="on", step="preview_pdf", attachment=upload()).content
    )
    assert preview[1:3] == ["Checklist one", "Checklist two"]
    announce(client, also_mail="on", attachment=upload())
    with system_access("t"):
        comm = OwnerCommunication.objects.get()
    assert MailAttachment.objects.count() == 1
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    assert 'data-testid="notice-attachment"' in page
    assert owner_comms.sending_cost(comm)["pages"] == 3
    # Two approvals at the High security level.
    st = owner_comms.approve_with(comm, [w["board"], make_member(board=True)])
    owner_comms.deliver_emails(comm)
    assert mail.outbox
    for message in mail.outbox:
        assert "Attached: Transition checklist (2 pages)." in message.body
        ((name, data, kind),) = message.attachments
        assert name == "Transition checklist.pdf" and kind == "application/pdf"
        assert texts(data) == ["Checklist one", "Checklist two"]
    with system_access("t"):
        mailing = Mailing.objects.get(pk=st.release.mailing_id)
        news = Announcement.objects.get(communication=comm)
    assert texts(papermail.letters_pdf(mailing, duplex=False)[0]) == preview
    assert news.attachment == MailAttachment.objects.get()
    page = client.get(reverse("announcement_detail", args=[news.pk])).content.decode()
    assert 'data-testid="announcement-attachment"' in page
    copy = texts(client.get(reverse("announcement_pdf", args=[news.pk])).content)
    assert copy[-1] == "Checklist two"
    # An email that did not arrive: the paper copy has it too.
    with system_access("t"):
        emailed = owner_comms.email_people(comm)
    (made, *_rest) = owner_comms.paper_instead(comm, [emailed[0]], reason="bounced")
    again = Mailing.objects.unscoped("t").get(pk=made)
    assert again.shared_values["attachment"] == news.attachment_id
    for file in Attachment.objects.all():
        file.file.storage.delete(file.file.name)
    page = client.get(reverse("announcement_pdf", args=[news.pk]), follow=True)
    assert page.status_code == 200 and "file can&#x27;t be read" in page.content.decode()


def test_a_plain_announcement_emails_it_and_a_correction_can_keep_it(client, w):  # noqa: F811
    client.force_login(w["board"])
    make_member(lots=[w["lots"][0]])
    with mock.patch("comms.tasks.email_announcement.defer"):
        announce(client, attachment=upload())
        news = Announcement.objects.get()
        email_announcement(news.pk)
        assert mail.outbox and all(len(m.attachments) == 1 for m in mail.outbox)
        assert "Attached: Transition checklist (2 pages)." in mail.outbox[0].body
        page = client.get(reverse("announcement_detail", args=[news.pk])).content.decode()
        assert f'name="attachment_id" value="{news.attachment_id}"' in page
        url = reverse("announcement_correct", args=[news.pk])
        client.force_login(w["manager"])  # not the one who uploaded it
        client.post(
            url,
            {
                "title": "Correction: Pool opening",
                "body": "June 1.",
                "attachment_id": news.attachment_id,
                send_confirm.FIELD: send_confirm.YES,
            },
        )
    fixed = Announcement.objects.latest("pk")
    assert fixed != news and fixed.attachment_id == news.attachment_id


def test_a_file_that_cannot_be_read_holds_the_email_back(client, w):  # noqa: F811
    client.force_login(w["board"])
    make_member(lots=[w["lots"][0]])
    with mock.patch("comms.tasks.email_announcement.defer"):
        announce(client, attachment=upload())
    news = Announcement.objects.get()
    for file in Attachment.objects.all():
        file.file.storage.delete(file.file.name)
    mail.outbox.clear()
    with pytest.raises(EmailUnavailable):  # the worker tries it again later
        email_announcement(news.pk)
    assert not mail.outbox


def test_a_correction_saved_again_from_another_page_keeps_the_file_chosen_last(board):  # noqa: F811
    def saved(was, now):
        post = {"body": f"Was {was}, now {now}.", "attachment_was": was, "attachment_id": now}
        draft = drafts.save(board, drafts.CORRECTION, post, key="1")
        return draft.data.get("attachment_id", ""), draft.two_files

    assert saved("4", "") == ("", False)  # taken off on the first page
    assert saved("4", "4") == ("", False)  # a second page only had what it started with
    assert saved("4", "9") == ("9", True)
    assert saved("4", "4") == ("9", False)
    assert saved("9", "7") == ("7", True)
    assert saved("9", "9") == ("7", False)  # opened from the draft before that
    assert saved("4", "") == ("", True)


def test_the_page_carries_the_attachment_it_was_opened_with(client, w):  # noqa: F811
    client.force_login(w["board"])
    with mock.patch("comms.tasks.email_announcement.defer"):
        announce(client, attachment=upload())
    news = Announcement.objects.get()
    page = client.get(reverse("announcement_detail", args=[news.pk])).content.decode()
    was = f'name="attachment_was" value="{news.attachment_id}"'
    assert was in page
    url = reverse("announcement_correct", args=[news.pk])
    post = {"attachment_was": news.attachment_id, "attachment_id": news.attachment_id}
    # A mistake elsewhere on the form: shown again, it still knows what it started with.
    wrong = {**post, "title": "", "body": "", "attachment": upload("New.pdf", make_pdf("New"))}
    page = client.post(url, wrong).content.decode()
    assert was in page and "New (1 page)" in page


@pytest.mark.parametrize("error", [OSError("gone"), RuntimeError("the file store is away")])
def test_any_fault_of_the_file_store_is_an_attachment_that_cannot_be_read(board, error):  # noqa: F811
    made = mail_attachments.add(upload(), actor=board)
    with (
        mock.patch("django.db.models.fields.files.FieldFile.open", side_effect=error),
        pytest.raises(mail_attachments.AttachmentError, match="can't be read"),
    ):
        mail_attachments.email_file(made)


def test_a_notices_emails_wait_for_a_file_that_cannot_be_read(client, w):  # noqa: F811
    from comms.background_kinds import owner_communication
    from core.background import TryLater
    from core.models import BackgroundRun

    client.force_login(w["manager"])
    announce(client, also_mail="on", attachment=upload())
    with system_access("t"):
        comm = OwnerCommunication.objects.get()
    owner_comms.approve_with(comm, [w["board"], make_member(board=True)])
    run = BackgroundRun.objects.get(params__communication_id=comm.pk)
    people = owner_comms.email_people(comm)
    for file in Attachment.objects.all():
        file.file.storage.delete(file.file.name)
    mail.outbox.clear()
    for _wait in owner_comms.EMAIL_RETRY_MINUTES:
        with pytest.raises(TryLater, match="attachment could not be read"):
            owner_communication(run, lambda *a: None)
        run.refresh_from_db()
        assert run.params["left"] == people and not run.params["failed"]
    words, _url = owner_communication(run, lambda *a: None)  # then on paper
    assert "A paper copy for" in words and not mail.outbox
    run.refresh_from_db()  # a restart now emails none of those whose letter is made
    assert run.params["failed"] == people and run.done == len(people)


def test_an_upload_whose_file_was_lost_is_stored_again(board):  # noqa: F811
    data = make_pdf("Checklist")
    made = mail_attachments.add(upload(data=data), actor=board)
    lost = Attachment.objects.get()
    lost.file.storage.delete(lost.file.name)
    assert mail_attachments.add(upload(data=data), actor=board) == made
    assert Attachment.objects.count() == 2
    assert texts(mail_attachments.email_file(made)[1]) == ["Checklist"]


def test_an_accent_in_the_name_stays_in_the_download(client, board):  # noqa: F811
    made = mail_attachments.add(upload("Caf\u00e9 menu.pdf"), actor=board)
    fresh(client, board)
    got = client.get(reverse("mail_attachment", args=[made.pk]))["Content-Disposition"]
    assert got == "attachment; filename*=utf-8''Caf%C3%A9%20menu.pdf"


def test_a_draft_keeps_it_and_taking_it_off_works(client, w):  # noqa: F811
    client.force_login(w["board"])
    announce(client, step="save_draft", attachment=upload())
    draft = SavedDraft.objects.get()
    made = MailAttachment.objects.get()
    assert draft.data["attachment_id"] == str(made.pk)
    page = client.get(reverse("announcements") + f"?draft={draft.pk}").content.decode()
    assert 'data-testid="attached-now"' in page
    with mock.patch("comms.tasks.email_announcement.defer"):
        announce(client, attachment_id=made.pk, attachment_remove="on")
    assert Announcement.objects.get().attachment is None


def test_a_refused_file_stops_the_announcement_and_says_why(client, w):  # noqa: F811
    client.force_login(w["board"])
    page = announce(client, attachment=upload(data=b"%PDF-1.7 broken")).content.decode()
    assert "can&#x27;t be printed" in page and ANNOUNCE["body"] in page
    assert not Announcement.objects.exists()


# --- Board letters ----------------------------------------------------------------------------


def test_a_board_letter_is_agreed_signed_mailed_and_emailed_with_it(
    client,
    board,  # noqa: F811
    board2,  # noqa: F811
    owner,  # noqa: F811
    home,  # noqa: F811
):
    made = mail_attachments.add(upload(), actor=board)
    letter = signed_letter(
        client,
        board,
        board2,
        owner=key(owner, home),
        recipient_name="",
        recipient_address="",
        attachment=made,
    )
    st = bl.state(letter)
    signed = bl.signed_bytes(st)
    pages = texts(signed)
    assert st.signed.pages == len(pages) == 3
    assert "Attached: Transition checklist (2 pages)." in pages[0]
    # Every page, the attachment's too, has the line that says how to check it.
    assert all(st.envelope.ref in p for p in pages) and pages[2].startswith("Checklist two")
    assert esign.verify_copy(signed, actor=board).outcome == "genuine"
    act(client, letter, "email_owner")
    ((_name, data, _kind),) = mail.outbox[-1].attachments
    assert data == signed


def test_a_copy_saved_again_is_not_called_out_of_order(client, board, board2):  # noqa: F811
    made = mail_attachments.add(upload(), actor=board)
    letter = signed_letter(client, board, board2, attachment=made)
    writer = PdfWriter(clone_from=io.BytesIO(bl.signed_bytes(bl.state(letter))))
    out = io.BytesIO()
    writer.write(out)
    seen = esign.verify_copy(out.getvalue(), actor=board)
    assert seen.outcome == "tampered"
    assert not any("out of order" in d for d in seen.differences)
    assert SignedDocument.objects.count() == 1


def test_changing_the_attachment_is_a_new_wording_to_agree(client, board, board2):  # noqa: F811
    fields = {**WORDING, "certified_note": False}
    letter = bl.create(actor=board, **fields, signers=[f"person:{person_of(board2).pk}"])
    before = bl.state(letter).version.sha256
    bl.agree(letter, actor=board2, version_number=1)
    fresh(client, board)
    url = reverse("board_letter_edit", args=[letter.pk])
    form = {k: v for k, v in fields.items() if k != "certified_note"}
    form["signer_1"] = f"person:{person_of(board2).pk}"
    client.post(url, {**form, "attachment": upload()})
    st = bl.state(letter)
    assert st.version.number == 2 and st.status == bl.DRAFT and st.version.sha256 != before
    assert st.version.attachment.words == "Transition checklist (2 pages)"
    page = client.get(reverse("board_letter", args=[letter.pk])).content.decode()
    assert 'data-testid="letter-attachment"' in page
    preview = client.get(reverse("board_letter_preview", args=[letter.pk]))
    assert texts(preview.content)[-1] == "Checklist two"
    # Another board member changes the words: the attachment stays.
    fresh(client, board2)
    client.post(url, {**form, "body": "New words.", "attachment_id": st.version.attachment_id})
    assert bl.state(letter).version.attachment_id == st.version.attachment_id
    client.post(
        url,
        {
            **form,
            "body": "New words.",
            "attachment_id": st.version.attachment_id,
            "attachment_remove": "on",
        },
    )
    assert bl.state(letter).version.number == 4 and bl.state(letter).version.attachment is None


def test_the_same_file_under_a_better_name_is_a_new_wording(board, board2):  # noqa: F811
    fields = {**WORDING, "signers": [f"person:{person_of(board2).pk}"]}
    data = make_pdf("Checklist")
    first = mail_attachments.add(upload("scan0001.pdf", data), actor=board)
    letter = bl.create(actor=board, **fields, attachment=first)
    better = mail_attachments.add(upload("Transition checklist.pdf", data), actor=board)
    bl.revise(letter, actor=board, **fields, attachment=better)
    assert bl.state(letter).version.attachment == better


def test_an_agreed_letter_opens_when_its_file_cannot_be_read(client, board, board2):  # noqa: F811
    fields = {**WORDING, "signers": [f"person:{person_of(board2).pk}"]}
    letter = bl.create(
        actor=board, **fields, attachment=mail_attachments.add(upload(), actor=board)
    )
    bl.agree(letter, actor=board2, version_number=1)
    for file in Attachment.objects.all():
        file.file.storage.delete(file.file.name)
    fresh(client, board)
    assert client.get(reverse("board_letter", args=[letter.pk])).status_code == 200
