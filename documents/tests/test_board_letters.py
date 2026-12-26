"""Board letters (D-LETTERS, owner 2026-12-21): write a letter to someone
outside the owner list, the board agrees the wording, it is signed in the
portal with the signers' pictures on its signature lines, then mailed by
PostGrid (a fake: nothing reaches the network) or by hand. Append-only
records, board-only pages, audit without the letter's words. Fictional data
only."""

from __future__ import annotations

import datetime
import io
import itertools

import pytest
import time_machine
from django.urls import reverse
from pypdf import PdfReader

from audit.models import AuditEvent
from comms import postgrid
from comms.tests.test_print_mail import LIVE_KEY, TEST_KEY, FakePostGrid
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from documents import board_letters as bl
from documents import esign
from documents.models import (
    BoardLetter,
    BoardLetterEvent,
    BoardLetterVersion,
    SignatureEvent,
    SignerSlot,
)
from documents.tests.test_esign import fresh, name_of, person_of, signed_bytes
from documents.tests.test_esign_pictures import images_on
from operations import services as ops

pytestmark = pytest.mark.django_db

WORDING = {
    "recipient_name": "Lakeview Property Services",
    "recipient_address": "100 Example Road\nSuite 2\nAnytown, PA 19380",
    "subject": "Notice of termination of the management agreement",
    "salutation": "Dear Lakeview Property Services:",
    "body": "The board gives notice under section 9.\n\nThank you for your service.",
    "closing": "Sincerely,",
    "certified_note": True,
}


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """The High level: the writer never agrees their own wording alone."""


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def board2():
    return make_member(board=True)


def write(board, signers, **changes):
    lines = [f"person:{person_of(u).pk}" for u in signers]
    return bl.create(actor=board, **{**WORDING, **changes}, signers=lines)


def sign_all(client, envelope, users, picture="dancing"):
    for user in users:
        slot = SignerSlot.objects.unscoped("test").get(
            envelope=envelope, user=user, replaced_by__isnull=True
        )
        fresh(client, user)
        client.post(
            reverse("signature_sign", args=[slot.pk]),
            {
                "action": "sign",
                "consent": "on",
                "typed_name": name_of(user),
                "fingerprint": envelope.original_sha256,
                "picture": picture,
                "save_picture": "on",
            },
        )


def agreed_letter(board, board2, signers=None):
    letter = write(board, signers or [board, board2])
    bl.agree(letter, actor=board2, version_number=1)
    return letter


# --- Write and agree ------------------------------------------------------------------------


def test_a_new_letter_is_a_draft_the_writer_cannot_agree_alone(board, board2):
    letter = write(board, [board])
    st = bl.state(letter)
    assert letter.ref.startswith("L-") and st.status == bl.DRAFT and st.version.number == 1
    with pytest.raises(bl.LetterError, match="Another board member"):
        bl.agree(letter, actor=board, version_number=1)
    bl.agree(letter, actor=board2, version_number=1)
    assert bl.state(letter).status == bl.AGREED


def test_nobody_agrees_a_letter_to_themselves_alone(client, board, board2):
    """Own matters (D65) hold where one board member is enough: the writer's letter to
    themselves or to their home waits for another board member, and is on no list of theirs."""
    from core import approval_rules as ar
    from core import setup_mode
    from core.tests.test_approval_rules import fresh as checked

    ar._record(bl.AGREE_RULE, ar.APPROVERS, ar.ONE, actor=None, how="t")
    ar.forget()
    home = LotFactory(street_address="45 Example Lane")
    writer = make_member(board=True, lots=[home])
    other = write(writer, [writer])
    with time_machine.travel(datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=9)):
        named = write(writer, [writer], recipient_name=name_of(writer))
        housed = write(writer, [writer], recipient_address="45 Example Lane\nAnytown, PA 19380")
    fresh(client, writer)
    ar._record(bl.AGREE_RULE, ar.ESCALATE, 3, actor=None, how="t")  # the days waited neither
    ar.forget()
    for letter in (named, housed):
        assert not bl.writer_could_agree(bl.state(letter).version, writer)
        with pytest.raises(bl.LetterError, match="to you, your home"):
            bl.agree(letter, actor=writer, version_number=1, request=checked(writer))
        page = client.get(reverse("board_letter", args=[letter.pk])).content.decode()
        assert "another board member agrees it" in page
        assert "Agree the wording</button>" not in page
    listed = " ".join(i.url for i in items_for(writer))
    assert reverse("board_letter", args=[other.pk]) in listed
    assert reverse("board_letter", args=[named.pk]) not in listed
    assert bl.writer_could_agree(bl.state(other).version, writer)
    bl.agree(named, actor=board2, version_number=1)
    assert bl.state(named).status == bl.AGREED
    # In setup mode the writer may finish it alone, so it is on their list too.
    setup_mode.start(reason="fresh install")
    assert reverse("board_letter", args=[housed.pk]) in " ".join(i.url for i in items_for(writer))
    bl.agree(housed, actor=writer, version_number=1, request=checked(writer))
    assert bl.state(housed).status == bl.AGREED


