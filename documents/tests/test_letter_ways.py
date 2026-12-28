"""How a signed board letter is sent (D-LETTER-WAYS, owner 2026-12-28: "the ability to
send it by mail, or the homeowner's communication choice, and a 'manually sent by email'
option too. Some stuff will have to go in the mail"): the owner's own choice, a letter a
person emailed, letters that have to go by mail, and mailing after an email. Fictional
data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import bounces, mailhold, sends
from comms.models import EmailBounce, OutgoingEmail
from comms.tests.test_sends import fake  # noqa: F401
from community import services as community
from community.models import ContactProfile, Ownership, Person, Role
from community.tests.factories import LotFactory, make_member
from core import send_confirm
from core.my_items import items_for
from core.scoping import system_access
from documents import board_letters as bl
from documents.models import BoardLetterEvent, BoardLetterVersion
from documents.tests.test_board_letters import (  # noqa: F401
    WORDING,
    _at_high_security_level,
    board,
    board2,
    sign_all,
)
from documents.tests.test_esign import fresh, name_of, person_of

pytestmark = pytest.mark.django_db

PLAIN = {**WORDING, "certified_note": False}


def chose(user, email: bool | None) -> None:
    """The owner's delivery choice: email, mail, or never answered (None)."""
    person = person_of(user)
    ContactProfile.objects.unscoped("test").filter(person=person).delete()
    ContactProfile.objects.unscoped("test").create(
        person=person,
        electronic_notice_consent=bool(email),
        consent_changed_at=None if email is None else timezone.now(),
    )


@pytest.fixture
def home():
    return LotFactory(street_address="45 Example Lane")


@pytest.fixture
def owner(home):
    user = make_member(lots=[home])
    chose(user, True)
    return user


def key(owner, home) -> str:
    return f"{person_of(owner).pk}:{home.pk}"


def signed_letter(client, board, board2, **changes):  # noqa: F811
    fields = {**PLAIN, "signers": [f"person:{person_of(board2).pk}"], **changes}
    letter = bl.create(actor=board, **fields)
    bl.agree(letter, actor=board2, version_number=1)
    sign_all(client, bl.send_for_signing(letter, actor=board), [board2])
    assert bl.state(letter).status == bl.SIGNED
    mail.outbox.clear()
    return letter


@pytest.fixture
def to_owner(client, board, board2, owner, home):  # noqa: F811
    return signed_letter(
        client,
        board,
        board2,
        owner=key(owner, home),
        recipient_name="",
        recipient_address="",
    )


def page_of(client, user, letter) -> str:
    fresh(client, user)
    return client.get(reverse("board_letter", args=[letter.pk])).content.decode()


def act(client, letter, action, **data):
    return client.post(
        reverse("board_letter_action", args=[letter.pk]),
        {"action": action, send_confirm.FIELD: send_confirm.YES, **data},
        follow=True,
    ).content.decode()


# --- Writing it -------------------------------------------------------------------------------


def test_a_letter_to_an_owner_takes_their_name_and_address(board, owner, home):  # noqa: F811
    letter = bl.create(
        actor=board,
        **{**PLAIN, "recipient_name": "", "recipient_address": " "},
        signers=["board"],
        owner=key(owner, home),
    )
    version = bl.state(letter).version
    assert version.recipient_name == name_of(owner)
    assert version.recipient_address.startswith("45 Example Lane")
    assert version.owner_key == key(owner, home)


def test_the_form_offers_todays_owners_only(client, board, owner, home):  # noqa: F811
    gone = make_member(lots=[home])
    today = timezone.localdate()
    Ownership.objects.unscoped("test").filter(person=person_of(gone)).update(
        start_date=today - datetime.timedelta(days=90), end_date=today - datetime.timedelta(days=9)
    )
    values = [value for value, _label in bl.owner_choices()]
    assert key(owner, home) in values and key(gone, home) not in values
    with pytest.raises(bl.LetterError, match="does not own"):
        bl.create(actor=board, **PLAIN, signers=["board"], owner=key(gone, home))
    with pytest.raises(bl.LetterError, match="from the list"):
        bl.create(actor=board, **PLAIN, signers=["board"], owner="7:x")
    fresh(client, board)
    client.post(
        reverse("board_letter_new"),
        {
            "owner": key(owner, home),
            "subject": "Your request",
            "body": "Thank you.",
            "closing": "Sincerely,",
            "mail_only": "on",
            "signer_1": "board",
        },
    )
    version = BoardLetterVersion.objects.get(subject="Your request")
    assert version.recipient_name == name_of(owner) and version.mail_only
    page = client.get(reverse("board_letter_edit", args=[version.letter_id])).content.decode()
    assert f'value="{key(owner, home)}" selected' in page