def test_agreeing_is_bound_to_the_version_shown(board, board2):
    letter = write(board, [board])
    bl.revise(letter, actor=board, **{**WORDING, "subject": "Changed"}, signers=["board"])
    with pytest.raises(bl.LetterError, match="changed since you opened"):
        bl.agree(letter, actor=board2, version_number=1)


def test_a_change_after_agreeing_is_a_new_version_needing_agreement(board, board2):
    letter = agreed_letter(board, board2)
    v2 = bl.revise(
        letter, actor=board2, **{**WORDING, "body": "New words."}, signers=["office:president"]
    )
    st = bl.state(letter)
    assert v2.number == 2 and st.status == bl.DRAFT and st.agreed is None
    with pytest.raises(bl.LetterError):
        bl.send_for_signing(letter, actor=board)
    with pytest.raises(bl.LetterError, match="Nothing changed"):
        bl.revise(
            letter, actor=board2, **{**WORDING, "body": "New words."}, signers=["office:president"]
        )
    bl.agree(letter, actor=board, version_number=2)  # board2 wrote v2
    assert bl.state(letter).status == bl.AGREED
    assert BoardLetterVersion.objects.filter(letter=letter).count() == 2


@pytest.mark.parametrize(
    "change, words",
    [
        ({"recipient_name": " "}, "recipient"),
        ({"recipient_address": ""}, "address"),
        ({"subject": ""}, "subject"),
        ({"body": "  "}, "Write the letter"),
        ({"recipient_address": "1\n2\n3\n4\n5\n6"}, "five lines"),
    ],
    ids=["name", "address", "subject", "body", "long-address"],
)
def test_a_letter_needs_its_parts(board, change, words):
    with pytest.raises(bl.LetterError, match=words):
        write(board, [board], **change)


def test_a_letter_needs_a_signer_the_portal_knows(board):
    with pytest.raises(bl.LetterError):
        bl.create(actor=board, **WORDING, signers=[])
    with pytest.raises(bl.LetterError):
        bl.create(actor=board, **WORDING, signers=["somebody:else"])


def test_comments_are_kept_with_the_version(board, board2):
    letter = write(board, [board])
    bl.comment(letter, actor=board2, text="Say which section of the contract.")
    [c] = [e for e in bl.state(letter).events if e.kind == "comment"]
    assert c.version.number == 1 and c.actor == board2


# --- Sign -------------------------------------------------------------------------------------


def test_the_agreed_letter_is_signed_with_pictures_on_its_lines(client, board, board2):
    letter = agreed_letter(board, board2)
    envelope = bl.send_for_signing(letter, actor=board)
    slots = list(SignerSlot.objects.unscoped("test").filter(envelope=envelope))
    assert len(slots) == 2 and all(s.spot and s.spot[0] == 1 for s in slots)
    # Side by side on one row, in signer order (owner 2026-12-21).
    assert slots[0].spot_y == slots[1].spot_y and slots[0].spot_x < slots[1].spot_x
    assert bl.state(letter).status == bl.SIGNING
    with pytest.raises(bl.LetterError):
        bl.revise(letter, actor=board, **WORDING, signers=["board"])
    sign_all(client, envelope, [board, board2])
    st = bl.state(letter)
    assert st.status == bl.SIGNED
    data = signed_bytes(envelope)
    assert images_on(data, 0) == 2  # both signatures on the letter
    text = PdfReader(io.BytesIO(data)).pages[0].extract_text()
    assert "Lakeview Property Services" in text and bl.CERTIFIED_LINE in text
    assert name_of(board) in text and name_of(board2) in text
    events = SignatureEvent.objects.filter(envelope=envelope, kind="signed")
    assert all(e.adopted is not None for e in events)


def test_a_decline_keeps_it_signing_until_the_signing_is_canceled(client, board, board2):
    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    esign.decline(slot, actor=board2, reason="Wrong date")
    st = bl.state(letter)
    assert st.status == bl.SIGNING and st.envelope_status == esign.DECLINED
    with pytest.raises(bl.LetterError):  # the open signing could still complete
        bl.revise(letter, actor=board, **{**WORDING, "body": "Fixed."}, signers=["board"])
    with pytest.raises(bl.LetterError):
        bl.set_aside(letter, actor=board, reason="Not now")
    client.force_login(board)
    page = client.get(reverse("board_letter", args=[letter.pk]))
    assert b'data-testid="letter-declined"' in page.content
    esign.cancel(envelope, actor=board, reason="Wording changes")
    st = bl.state(letter)
    assert st.status == bl.DRAFT and st.sent is not None
    with pytest.raises(bl.LetterError, match="new version"):  # the canceled version stays canceled
        bl.agree(letter, actor=board2, version_number=1)
    bl.revise(letter, actor=board, **{**WORDING, "body": "Fixed."}, signers=["board"])
    assert bl.state(letter).status == bl.DRAFT