def test_choosing_another_owner_replaces_the_name_and_address(board, owner, home):  # noqa: F811
    other_home = LotFactory(street_address="9 Lakeview Drive")
    other = make_member(lots=[other_home])
    letter = bl.create(
        actor=board,
        **{**PLAIN, "recipient_name": "", "recipient_address": ""},
        signers=["board"],
        owner=key(owner, home),
    )
    before = bl.state(letter).version
    kept = {
        **PLAIN,
        "recipient_name": before.recipient_name,
        "recipient_address": before.recipient_address,
    }
    bl.revise(letter, actor=board, **kept, signers=["board"], owner=key(other, other_home))
    version = bl.state(letter).version
    assert version.recipient_name == name_of(other)
    assert version.recipient_address.startswith("9 Lakeview Drive")


def test_a_letter_to_someone_who_sold_since_can_still_be_changed(
    client,
    board,  # noqa: F811
    owner,
    home,
):
    letter = bl.create(actor=board, **PLAIN, signers=["board"], owner=key(owner, home))
    today = timezone.localdate()
    Ownership.objects.unscoped("test").filter(person=person_of(owner)).update(
        start_date=today - datetime.timedelta(days=90), end_date=today
    )
    fresh(client, board)
    page = client.get(reverse("board_letter_edit", args=[letter.pk])).content.decode()
    assert "(no longer the owner)" in page
    bl.revise(
        letter,
        actor=board,
        **{**PLAIN, "subject": "Changed"},
        signers=["board"],
        owner=key(owner, home),
    )
    assert bl.state(letter).version.number == 2


def test_the_new_choices_are_part_of_the_wording_agreed(board, board2, owner, home):  # noqa: F811
    letter = bl.create(actor=board, **PLAIN, signers=["board"])
    plain = bl.state(letter).version
    # A letter without them keeps the fingerprint earlier versions have.
    assert bl.canonical(plain).splitlines()[-1] == "board"
    bl.agree(letter, actor=board2, version_number=1)
    bl.revise(letter, actor=board, **PLAIN, signers=["board"], mail_only=True)
    st = bl.state(letter)
    assert st.status == bl.DRAFT and st.version.sha256 != plain.sha256


# --- The owner's own choice -------------------------------------------------------------------


def test_the_owner_who_chose_email_gets_the_signed_pdf(
    client,
    board,  # noqa: F811
    owner,
    to_owner,
):
    page = page_of(client, board, to_owner)
    assert f"{name_of(owner)} chose email." in page and 'data-testid="email-owner"' in page
    assert "The signed letter was emailed." in act(client, to_owner, "email_owner")
    [message] = mail.outbox
    assert message.to == [owner.email]
    assert WORDING["subject"] not in message.subject and to_owner.ref in message.subject
    [(filename, data, kind)] = message.attachments
    assert filename == f"letter-{to_owner.ref}.pdf" and kind == "application/pdf"
    assert data == bl.signed_bytes(bl.state(to_owner))
    st = bl.state(to_owner)
    assert st.status == bl.EMAILED and st.end.kind == "emailed"
    assert to_owner not in bl.open_letters(board)
    audit = AuditEvent.objects.get(action="board_letter.closed")
    assert audit.metadata["how"] == "emailed" and owner.email not in repr(audit.metadata)
    # Once only, and neither put aside nor marked again.
    for again in (
        lambda: bl.email_to_owner(to_owner, actor=board),
        lambda: bl.emailed_by_hand(to_owner, actor=board, sent_on=None),
        lambda: bl.set_aside(to_owner, actor=board, reason="Changed our minds"),
    ):
        with pytest.raises(bl.LetterError, match="already sent by email"):
            again()
    assert len(mail.outbox) == 1