def test_a_replacement_signs_a_letter_on_the_certificate_only(client, board, board2):
    other = make_member(board=True)
    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    assert slot.spot is not None
    new = esign.replace_signer(slot, actor=board, person=person_of(other), reason="Away")
    assert new.spot is None  # the letter prints the first signer's name under that line
    sign_all(client, envelope, [other])
    assert images_on(signed_bytes(envelope), 0) == 0


def test_a_letter_signing_never_takes_an_uploaded_new_version(board, board2):
    from django.core.files.uploadedfile import SimpleUploadedFile

    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    changed = SimpleUploadedFile("other.pdf", b"%PDF-1.4 other", content_type="application/pdf")
    with pytest.raises(esign.EsignError, match="board letter"):
        esign.new_version(envelope, actor=board, file=changed, reason="Other words")
    assert bl.state(letter).status == bl.SIGNING


def test_a_committee_never_signs_a_board_letter(board):
    from governance.models import Committee

    committee = Committee.objects.create(name="Landscaping", created_by=board)
    assert all(not v.startswith("committee:") for v, _ in bl.signer_choices())
    with pytest.raises(bl.LetterError, match="board members or officers"):
        bl.create(actor=board, **WORDING, signers=[f"committee:{committee.pk}"])


def test_preview_is_the_letter_as_printed(client, board, board2):
    letter = write(board, [board2])
    client.force_login(board2)
    response = client.get(reverse("board_letter_preview", args=[letter.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    assert response["Content-Security-Policy"].startswith("default-src 'none'")
    text = PdfReader(io.BytesIO(response.content)).pages[0].extract_text()
    assert "Notice of termination" in text


# --- Mail ---------------------------------------------------------------------------------


@pytest.fixture
def signed(client, board, board2):
    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    sign_all(client, envelope, [board2])
    assert bl.state(letter).status == bl.SIGNED
    return letter


def test_signing_leads_back_to_the_letter_to_mail_it(client, board, board2):
    """Owner 2026-12-23: after signing "I had to navigate my own way back to the sending page"."""
    from django.utils import timezone

    letter = agreed_letter(board, board2)
    envelope = bl.send_for_signing(letter, actor=board)
    url = reverse("board_letter", args=[letter.pk])

    def signing_page(user):
        slot = SignerSlot.objects.unscoped("test").get(envelope=envelope, user=user)
        client.force_login(user)
        return client.get(reverse("signature_sign", args=[slot.pk])).content.decode()

    assert "letter-next" not in signing_page(board)  # not signed yet: sign first
    sign_all(client, envelope, [board])
    page = signing_page(board)
    assert f"Still to sign: {name_of(board2)}." in page and f'href="{url}"' in page
    assert "Mail the signed letter" not in page

    sign_all(client, envelope, [board2])
    detail = client.get(reverse("signature_detail", args=[envelope.pk])).content.decode()
    for page in (signing_page(board), signing_page(board2), detail):
        assert f'href="{url}#mail"' in page and "Next: mail the letter" in page
    assert 'id="mail"' in client.get(url).content.decode()
    client.force_login(board)
    assert any(f"Mail the signed letter {letter.ref}" in i.title for i in bl.my_items(board))

    today = timezone.localdate()
    bl.mailed_by_hand(letter, actor=board, mailed_on=today, mail_class="first_class")
    page = signing_page(board)
    assert "Next: mail the letter" not in page and f"Letter {letter.ref}: Mailed." in page


def test_only_someone_who_sees_board_letters_is_led_to_one(client, board, board2):
    letter = agreed_letter(board, board2, signers=[board2])
    envelope = bl.send_for_signing(letter, actor=board)
    assert bl.next_step(envelope, board)["letter"] == letter
    assert bl.next_step(envelope, make_member(roles=[Role.MANAGER])) is None
    assert bl.next_step(envelope, make_member()) is None
    slot = SignerSlot.objects.unscoped("test").get(envelope=envelope)
    esign.decline(slot, actor=board2, reason="Wrong date")
    declined = bl.next_step(envelope, board)
    assert declined["words"] == "a signer declined" and not declined["waiting"]


def test_a_hand_mailing_is_never_dated_before_the_signing(board, signed):
    """Stand-in SIR-518: the mailing date is compared with the local signing
    date, with no day of allowance."""
    from django.utils import timezone

    st = bl.state(signed)
    signed_on = timezone.localtime(st.signed.created_at).date()
    with pytest.raises(bl.LetterError):
        bl.mailed_by_hand(
            signed,
            actor=board,
            mailed_on=signed_on - datetime.timedelta(days=1),
            mail_class=bl.FIRST_CLASS,
        )
    bl.mailed_by_hand(signed, actor=board, mailed_on=signed_on, mail_class=bl.FIRST_CLASS)


def test_mailed_by_hand_once(board, signed):
    bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.CERTIFIED)
    st = bl.state(signed)
    assert st.status == bl.MAILED and st.end.mail_class == bl.CERTIFIED
    with pytest.raises(bl.LetterError):
        bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.FIRST_CLASS)
    with pytest.raises(bl.LetterError):
        bl.set_aside(signed, actor=board, reason="Changed our minds")


def test_only_a_signed_letter_is_mailed(board, board2):
    letter = agreed_letter(board, board2)
    with pytest.raises(bl.LetterError, match="signed"):
        bl.mailed_by_hand(letter, actor=board, mailed_on=None, mail_class=bl.FIRST_CLASS)


@pytest.fixture
def fake_postgrid(settings, monkeypatch):
    settings.POSTGRID_API_KEY = TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    profile = CommunityProfile.get()
    profile.legal_name = "Example Farms HOA"
    profile.letterhead = "Example Farms HOA\n9 Office Park\nAnytown, PA 19380\ninfo@example.com"
    profile.save()
    return fake


def test_postgrid_test_mode_takes_a_certified_letter_and_mails_nothing(
    board, signed, fake_postgrid
):
    ops.save_category(code="5350", name="Postage and printing", actor=board)
    event = bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED_RECEIPT)
    assert len(fake_postgrid.letters()) == 2  # certified and a First-Class copy
    assert event.live is False and event.invoice is None and event.mailed_on is None
    assert len(event.provider_orders.split()) == 2
    # Test mode mails nothing, so the letter is still ready to mail.
    st = bl.state(signed)
    assert st.status == bl.SIGNED and st.end is None
    audit = AuditEvent.objects.get(action="board_letter.closed")
    assert audit.metadata["how"] == "mailed_service" and audit.metadata["live"] is False
    bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.CERTIFIED)
    assert bl.state(signed).status == bl.MAILED