@pytest.mark.parametrize(
    "choice, words", [(False, "chose mail."), (None, "has not chosen email")], ids=["mail", "none"]
)
def test_an_owner_who_did_not_choose_email_is_mailed(
    client,
    board,  # noqa: F811
    owner,
    to_owner,
    choice,
    words,
):
    chose(owner, choice)
    page = page_of(client, board, to_owner)
    assert words in page and 'data-testid="email-owner"' not in page
    assert 'data-testid="mailed-hand"' in page
    with pytest.raises(bl.LetterError, match="by mail"):
        bl.email_to_owner(to_owner, actor=board)
    assert mail.outbox == [] and bl.state(to_owner).status == bl.SIGNED


def test_an_email_that_does_not_work_means_mail(board, owner, home, to_owner, monkeypatch):  # noqa: F811
    from comms import bounces

    monkeypatch.setattr(bounces.Blocked, "__call__", lambda self, person_id, address: True)
    way = community.letter_way(person_of(owner).pk, home.pk)
    assert way.emails == [] and "does not accept mail" in way.why
    with pytest.raises(bl.LetterError, match="does not accept mail"):
        bl.email_to_owner(to_owner, actor=board)


def test_an_owner_who_sold_since_gets_no_email(client, board, owner, to_owner):  # noqa: F811
    today = timezone.localdate()
    Ownership.objects.unscoped("test").filter(person=person_of(owner)).update(
        start_date=today - datetime.timedelta(days=90), end_date=today
    )
    assert "no longer owns the home" in page_of(client, board, to_owner)
    with pytest.raises(bl.LetterError, match="no longer owns"):
        bl.email_to_owner(to_owner, actor=board)
    assert mail.outbox == []


def test_a_failed_email_records_nothing_and_can_be_tried_again(
    client,
    board,  # noqa: F811
    to_owner,
    monkeypatch,
):
    from django.core.mail import EmailMessage

    real = EmailMessage.send

    def broken(self, *args, **kwargs):
        raise OSError("down")

    monkeypatch.setattr(EmailMessage, "send", broken)
    fresh(client, board)
    assert "nothing was recorded" in act(client, to_owner, "email_owner")
    assert bl.state(to_owner).status == bl.SIGNED
    monkeypatch.setattr(EmailMessage, "send", real)
    bl.email_to_owner(to_owner, actor=board)
    assert bl.state(to_owner).status == bl.EMAILED


def test_the_message_hold_keeps_the_letter_waiting(client, board, to_owner, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mailhold, "active", lambda: True)
    monkeypatch.setattr(mailhold, "address_allowed", lambda address: False)
    page = page_of(client, board, to_owner)
    assert "message hold is on" in page and 'data-testid="email-owner"' not in page
    with pytest.raises(bl.LetterError, match="message hold"):
        bl.email_to_owner(to_owner, actor=board)
    assert mail.outbox == [] and bl.state(to_owner).status == bl.SIGNED
    bl.emailed_by_hand(to_owner, actor=board, sent_on=None)  # what they sent themselves


def test_only_a_letter_to_an_owner_goes_their_way(client, board, board2):  # noqa: F811
    letter = signed_letter(client, board, board2)
    page = page_of(client, board, letter)
    assert "letter-owner-way" not in page and 'data-testid="emailed-hand"' in page
    with pytest.raises(bl.LetterError, match="to an owner"):
        bl.email_to_owner(letter, actor=board)


# --- Emailed by a person ----------------------------------------------------------------------


def test_a_letter_a_person_emailed_is_marked_with_its_date(client, board, board2):  # noqa: F811
    letter = signed_letter(client, board, board2)
    assert any(f"Send the signed letter {letter.ref}" in i.title for i in items_for(board))
    today = timezone.localdate()
    day = datetime.timedelta(days=1)
    for wrong, words in ((today + day, "future"), (today - day, "before the letter was signed")):
        with pytest.raises(bl.LetterError, match=words):
            bl.emailed_by_hand(letter, actor=board, sent_on=wrong)
    fresh(client, board)
    page = act(client, letter, "emailed_hand", sent_on=today.isoformat())
    assert "Marked as sent by email." in page and "Sent by email on" in page
    st = bl.state(letter)
    assert st.status == bl.EMAILED and st.end.mailed_on == today and mail.outbox == []
    assert not any(letter.ref in i.title for i in items_for(board))
    listed = client.get(reverse("board_letters")).content.decode()
    assert "Finished letters (1)" in listed and "Sent by email" in listed