def test_a_letter_says_that_its_address_is_cut(client, board, board2, signed, monkeypatch):
    """#533 BUG-002, #537: only the printed letter showed it."""
    from core import pdf

    fresh(client, board)
    url = reverse("board_letter", args=[signed.pk])
    page = client.get(url).content.decode()
    assert "letter-address-cut" not in page and "letter-window" not in page
    monkeypatch.setattr(pdf, "address_cut", lambda recipient: len(recipient) > 1)
    monkeypatch.setattr(pdf, "window_in_zone", lambda recipient: len(recipient) < 2)
    assert 'data-testid="letter-window"' in client.get(url).content.decode()
    # Before it is signed, while the address can still be changed.
    agreed = agreed_letter(board, board2)
    page = client.get(reverse("board_letter", args=[agreed.pk])).content.decode()
    assert 'data-testid="letter-address-cut"' in page


def test_without_expense_lines_the_letter_says_where_to_add_one(
    client, board, signed, fake_postgrid, monkeypatch
):
    """Owner 2026-12-23, a new portal: "I don't have an expense line to pick"."""
    from comms import print_mail
    from ledger import chart

    fresh(client, board)
    # Test mode invoices nothing: the test letter can go without one.
    page = client.get(reverse("board_letter", args=[signed.pk])).content.decode()
    assert 'data-testid="no-expense-lines"' not in page and 'data-testid="mail-service"' in page
    assert 'data-testid="test-no-line"' in page and 'id="id_category"' not in page
    monkeypatch.setattr(print_mail, "test_mode", lambda which=None: False)
    page = client.get(reverse("board_letter", args=[signed.pk])).content.decode()
    assert 'data-testid="no-expense-lines"' in page and 'data-testid="mail-service"' not in page
    assert f'href="{reverse("chart_of_accounts")}"' in page
    # What the note says to do brings the list back.
    chart.add(
        number="5310", name="Postage", kind="expense", fund="", for_expenses=True, actor=board
    )
    page = client.get(reverse("board_letter", args=[signed.pk])).content.decode()
    assert 'data-testid="no-expense-lines"' not in page and 'data-testid="mail-service"' in page
    assert "5310 Postage" in page


@pytest.mark.parametrize("page", ["invoices", "reimbursement_new", "contracts"])
def test_other_forms_that_need_an_expense_line_say_so_too(client, board, page):
    fresh(client, board)
    shown = client.get(reverse(page)).content.decode()
    assert 'data-testid="no-expense-lines"' in shown
    ops.save_category(code="5350", name="Postage", actor=board)
    assert 'data-testid="no-expense-lines"' not in client.get(reverse(page)).content.decode()


def test_the_letters_page_shows_the_cost_and_the_send_authorizes_it(
    client, board, signed, fake_postgrid, settings
):
    """D-SEND-AUTHORIZES: what each way costs is on the page, and the send approves it."""
    settings.POSTGRID_API_KEY = LIVE_KEY
    fake_postgrid.live = True
    line = ops.save_category(code="5390", name="Postage", actor=board)
    cents = bl.estimate(signed_state := bl.state(signed), bl.CERTIFIED)
    assert cents > bl.estimate(signed_state, bl.FIRST_CLASS) > 0
    fresh(client, board)
    url = reverse("board_letter", args=[signed.pk])
    page = client.get(url).content.decode()
    assert f"about ${cents / 100:.2f}" in page and "Sending it authorizes this cost" in page
    event = bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED, category=line)
    event.invoice.refresh_from_db()
    assert (event.invoice.state, event.invoice.amount_cents) == ("approved", cents)
    assert event.invoice.authorization.person == board


def test_a_live_letter_counts_in_the_monthly_postgrid_true_up(
    board, signed, fake_postgrid, settings
):
    """The live letter's estimate was already entered as PostGrid's invoice,
    so the month's true-up counts it and never invoices it again (#443)."""
    from django.utils import timezone

    from comms import postgrid_trueup as trueup

    month = timezone.localdate().replace(day=1)
    dates = trueup.month_dates(month)
    assert trueup.suggested(*dates) == []
    settings.POSTGRID_API_KEY = LIVE_KEY
    fake_postgrid.live = True
    line = ops.save_category(code="5390", name="Legal notices", actor=board)
    event = bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED, category=line)
    assert event.live is True and event.estimated_cents > 0 and event.invoice is not None
    pieces = trueup.suggested(*dates)
    assert [(p.key, p.cents) for p in pieces] == [(f"l{event.pk}", event.estimated_cents)]
    # A lower bill credits the line the letter's invoice used.
    assert trueup._expense_account(pieces) == "5390 Legal notices"
    # A bill equal to the estimates enters nothing more.
    row = trueup.record(month=month, bill_cents=event.estimated_cents, actor=board)
    assert row.difference_cents == 0 and row.invoice is None


def test_a_failure_after_postgrid_accepts_cancels_the_pieces(
    board, signed, fake_postgrid, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("books refused")

    monkeypatch.setattr(bl, "_close", broken)
    with pytest.raises(bl.LetterError, match="2 of 2 piece"):
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    deletes = [c for c in fake_postgrid.calls if c["method"] == "DELETE"]
    assert len(deletes) == 2
    assert bl.state(signed).status == bl.SIGNED
    assert not BoardLetterEvent.objects.filter(letter=signed, kind="mailed_service").exists()


def _refuse_cancel(fake, monkeypatch):
    """PostGrid refuses every cancel until ``allow`` is set."""
    allow = {"on": False}
    real = fake.__call__

    def transport(method, url, data, headers, timeout):
        if method == "DELETE" and not allow["on"]:
            fake.calls.append({"method": method, "url": url, "headers": headers, "data": data})
            return 400, b"{}"
        return real(method, url, data, headers, timeout)

    monkeypatch.setattr(postgrid, "transport", transport)
    return allow


@pytest.mark.parametrize("how", ["second piece refused", "not recorded"])
def test_a_piece_postgrid_did_not_cancel_blocks_another_send(
    client, board, signed, fake_postgrid, settings, monkeypatch, how
):
    """Neither failure may forget an accepted live piece: a retry would mail
    the letter twice (#443)."""
    settings.POSTGRID_API_KEY = LIVE_KEY
    fake_postgrid.live = True
    line = ops.save_category(code="5390", name="Legal notices", actor=board)
    allow = _refuse_cancel(fake_postgrid, monkeypatch)
    real_close = bl._close
    if how == "second piece refused":
        fake_postgrid.fail_letter_after = 1
        taken = 1
    else:

        def broken(*args, **kwargs):
            raise RuntimeError("books refused")

        monkeypatch.setattr(bl, "_close", broken)
        taken = 2

    def send():
        return bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED, category=line)

    with pytest.raises(bl.LetterError, match=f"0 of {taken} piece.*may still be mailed"):
        send()
    left = bl.state(signed).uncanceled
    assert len(left) == taken
    assert AuditEvent.objects.get(action="board_letter.cancel_failed").metadata["count"] == taken

    # Sending works again at PostGrid, but the piece is still there: refused.
    fake_postgrid.fail_letter_after = None
    monkeypatch.setattr(bl, "_close", real_close)
    posted = len(fake_postgrid.letters())
    with pytest.raises(bl.LetterError, match="Not sent"):
        send()
    assert len(fake_postgrid.letters()) == posted
    client.force_login(board)
    assert left[0] in client.get(reverse("board_letter", args=[signed.pk])).content.decode()

    # Canceled at PostGrid: the next press sends it, once.
    allow["on"] = True
    event = send()
    assert event.live and bl.state(signed).uncanceled == []
    assert bl.state(signed).status == bl.MAILED
    assert len(fake_postgrid.letters()) == posted + 2