def test_an_unsigned_letter_is_not_marked_as_emailed(board):  # noqa: F811
    letter = bl.create(actor=board, **PLAIN, signers=["board"])
    with pytest.raises(bl.LetterError, match="signed"):
        bl.emailed_by_hand(letter, actor=board, sent_on=None)


# --- What has to go by mail -------------------------------------------------------------------


@pytest.mark.parametrize("how", ["mail_only", "certified_note"])
def test_a_letter_that_has_to_go_by_mail_is_never_emailed(
    client,
    board,  # noqa: F811
    board2,  # noqa: F811
    owner,
    home,
    how,
):
    letter = signed_letter(client, board, board2, owner=key(owner, home), **{how: True})
    page = page_of(client, board, letter)
    assert 'data-testid="letter-mail-only"' in page and 'data-testid="mailed-hand"' in page
    assert 'data-testid="email-owner"' not in page and 'data-testid="emailed-hand"' not in page
    for send in (
        lambda: bl.email_to_owner(letter, actor=board),
        lambda: bl.emailed_by_hand(letter, actor=board, sent_on=None),
    ):
        with pytest.raises(bl.LetterError, match="has to go by mail"):
            send()
    bl.mailed_by_hand(letter, actor=board, mailed_on=None, mail_class=bl.CERTIFIED)
    assert bl.state(letter).status == bl.MAILED and mail.outbox == []


def test_the_writer_never_agrees_a_letter_to_their_own_home_alone(home):
    writer = make_member(board=True, lots=[home])
    letter = bl.create(
        actor=writer,
        **{**PLAIN, "owner": key(writer, home), "recipient_name": "The residents"},
        signers=[f"person:{person_of(writer).pk}"],
    )
    assert bl.to_the_writer(bl.state(letter).version)


def test_a_board_member_never_handles_a_letter_to_themself(client, board, board2, home):  # noqa: F811
    """Own matters (D65): agreed, sent and put aside by another board member."""
    third = make_member(board=True, lots=[home])
    chose(third, True)
    fields = {**PLAIN, "signers": [f"person:{person_of(board2).pk}"], "owner": key(third, home)}
    letter = bl.create(actor=board, **fields)  # another name typed: still theirs
    with pytest.raises(bl.LetterError, match="another board member"):
        bl.agree(letter, actor=third, version_number=1)
    assert not any(letter.ref in i.title for i in bl.my_items(third))
    with pytest.raises(bl.LetterError, match="another board member"):
        bl.revise(letter, actor=third, **{**fields, "subject": "Changed"})
    bl.agree(letter, actor=board2, version_number=1)
    sign_all(client, bl.send_for_signing(letter, actor=board), [board2])
    for step in (
        lambda: bl.email_to_owner(letter, actor=third),
        lambda: bl.emailed_by_hand(letter, actor=third, sent_on=None),
        lambda: bl.mailed_by_hand(letter, actor=third, mailed_on=None, mail_class=bl.FIRST_CLASS),
        lambda: bl.set_aside(letter, actor=third, reason="No"),
    ):
        with pytest.raises(bl.LetterError, match="another board member"):
            step()
    assert bl.state(letter).status == bl.SIGNED and mail.outbox == []
    assert not any(letter.ref in i.title for i in bl.my_items(third))
    assert any(letter.ref in i.title for i in bl.my_items(board))
    refused = AuditEvent.objects.filter(metadata__area=bl.ABOUT)
    assert refused.count() == 6
    page = page_of(client, third, letter)
    assert 'data-testid="letter-not-yours"' in page
    assert 'data-testid="email-owner"' not in page and 'value="set_aside"' not in page