def test_an_uncanceled_letter_that_went_out_can_be_marked_as_mailed(
    board, signed, fake_postgrid, settings, monkeypatch
):
    settings.POSTGRID_API_KEY = LIVE_KEY
    fake_postgrid.live = True
    line = ops.save_category(code="5390", name="Legal notices", actor=board)
    _refuse_cancel(fake_postgrid, monkeypatch)
    fake_postgrid.fail_letter_after = 1
    with pytest.raises(bl.LetterError):
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED, category=line)
    bl.mailed_by_hand(signed, actor=board, mailed_on=None, mail_class=bl.CERTIFIED)
    assert bl.state(signed).status == bl.MAILED


def test_a_piece_taken_in_the_other_mode_sends_the_board_to_postgrid(board, signed, fake_postgrid):
    """The key says test, PostGrid answers live: that piece would be mailed, and
    its number is not kept, so the page says where to look before another send."""
    fake_postgrid.live = True
    with pytest.raises(bl.LetterError, match="may have taken the letter"):
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    assert bl.state(signed).status == bl.SIGNED


def test_a_letter_postgrid_may_still_mail_is_not_put_aside(
    board, signed, fake_postgrid, settings, monkeypatch
):
    """Stand-in SIR-524: "it won't be sent" is said only once it is true."""
    settings.POSTGRID_API_KEY = LIVE_KEY
    fake_postgrid.live = True
    line = ops.save_category(code="5390", name="Legal notices", actor=board)
    allow = _refuse_cancel(fake_postgrid, monkeypatch)
    fake_postgrid.fail_letter_after = 1
    with pytest.raises(bl.LetterError):
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED, category=line)
    with pytest.raises(bl.LetterError, match="may still be mailed"):
        bl.set_aside(signed, actor=board, reason="Changed our minds")
    assert bl.state(signed).status == bl.SIGNED and bl.state(signed).uncanceled
    allow["on"] = True
    bl.set_aside(signed, actor=board, reason="Changed our minds")
    assert bl.state(signed).uncanceled == [] and bl.state(signed).end is not None


@pytest.mark.parametrize("how", ["unreadable answer", "no answer, then refused"])
def test_a_letter_postgrid_may_have_taken_says_to_look_first(
    board, signed, fake_postgrid, settings, monkeypatch, how
):
    """Stand-in SIR-525: nothing here has its number, so the board looks."""
    settings.POSTGRID_API_KEY = LIVE_KEY
    fake_postgrid.live = True
    line = ops.save_category(code="5390", name="Legal notices", actor=board)
    real, posts = fake_postgrid.__call__, []

    def transport(method, url, data, headers, timeout):
        if method != "POST" or not url.endswith("/letters"):
            return real(method, url, data, headers, timeout)
        posts.append(url)
        if how == "unreadable answer":
            return 200, b"cut off"
        return (503, b"{}") if len(posts) == 1 else (400, b"{}")

    monkeypatch.setattr(postgrid, "transport", transport)
    with pytest.raises(bl.LetterError, match="may have taken the letter"):
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED, category=line)


def test_a_test_piece_left_at_postgrid_is_not_called_mailable(
    board, signed, fake_postgrid, monkeypatch
):
    """Stand-in SIR-528: test mode mails nothing."""
    _refuse_cancel(fake_postgrid, monkeypatch)
    fake_postgrid.fail_letter_after = 1
    with pytest.raises(bl.LetterError) as refused:
        bl.mail_by_service(signed, actor=board, mail_class=bl.CERTIFIED)
    words = str(refused.value)
    assert "may still be mailed" not in words
    assert "0 of 1 piece(s)" in words and "test pieces are never mailed" in words
    assert bl.state(signed).uncanceled == []


def test_an_unreadable_address_is_refused_before_anything_is_sent(
    client, board, board2, fake_postgrid
):
    letter = write(board, [board2], recipient_address="Somewhere nice")
    bl.agree(letter, actor=board2, version_number=1)
    envelope = bl.send_for_signing(letter, actor=board)
    sign_all(client, envelope, [board2])
    with pytest.raises(bl.LetterError, match="US address"):
        bl.mail_by_service(letter, actor=board, mail_class=bl.CERTIFIED)
    assert fake_postgrid.letters() == []