def test_a_letter_to_its_own_writer_is_theirs_until_its_wording_is_agreed(board, board2, home):  # noqa: F811
    writer = make_member(board=True, lots=[home])
    signers = [f"person:{person_of(board2).pk}"]
    fields = {**PLAIN, "signers": signers, "owner": key(writer, home)}
    dropped = bl.create(actor=writer, **fields)
    bl.set_aside(dropped, actor=writer, reason="Not needed")
    letter = bl.create(actor=writer, **fields)
    bl.revise(letter, actor=writer, **{**fields, "subject": "Changed"})
    bl.agree(letter, actor=board, version_number=2)
    with pytest.raises(bl.LetterError, match="another board member"):
        bl.revise(letter, actor=writer, **fields)
    with pytest.raises(bl.LetterError, match="another board member"):
        bl.set_aside(letter, actor=writer, reason="No")


def test_the_writers_household_at_another_home_counts_as_their_own(home):
    writer = make_member(board=True, lots=[home])
    other = LotFactory(street_address="9 Example Court")
    partner = make_member(lots=[home, other])
    letter = bl.create(
        actor=writer,
        **{**PLAIN, "owner": key(partner, other), "recipient_name": "The residents"},
        signers=[f"person:{person_of(writer).pk}"],
    )
    assert bl.to_the_writer(bl.state(letter).version)


def test_the_page_warns_when_the_letter_names_somebody_else(client, board, owner, home):  # noqa: F811
    signers = [f"person:{person_of(board).pk}"]
    other = bl.create(actor=board, **PLAIN, signers=signers, owner=key(owner, home))
    assert 'data-testid="letter-other-name"' in page_of(client, board, other)
    names = {"recipient_name": "", "recipient_address": ""}
    same = bl.create(actor=board, **{**PLAIN, **names}, signers=signers, owner=key(owner, home))
    assert 'data-testid="letter-other-name"' not in page_of(client, board, same)


def test_choosing_an_owner_later_keeps_what_was_typed(board, owner, home):  # noqa: F811
    signers = [f"person:{person_of(board).pk}"]
    letter = bl.create(actor=board, **PLAIN, signers=signers)
    version = bl.revise(letter, actor=board, **PLAIN, signers=signers, owner=key(owner, home))
    assert version.recipient_name == PLAIN["recipient_name"]


def test_a_letter_to_an_owner_whose_records_were_merged(client, board, to_owner, owner, home):  # noqa: F811
    """The letter names the record that was merged; the one kept gets it (D-MERGE)."""
    kept = make_member(lots=[home])
    chose(kept, True)
    Person.objects.unscoped("test").filter(pk=person_of(owner).pk).update(
        merged_into=person_of(kept)
    )
    way = bl.owner_way(bl.state(to_owner).version)
    assert way is not None and way.emails == [kept.email]
    # Whoever shares the kept record's home never agrees the letter (D65).
    member, far = make_member(board=True, lots=[home]), LotFactory(street_address="9 Example Court")
    double = make_member(lots=[far])
    letter = bl.create(
        actor=board,
        **{**PLAIN, "recipient_name": "The residents", "owner": key(double, far)},
        signers=[f"person:{person_of(board).pk}"],
    )
    assert not bl.own_letter(bl.state(letter).version, member)
    Person.objects.unscoped("test").filter(pk=person_of(double).pk).update(
        merged_into=person_of(kept)
    )
    with pytest.raises(bl.LetterError, match="another board member"):
        bl.agree(letter, actor=member, version_number=1)


# --- Mail after email -------------------------------------------------------------------------


def test_an_emailed_letter_can_be_mailed_too(client, board, to_owner):  # noqa: F811
    bl.email_to_owner(to_owner, actor=board)
    page = page_of(client, board, to_owner)
    assert 'data-testid="letter-mail-too"' in page and 'data-testid="mailed-hand"' in page
    assert "letter-email-problem" not in page
    page = act(client, to_owner, "mailed_hand", mail_class="first_class")
    assert "It was also sent by email on" in page
    st = bl.state(to_owner)
    assert st.status == bl.MAILED and st.emailed is not None
    with pytest.raises(bl.LetterError):
        bl.mailed_by_hand(to_owner, actor=board, mailed_on=None, mail_class=bl.FIRST_CLASS)