def test_without_the_service_the_page_says_so_and_offers_printing(client, board, signed):
    client.force_login(board)
    page = client.get(reverse("board_letter", args=[signed.pk]))
    assert b'data-testid="service-not-ready"' in page.content
    assert b'data-testid="mailed-hand"' in page.content
    download = client.get(reverse("board_letter_signed", args=[signed.pk]))
    assert download.status_code == 200 and download["Content-Disposition"].startswith("attachment")
    opened = AuditEvent.objects.filter(action="esign.document_opened").last()
    assert opened is not None and opened.metadata["which"] == "signed"


# --- Pages, people, records ---------------------------------------------------------------


def test_the_whole_flow_through_the_pages(client, board, board2):
    client.force_login(board)
    response = client.post(
        reverse("board_letter_new"),
        {**WORDING, "certified_note": "on", "signer_1": f"person:{person_of(board2).pk}"},
    )
    letter = BoardLetter.objects.get()
    assert response.status_code == 302 and response["Location"] == reverse(
        "board_letter", args=[letter.pk]
    )
    page = client.get(reverse("board_letter", args=[letter.pk]))
    assert b"another board member agrees it" in page.content
    client.force_login(board2)
    assert any("Agree the wording" in i.title for i in items_for(board2))
    client.post(
        reverse("board_letter_action", args=[letter.pk]),
        {"action": "comment", "text": "Looks right."},
    )
    client.post(reverse("board_letter_action", args=[letter.pk]), {"action": "agree", "version": 1})
    assert bl.state(letter).status == bl.AGREED
    client.post(reverse("board_letter_action", args=[letter.pk]), {"action": "send"})
    assert bl.state(letter).status == bl.SIGNING


def test_owners_the_manager_and_committee_members_get_404(client, board):
    letter = write(board, [board])
    owner = make_member(lots=[LotFactory()])
    manager = make_member(roles=[Role.MANAGER])
    for who in (owner, manager):
        client.force_login(who)
        for name, args in (
            ("board_letters", []),
            ("board_letter_new", []),
            ("board_letter", [letter.pk]),
            ("board_letter_edit", [letter.pk]),
            ("board_letter_preview", [letter.pk]),
            ("board_letter_signed", [letter.pk]),
        ):
            assert client.get(reverse(name, args=args)).status_code == 404, (who, name)
        response = client.post(
            reverse("board_letter_action", args=[letter.pk]), {"action": "comment", "text": "x"}
        )
        assert response.status_code == 404
    assert not BoardLetterEvent.objects.filter(kind="comment").exists()


def test_records_are_append_only(board, board2):
    letter = agreed_letter(board, board2)
    version = letter.versions.get()
    event = BoardLetterEvent.objects.get(letter=letter)
    for row in (letter, version, event):
        with pytest.raises(AppendOnlyError):
            row.delete()
    with pytest.raises(AppendOnlyError):
        BoardLetterVersion.objects.filter(pk=version.pk).update(body="Other words")


def test_the_audit_never_carries_the_letters_words(board, board2):
    agreed_letter(board, board2)
    for event in AuditEvent.objects.filter(action__startswith="board_letter."):
        flat = repr(event.metadata)
        assert "Lakeview" not in flat and "termination" not in flat and "Example Road" not in flat


def test_the_feature_switch_hides_the_pages(client, board):
    features.set_feature("esign", False, actor=SYSTEM)
    letter = write(board, [board])
    client.force_login(board)
    for name, args in (("board_letter_new", []), ("board_letter", [letter.pk])):
        assert client.get(reverse(name, args=args)).status_code == 404
    # The list stays for the Annual Board Letter, which needs no signing here
    # (D-LETTER-TYPES), without the letters to people and companies.
    page = client.get(reverse("board_letters"))
    assert page.status_code == 200
    html = page.content.decode()
    assert WORDING["subject"] not in html and WORDING["recipient_name"] not in html
    assert page.context["new_url"] == reverse("presidents_letters")


# Signature blocks run across the page (owner 2026-12-21) -------------------


def _rows(signers: list[tuple[str, str]]):
    from core import pdf

    cells = [
        pdf.SignatureCell(box=pdf.SignatureBox(key=n, width=150, height=24), name=name, line=line)
        for n, (name, line) in enumerate(signers, start=1)
    ]
    paragraphs = [("normal", "Sincerely,"), ("gap", ""), ("signatures", cells)]
    return pdf, pdf.render_with_spots(paragraphs, title="Rows")