def test_an_email_that_did_not_arrive_asks_for_mail(client, board, fake, to_owner, monkeypatch):  # noqa: F811
    bl.email_to_owner(to_owner, actor=board)
    [row] = sends.for_about(f"{bl.ABOUT}:{to_owner.pk}")
    assert row.about == f"Board letter #{to_owner.pk}"
    row.state = sends.FAILED
    monkeypatch.setattr(sends, "for_about", lambda about: [row])
    page = page_of(client, board, to_owner)
    assert 'data-testid="letter-email-problem"' in page and "Mail the letter instead" in page


def test_an_email_that_came_back_is_asked_for_once(
    client,
    board,  # noqa: F811
    fake,  # noqa: F811
    to_owner,
    owner,
    home,
):
    """By the bounce mailbox: on the letter's page and in My items until it is mailed,
    never as a paper copy of an owners' notice too."""
    bl.email_to_owner(to_owner, actor=board)
    with system_access("test"):
        sent = OutgoingEmail.objects.get()
    other = make_member(email="other@example.com")  # the bounce is matched by address
    assert not any(to_owner.ref in i.title for i in bl.my_items(board))

    def bounce(sent_at, dedupe, who=owner):
        EmailBounce.objects.create(
            person=person_of(who),
            address_hash=bounces.address_hash(owner.email),
            kind="hard",
            mail_kind="notice",
            sent_at=sent_at,
            dedupe=dedupe,
        )

    bounce(sent.sent_at - datetime.timedelta(seconds=1), "letter", who=other)
    assert bl.email_problem(bl.state(to_owner))
    assert 'data-testid="letter-email-problem"' in page_of(client, board, to_owner)
    assert any("did not arrive" in i.title for i in bl.my_items(board))
    assert bounces.paper_copies_needed() == []
    bounce(sent.sent_at - datetime.timedelta(days=1), "another notice")
    assert [c.lot.pk for c in bounces.paper_copies_needed()] == [home.pk]
    # Another notice to the same address a minute before the letter is not the letter.
    OutgoingEmail.objects.create(
        ref="another",
        provider="smtp",
        mail_kind="notice",
        about="arc_decision:1",
        address_hashes=sent.address_hashes,
        sent_at=sent.sent_at - datetime.timedelta(seconds=60),
    )
    bounce(sent.sent_at - datetime.timedelta(seconds=61), "a minute before")
    assert [len(c.bounces) for c in bounces.paper_copies_needed()] == [2]
    bl.mailed_by_hand(to_owner, actor=board, mailed_on=None, mail_class=bl.FIRST_CLASS)
    assert not any(to_owner.ref in i.title for i in bl.my_items(board))


def test_an_unsettled_postgrid_send_is_settled_first(board, to_owner):  # noqa: F811
    st = bl.state(to_owner)
    bl._note(to_owner, st, "lost", board)
    for send in (
        lambda: bl.email_to_owner(to_owner, actor=board),
        lambda: bl.emailed_by_hand(to_owner, actor=board, sent_on=None),
    ):
        with pytest.raises(bl.LetterError, match="not settled"):
            send()


# --- Who --------------------------------------------------------------------------------------


def test_owners_and_the_manager_send_no_board_letter(client, owner, to_owner):
    manager = make_member(roles=[Role.MANAGER])
    for who in (owner, manager, make_member()):
        client.force_login(who)
        for action in ("email_owner", "emailed_hand"):
            response = client.post(
                reverse("board_letter_action", args=[to_owner.pk]),
                {"action": action, send_confirm.FIELD: send_confirm.YES},
            )
            assert response.status_code == 404
    assert not BoardLetterEvent.objects.filter(kind__in=bl.EMAIL_KINDS).exists()
    assert mail.outbox == []


def test_the_list_of_sent_email_keeps_the_letter_from_the_auditor(board, fake, to_owner):  # noqa: F811
    bl.email_to_owner(to_owner, actor=board)
    about = f"{bl.ABOUT}:{to_owner.pk}"
    auditor = make_member(roles=[Role.AUDITOR])
    [seen] = sends.withhold(board, sends.for_about(about))
    [kept] = sends.withhold(auditor, sends.for_about(about))
    assert to_owner.ref in seen.subject and kept.subject == ""