def test_signature_blocks_run_across_the_page_in_signer_order():
    board = [("Morgan Lakeview", "President"), ("Casey Hillcrest", "Vice President")]
    board += [("Riley Oakhaven", "Secretary"), ("Taylor Fernwood", "Treasurer")]
    board += [("Jordan Brightwater", "Director")]
    pdf, (data, spots) = _rows(board)
    assert [s.key for s in spots] == [1, 2, 3, 4, 5]
    assert {s.page for s in spots} == {1}
    first, second = spots[:3], spots[3:]
    assert len({s.y for s in first}) == 1 and len({s.y for s in second}) == 1
    assert second[0].y < first[0].y - 30  # the second row sits below the first
    assert [s.x for s in first] == sorted(s.x for s in first)
    assert second[0].x == first[0].x == pdf.HOUSE_MARGIN  # wraps back to the left
    for a, b in itertools.pairwise(first):
        assert a.x + a.w < b.x  # never touching
    assert first[-1].x + first[-1].w <= pdf.PAGE_W - pdf.HOUSE_MARGIN
    text = PdfReader(io.BytesIO(data)).pages[0].extract_text()
    assert all(name in text for name, _ in board)


def test_a_lone_signer_stays_at_the_left():
    pdf, (_data, spots) = _rows([("Morgan Lakeview", "President")])
    assert len(spots) == 1 and spots[0].x == pdf.HOUSE_MARGIN


def test_long_names_and_offices_wrap_inside_their_block():
    from core import pdf

    long = (
        "Jordan Alexandra Brightwater-Montgomery",
        "Secretary and Treasurer, Board of Directors",
    )
    cells = [
        pdf.SignatureCell(
            box=pdf.SignatureBox(key=n, width=150, height=24), name=long[0], line=long[1]
        )
        for n in (1, 2, 3)
    ]
    rows = [p for s, p in pdf._lines([("signatures", cells)], pdf.PAGE_W - 2 * pdf.HOUSE_MARGIN)]
    assert len(rows) == 1
    row = rows[0]
    for names, lines in zip(row.names, row.lines, strict=True):
        assert len(names) > 1 and len(lines) > 1  # wrapped, not overlapping the next block
        assert all(pdf.text_width(t, pdf.SIZE, bold=True) <= row.width for t in names)
        assert all(pdf.text_width(t, pdf.SIZE - 2) <= row.width for t in lines)
    assert row.height > row.box_height + 4 + 2 * pdf.LEADING


def test_a_signature_block_is_never_split_across_pages():
    from core import pdf

    filler = [("normal", "Line")] * 46
    cells = [
        pdf.SignatureCell(
            box=pdf.SignatureBox(key=n, width=150, height=24), name=f"Signer {n}", line="Director"
        )
        for n in (1, 2, 3, 4, 5)
    ]
    _data, spots = pdf.render_with_spots([*filler, ("signatures", cells)], title="Long")
    pages = pdf._layout(
        pdf._lines([*filler, ("signatures", cells)], pdf.PAGE_W - 2 * pdf.HOUSE_MARGIN),
        pdf.HOUSE_MARGIN,
    )
    for page in pages:
        for style, _payload, y in page:
            if style == "signature_row":
                assert y >= pdf.BOTTOM_FLOOR  # the whole block, name and office, on this page
    assert [s.key for s in spots] == [1, 2, 3, 4, 5]
    rows_by_page = {s.page for s in spots[:3]}, {s.page for s in spots[3:]}
    assert all(len(p) == 1 for p in rows_by_page)


def test_a_refused_signing_leaves_no_stored_letter(board, board2):
    """Catch-up #428: the rows roll back, and the PDF already stored is removed with them."""
    from unittest import mock

    from documents.models import DocumentVersion

    letter = agreed_letter(board, board2)
    before = DocumentVersion.objects.count()
    stored = []
    real = DocumentVersion.file.field.storage

    def refuse(*args, **kwargs):
        name = kwargs["document"].current_version.file.name
        assert real.exists(name)
        stored.append(name)
        raise esign.EsignError("A signer has no email address.")

    with (
        mock.patch("documents.esign.send", side_effect=refuse),
        pytest.raises(bl.LetterError, match="no email address"),
    ):
        bl.send_for_signing(letter, actor=board)
    assert stored and not real.exists(stored[0])
    assert DocumentVersion.objects.count() == before
    assert bl.state(letter).status == bl.AGREED


def test_an_unanswered_scan_says_nothing_was_sent(board, board2):
    """Stand-in SIR-4911: never "wait for the library", since the file is gone again."""
    from unittest import mock

    letter = agreed_letter(board, board2)
    with (
        mock.patch("documents.services.downloadable", return_value=False),
        pytest.raises(bl.LetterError, match="was not sent for signing"),
    ):
        bl.send_for_signing(letter, actor=board)
    assert bl.state(letter).status == bl.AGREED
