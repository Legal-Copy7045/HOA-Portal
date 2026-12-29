"""Roll-out (0.55): statuses, batches under the daily cap, reminders only to
those who haven't signed up, printed letters with a working single-use code,
My items and the weekly board email, and who may open what."""

from __future__ import annotations

import datetime
import html
import re
from unittest import mock

import pytest
from allauth.mfa.models import Authenticator
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import rollout, services
from accounts.models import Invitation, InvitationChannel, User
from audit.models import AuditEvent
from comms.models import EmailBounce
from community import services as community
from community.models import GoverningRule, Person, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core import features
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

PASSWORD = "Correct horse battery staple 42!"  # nosec B105 - test only


def _owner(name, email, lot=None):
    person = community.record_person(display_name=name, email=email, actor=SYSTEM)
    community.record_ownership(
        person=person, lot=lot or LotFactory(), start_date=days_ago(30), actor=SYSTEM
    )
    return person


def _set_rule(key, value):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=key, defaults={"value": str(value), "citation": "Board resolution (test)"}
        )


def _bounce(person, address):
    from comms.bounces import address_hash

    with system_access("test"):
        EmailBounce.objects.create(
            person=person,
            address_hash=address_hash(address),
            kind="hard",
            mail_kind="notice",
            status="5.1.1",
            dedupe=f"t-{person.pk}-{address}",
        )


def _status(person):
    ov = rollout.overview()
    return next(e["status"] for e in ov.owners if e["person"].pk == person.pk)


def _inv(person):
    with system_access("test"):
        return Invitation.objects.filter(person=person).order_by("-created_at", "-id").first()


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def paper_on(board):
    features.set_feature("paper_invitations", True, actor=board)


# --- Statuses ------------------------------------------------------------------


def test_owner_status_is_derived_from_login_invitation_and_bounces():
    now = timezone.now()
    later = now + datetime.timedelta(days=3)
    earlier = now - datetime.timedelta(days=1)

    def inv(**kw):
        base = {
            "channel": InvitationChannel.EMAIL,
            "revoked_at": None,
            "accepted_at": None,
            "expires_at": later,
            "opened_at": None,
        }
        base.update(kw)
        return Invitation(**base)

    s = rollout.owner_status
    assert s(has_login=False, has_email=True, bouncing=False) == "not_invited"
    assert s(has_login=False, has_email=False, bouncing=False) == "no_email"
    assert s(has_login=False, has_email=True, bouncing=True) == "bounced"
    assert s(has_login=False, has_email=True, bouncing=False, invitation=inv()) == "invited"
    assert (
        s(has_login=False, has_email=True, bouncing=False, invitation=inv(opened_at=now))
        == "opened"
    )
    assert (
        s(has_login=False, has_email=True, bouncing=False, invitation=inv(expires_at=earlier))
        == "expired"
    )
    # An emailed invitation to a bouncing address never arrived.
    assert s(has_login=False, has_email=True, bouncing=True, invitation=inv()) == "bounced"
    # A live printed letter counts for an owner with no email.
    paper = inv(channel=InvitationChannel.PAPER, mailed_at=now)
    assert s(has_login=False, has_email=False, bouncing=False, invitation=paper) == "invited"
    revoked = inv(revoked_at=now)
    assert s(has_login=False, has_email=True, bouncing=False, invitation=revoked) == "not_invited"
    assert s(has_login=True, strong=0, has_email=True, bouncing=False) == "no_authenticator"
    assert s(has_login=True, strong=1, has_email=True, bouncing=False) == "signed_up"
    assert s(has_login=True, strong=2, has_email=True, bouncing=False) == "backup_set"
    assert s(has_login=True, login_active=False, has_email=True, bouncing=False) == "login_off"


@mock.patch("accounts.tasks.send_invitation.defer")
def test_overview_statuses_counts_and_last_action(_defer, board):
    lot = LotFactory()
    fresh = _owner("Fresh Owner (demo)", "fresh@example.com", lot)
    paperless = _owner("Paper Owner (demo)", "", lot)
    bouncy = _owner("Bouncy Owner (demo)", "bouncy@example.com")
    _bounce(bouncy, "bouncy@example.com")
    signed = make_member(lots=[LotFactory()])  # one authenticator (TOTP)
    Authenticator.objects.create(user=signed, type=Authenticator.Type.WEBAUTHN, data={})
    one_way = make_member(lots=[LotFactory()])

    assert _status(fresh) == "not_invited"
    assert _status(paperless) == "no_email"
    assert _status(bouncy) == "bounced"
    assert _status(signed.person) == "backup_set"
    assert _status(one_way.person) == "signed_up"

    services.create_invitation(person=fresh, actor=board)
    ov = rollout.overview()
    entry = next(e for e in ov.owners if e["person"].pk == fresh.pk)
    assert entry["status"] == "invited"
    assert entry["last_label"] == "Invitation queued"
    services.mark_opened(_inv(fresh))
    assert _status(fresh) == "opened"
    ov = rollout.overview()
    assert ov.signed == 2 and ov.total == 5
    # Both owners of one home are under that home.
    home = next(h for h in ov.homes if h["lot"].pk == lot.pk)
    assert {e["person"].pk for e in home["owners"]} == {fresh.pk, paperless.pk}


# --- Batches and the daily cap --------------------------------------------------


@mock.patch("accounts.tasks.send_invitation.defer")
def test_batch_send_respects_the_daily_cap(_defer, board):
    _set_rule("invitations.daily_cap", 3)
    people = [_owner(f"Owner {i} (demo)", f"owner{i}@example.com") for i in range(5)]
    result = rollout.send_batch([p.pk for p in people], actor=board)
    assert (result.sent, result.capped) == (3, 2)
    assert rollout.sent_today() == 3 and rollout.remaining_today() == 0
    # Nothing more goes today, whatever path asks.
    assert rollout.send_batch([p.pk for p in people], actor=board).sent == 0
    assert services.invite_everyone(actor=board) == 0
    with system_access("t"):
        assert Invitation.objects.count() == 3
    event = AuditEvent.objects.filter(action="invite.batch_sent").first()
    assert set(event.metadata) == {"count", "skipped", "capped", "reminder"}


def test_the_question_before_inviting_everyone_counts_what_goes_today(client, board):
    """D-ASK: never "Send to 5 owners" when today's limit lets three go."""
    _set_rule("invitations.daily_cap", 3)
    for i in range(5):
        _owner(f"Owner {i} (demo)", f"owner{i}@example.com")
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    assert 'data-send-to="3 owners"' in page and "The other 2 wait" in page
    assert "Invite everyone not yet invited (5)" in page
    # Held back by the batch size, not the day: a second press still ends at today's limit.
    _set_rule("invitations.daily_cap", 4)
    with mock.patch.object(rollout, "MAX_BATCH", 3):
        page = html.unescape(client.get(reverse("rollout")).content.decode())
    assert "The other 2 wait: press it again for them, up to today's limit." in page


@mock.patch("accounts.tasks.send_invitation.defer")
def test_printed_letters_do_not_count_toward_the_cap(_defer, board, paper_on):
    _set_rule("invitations.daily_cap", 1)
    paperless = _owner("Letter Owner (demo)", "")
    rollout.print_letters([paperless.pk], actor=board)
    assert rollout.sent_today() == 0


@mock.patch("accounts.tasks.send_invitation.defer")
def test_batch_skips_owners_already_invited_or_signed_up(_defer, board):
    a = _owner("A Owner (demo)", "a@example.com")
    member = make_member(lots=[LotFactory()])
    services.create_invitation(person=a, actor=board)
    result = rollout.send_batch([a.pk, member.person.pk], actor=board)
    assert result.sent == 0 and result.skipped == 2


@mock.patch("accounts.tasks.send_invitation.defer")
def test_next_ten_picks_the_next_not_yet_invited(_defer, board):
    people = [_owner(f"N{i} (demo)", f"n{i}@example.com") for i in range(12)]
    ids = rollout.next_not_invited(rollout.overview(), 10)
    assert len(ids) == 10 and set(ids) <= {p.pk for p in people}


# --- Reminders --------------------------------------------------------------------


@mock.patch("accounts.tasks.send_invitation.defer")
def test_reminders_go_only_to_those_who_have_not_signed_up(
    defer, board, django_capture_on_commit_callbacks
):
    waiting = _owner("Waiting (demo)", "waiting@example.com")
    recent = _owner("Recent (demo)", "recent@example.com")
    bouncy = _owner("Bouncy (demo)", "bouncy2@example.com")
    done = _owner("Done (demo)", "done@example.com")
    for p in (waiting, recent, bouncy, done):
        services.create_invitation(person=p, actor=board)
    old = timezone.now() - datetime.timedelta(days=10)
    with system_access("t"):
        Invitation.objects.exclude(person=recent).update(created_at=old, sent_at=old)
    _bounce(bouncy, "bouncy2@example.com")
    # "Done" signed up through the link.
    inv = _inv(done)
    inv.token_hash = services.token_hash("tok")
    with system_access("t"):
        inv.save(update_fields=["token_hash"])
    user = services.accept_invitation(inv, password=PASSWORD)
    Authenticator.objects.create(user=user, type=Authenticator.Type.TOTP, data={})

    due = rollout.reminders_due(rollout.overview())
    assert [i.person_id for i in due] == [waiting.pk]
    defer.reset_mock()
    with django_capture_on_commit_callbacks(execute=True):
        result = rollout.send_reminders(actor=board)
    assert result.sent == 1
    defer.assert_called_once()
    assert defer.call_args.kwargs == {"invitation_id": _inv(waiting).pk, "reminder": True}
    assert _inv(waiting).reminded_at is not None
    # A reminder is not offered again until the reminder days pass.
    assert rollout.reminders_due(rollout.overview()) == []


def test_the_reminder_email_is_the_gentler_text(board, settings):
    person = _owner("Gentle (demo)", "gentle@example.com")
    with mock.patch("accounts.tasks.send_invitation.defer"):
        inv = services.create_invitation(person=person, actor=board)
    assert services.send_invitation_email(inv.pk, reminder=True)
    message = mail.outbox[-1]
    assert message.subject.startswith("A reminder:")
    assert "friendly reminder" in message.body
    assert AuditEvent.objects.filter(action="invite.sent").first().metadata["reminder"] is True


# --- Printed letters ---------------------------------------------------------------


def _pdf_code(data: bytes) -> str:
    import zlib

    text = data.decode("latin-1")
    for stream in re.findall(r"stream\r?\n(.*?)\r?\nendstream", text, re.S):
        try:
            text += zlib.decompress(stream.encode("latin-1")).decode("latin-1")
        except zlib.error:
            continue
    found = re.search(r"([A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4})", text)
    assert found, "no code in the letter"
    return found.group(1)


def test_letters_are_off_until_the_feature_is_on(client, board):
    paperless = _owner("Off Owner (demo)", "")
    with pytest.raises(rollout.RolloutError):
        rollout.print_letters([paperless.pk], actor=board)
    client.force_login(board)
    assert client.post(reverse("rollout_letters"), {"person": [paperless.pk]}).status_code == 404
    client.logout()
    assert client.get(reverse("invite_code")).status_code == 404


def test_a_letter_holds_a_working_single_use_code(client, board, paper_on, monkeypatch):
    from core import delayed

    told = []
    monkeypatch.setattr(delayed, "tell_board", lambda *a, **k: told.append((a, k)))
    paperless = _owner("Letter Owner (demo)", "")
    client.force_login(board)
    response = client.post(reverse("rollout_letters"), {"person": [paperless.pk]})
    assert response["Content-Type"] == "application/pdf"
    code = _pdf_code(response.content)
    inv = _inv(paperless)
    assert inv.channel == InvitationChannel.PAPER and inv.token_hash
    assert inv.token_hash == services.token_hash(code.replace("-", ""))
    assert code.replace("-", "") not in str(list(AuditEvent.objects.values_list("metadata")))
    assert (inv.expires_at - timezone.now()).days >= 29  # invitations.letter_days

    # Recorded as mailed.
    assert (
        client.post(reverse("rollout_letters_mailed"), {"invitation": [inv.pk]}).status_code == 302
    )
    assert _inv(paperless).mailed_at is not None
    client.logout()

    # The owner types the code (any case, with spaces), confirms an email
    # with the emailed number, chooses a password and goes on to the
    # passkey or app step.
    typed = code.lower().replace("-", " ")
    response = client.post(reverse("invite_code"), {"code": typed})
    assert response["Location"] == reverse("invite_accept")
    assert _inv(paperless).opened_at is not None
    page = client.get(reverse("invite_accept"))
    assert b"Confirm your email" in page.content
    client.post(reverse("invite_accept"), {"step": "email", "email": "new.owner@example.com"})
    number = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
    assert "not a password" in mail.outbox[-1].body
    # A password before the email is confirmed does nothing.
    client.post(reverse("invite_accept"), {"step": "passwordless"})
    assert not User.objects.filter(email="new.owner@example.com").exists()
    # The right code makes the login: nothing more to press (#670).
    response = client.post(reverse("invite_accept"), {"step": "code", "code": number})
    assert response["Location"] == reverse("mfa_index")
    user = User.objects.get(email="new.owner@example.com")
    with system_access("t"):
        assert Person.objects.get(pk=paperless.pk).user_id == user.pk
        assert Person.objects.get(pk=paperless.pk).email == "new.owner@example.com"
    assert AuditEvent.objects.filter(action="person.email_set_at_signup").exists()
    # BUG-004 (0.55.0 full check): the board is told of every sign-up from a
    # letter, and the audit traces it to the letter and who printed it.
    assert len(told) == 1 and "printed invitation letter" in told[0][0][0]
    assert str(paperless.pk) in told[0][0][2]
    printed = AuditEvent.objects.get(action="invite.letters_printed")
    assert printed.metadata["person_ids"] == str(paperless.pk)
    accepted = AuditEvent.objects.get(action="invite.accepted", target_id=str(inv.pk))
    assert accepted.metadata["printed_by"] == board.pk
    # Used once: the same code no longer works.
    client.logout()
    response = client.post(reverse("invite_code"), {"code": code})
    assert response.status_code == 404 and b"You already activated" in response.content
    assert client.get(reverse("invite_landing", args=[code.replace("-", "")])).status_code == 404


def test_a_wrong_email_number_is_refused_and_tries_are_limited(client, board, paper_on):
    paperless = _owner("Tries Owner (demo)", "")
    client.force_login(board)
    code = _pdf_code(client.post(reverse("rollout_letters"), {"person": [paperless.pk]}).content)
    client.logout()
    client.get(reverse("invite_landing", args=[code.replace("-", "")]))
    client.post(reverse("invite_accept"), {"step": "email", "email": "tries@example.com"})
    real = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
    wrong = "000000" if real != "000000" else "111111"
    for _ in range(5):
        client.post(reverse("invite_accept"), {"step": "code", "code": wrong})
    response = client.post(reverse("invite_accept"), {"step": "code", "code": real})
    assert response.status_code == 200  # the code was dropped after 5 wrong tries
    assert AuditEvent.objects.filter(action="invite.code_refused").exists()


def test_printing_again_replaces_the_code_and_expired_codes_fail(client, board, paper_on):
    paperless = _owner("Again Owner (demo)", "")
    client.force_login(board)
    first = _pdf_code(client.post(reverse("rollout_letters"), {"person": [paperless.pk]}).content)
    second = _pdf_code(client.post(reverse("rollout_letters"), {"person": [paperless.pk]}).content)
    assert first != second
    client.logout()
    assert client.get(reverse("invite_landing", args=[first.replace("-", "")])).status_code == 404
    with system_access("t"):
        Invitation.objects.filter(person=paperless).update(
            expires_at=timezone.now() - datetime.timedelta(minutes=1)
        )
    assert client.get(reverse("invite_landing", args=[second.replace("-", "")])).status_code == 404


def test_letters_only_for_no_email_or_bouncing_and_no_login(board, paper_on):
    with_email = _owner("Mail Owner (demo)", "mail@example.com")
    member = make_member(lots=[LotFactory()])
    with pytest.raises(rollout.RolloutError):
        rollout.print_letters([with_email.pk, member.person.pk], actor=board)
    bouncy = _owner("Bounce Letter (demo)", "bl@example.com")
    _bounce(bouncy, "bl@example.com")
    _data, n = rollout.print_letters([bouncy.pk], actor=board)
    assert n == 1
    # An emailed reminder never goes to a letter.
    with pytest.raises(services.InvitationError):
        services.resend_invitation(_inv(bouncy), actor=board)


def test_code_page_is_rate_limited(client, board, paper_on):
    from django.core.cache import cache

    cache.clear()
    for _ in range(20):
        client.post(reverse("invite_code"), {"code": "AAAA-BBBB-CCCC-DDDD"})
    assert client.post(reverse("invite_code"), {"code": "AAAA"}).status_code == 429
    cache.clear()


# --- My items and the weekly board email --------------------------------------------


@mock.patch("accounts.tasks.send_invitation.defer")
def test_board_is_told_who_has_not_signed_up(_defer, board):
    from core.my_items import items_for

    people = [_owner(f"Slow {i} (demo)", f"slow{i}@example.com") for i in range(2)]
    for p in people:
        services.create_invitation(person=p, actor=board)
    assert not [i for i in items_for(board) if i.title.startswith("Invitations:")]
    with system_access("t"):
        Invitation.objects.update(created_at=timezone.now() - datetime.timedelta(days=15))
    titles = [i.title for i in items_for(board)]
    assert "Invitations: 2 owners haven't signed up after 14 days" in titles
    owner = make_member(lots=[LotFactory()])
    assert not [i for i in items_for(owner) if i.title.startswith("Invitations:")]

    mail.outbox.clear()
    assert rollout.weekly_board_nudge() == 2
    subjects = [m.subject for m in mail.outbox]
    assert any("2 owners haven't signed up" in s for s in subjects)
    body = mail.outbox[0].body
    assert "Slow 0" not in body and "slow0@example.com" not in body
    assert AuditEvent.objects.filter(action="invite.rollout_nudge").first().metadata == {
        "count": 2,
        "days": 14,
    }


@mock.patch("accounts.tasks.send_invitation.defer")
def test_the_weekly_email_stops_and_a_new_invitation_starts_it_again(_defer, board):
    """#655 point 6: a login is optional, so the board isn't emailed for ever."""
    from core.my_items import items_for

    slow = [_owner(f"Slow {i} (demo)", f"slow{i}@example.com") for i in range(2)]
    for p in slow:
        services.create_invitation(person=p, actor=board)

    def invited(days, **who):
        with system_access("t"):
            Invitation.objects.filter(**who).update(
                created_at=timezone.now() - datetime.timedelta(days=days)
            )

    invited(14 + 7 * rollout.NUDGE_WEEKS - 1)
    assert rollout.weekly_board_nudge() == 2
    invited(14 + 7 * rollout.NUDGE_WEEKS + 1)
    assert rollout.weekly_board_nudge() == 0
    assert [i for i in items_for(board) if i.title.startswith("Invitations: 2 owners")]
    # A reminder, or somebody new who waits, and it goes out again.
    with system_access("t"):
        Invitation.objects.filter(person=slow[0]).update(reminded_at=timezone.now())
    assert rollout.weekly_board_nudge() == 2
    with system_access("t"):  # so does a new link the board sent
        Invitation.objects.filter(person=slow[0]).update(reminded_at=None)
    assert rollout.weekly_board_nudge() == 0
    with system_access("t"):
        Invitation.objects.filter(person=slow[1]).update(sent_at=timezone.now())
    assert rollout.weekly_board_nudge() == 2


# --- Access ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["rollout", "rollout_send"])
def test_only_the_board_opens_the_rollout(client, board, name):
    _owner("Someone (demo)", "someone@example.com")
    owner = make_member(lots=[LotFactory()])
    manager = make_member(roles=[Role.MANAGER])
    sysadmin = make_member(roles=[Role.SYSADMIN])
    auditor = make_member(roles=[Role.AUDITOR])
    for who in (owner, manager, sysadmin, auditor):
        client.force_login(who)
        assert client.get(reverse(name)).status_code == 403, who
    client.force_login(board)
    assert client.get(reverse(name)).status_code == 200


@mock.patch("accounts.tasks.send_invitation.defer")
def test_no_owner_sees_or_changes_anyone_elses_status(_defer, client, board, paper_on):
    other = _owner("Other Owner (demo)", "other.owner@example.com")
    paperless = _owner("Other Paper (demo)", "")
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    for name in ("rollout", "rollout_send"):
        response = client.get(reverse(name))
        assert response.status_code == 403
        assert b"Other Owner" not in response.content
    for name, data in (
        ("rollout_send", {"person": [other.pk], "confirm": "yes"}),
        ("rollout_remind", {}),
        ("rollout_letters", {"person": [paperless.pk]}),
        ("rollout_letters_mailed", {"invitation": [1]}),
    ):
        assert client.post(reverse(name), data).status_code == 403, name
    with system_access("t"):
        assert not Invitation.objects.exists()
    # My items of an owner never carry the roll-out line.
    from core.my_items import items_for

    assert not [i for i in items_for(owner) if "Invitations" in i.title]


def test_page_shows_counts_and_filters(client, board):
    _owner("Count A (demo)", "ca@example.com")
    _owner("Count B (demo)", "")
    make_member(lots=[LotFactory()])
    client.force_login(board)
    page = client.get(reverse("rollout")).content.decode()
    assert "1 of 3 owners signed up" in page
    page = client.get(reverse("rollout"), {"status": "paper"}).content.decode()
    assert "Count B" in page and "Count A" not in page


@mock.patch("accounts.tasks.send_invitation.defer")
def test_preview_then_send_from_the_page(defer, client, board, django_capture_on_commit_callbacks):
    people = [_owner(f"Page {i} (demo)", f"page{i}@example.com") for i in range(3)]
    client.force_login(board)
    page = client.get(reverse("rollout_send"), {"next": "2"}).content.decode()
    assert "Welcome to the neighborhood!" in page and "a personal link" in page
    assert page.count('name="person"') == 2
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            reverse("rollout_send"), {"person": [people[0].pk, people[1].pk], "confirm": "yes"}
        )
    assert response["Location"] == reverse("rollout")
    assert defer.call_count == 2


def test_the_email_step_does_not_tell_whether_an_address_has_a_login(client, board, paper_on):
    # SEC-003 (0.55.0 full check): same answer for a taken and a free address.
    paperless = _owner("Letter Owner Two (demo)", "")
    client.force_login(board)
    code = _pdf_code(client.post(reverse("rollout_letters"), {"person": [paperless.pk]}).content)
    client.logout()
    client.post(reverse("invite_code"), {"code": code})
    taken = board.email
    page_taken = client.post(reverse("invite_accept"), {"step": "email", "email": taken})
    notice = mail.outbox[-1]
    assert notice.to == [taken] and "already belongs to an account" in notice.body
    assert not re.search(r"\b\d{6}\b", notice.body)
    page_free = client.post(
        reverse("invite_accept"), {"step": "email", "email": "free.owner@example.com"}
    )
    assert page_taken.status_code == page_free.status_code
    assert b"already belongs" not in page_taken.content
    # The taken address can never be confirmed.
    for guess in ("000000", "123456"):
        client.post(reverse("invite_accept"), {"step": "code", "code": guess})
    assert not User.objects.filter(email="free.owner@example.com").exists()


def test_the_printed_letter_has_the_safety_line(client, board, paper_on):
    """0.88.0 review P-L4: the neutral line on typing the portal's address, as
    in the emailed invitation, beside "nobody will ask you for it"."""
    from core import pdf
    from core.tests.pdftext import pdf_text

    paperless = _owner("Safe Letter Owner (demo)", "")
    client.force_login(board)
    response = client.post(reverse("rollout_letters"), {"person": [paperless.pk]})
    text = " ".join(pdf_text(response.content).split())
    assert f"To be safe, you can also open the portal by typing {pdf.portal_address()}" in text
    assert "into your browser." in text
    assert "nobody from the association will ask you for it" in text


def test_board_invitations_are_counted_apart_from_homeowners(client, board):
    """Owner 2026-12-22: "Invited, waiting" said 0 above four pending board invitations."""

    def page():
        return client.get(reverse("rollout")).content.decode()

    client.force_login(board)
    assert 'data-testid="rollout-others"' not in page()
    for n in (1, 2):
        person = community.record_person(
            display_name=f"Board Person {n}", email=f"board{n}@example.com", actor=SYSTEM
        )
        services.create_invitation(person=person, actor=board)
    owner = _owner("Olive Owner", "olive@example.com")
    services.create_invitation(person=owner, actor=board)
    html = page()
    others = html.split('data-testid="rollout-others"')[1].split("</p>")[0]
    assert "2 invitations waiting" in others and "not owners on record" in others
    counts = html.split('data-testid="rollout-counts"')[1]
    waiting = counts.split("Invited, waiting")[1].split("</div></div>")[0]
    assert '<div class="value">1</div>' in waiting
    assert "These numbers count only owners linked to a home." in html
    # An owner with a login but no passkey or app: their new setup link is mentioned too.
    member = make_member(lots=[LotFactory()], mfa=False)
    with system_access("test"):
        Person.objects.filter(pk=member.person.pk).update(email=member.email)
    member.person.refresh_from_db()
    services.create_invitation(person=member.person, actor=board)
    assert "1 more with a new setup link" in page()
    # Once a board member's home is on record they count as an owner, never twice.
    community.record_ownership(
        person=person, lot=LotFactory(), start_date=days_ago(30), actor=SYSTEM
    )
    assert "1 invitation waiting" in page().split('data-testid="rollout-others"')[1]


def test_the_limit_on_emailed_codes_ends_after_an_hour(client, board, paper_on, monkeypatch):
    """#401: a person with a slow mailbox could never ask again from that browser."""
    from accounts import views

    paperless = _owner("Letter Owner Three (demo)", "")
    client.force_login(board)
    code = _pdf_code(client.post(reverse("rollout_letters"), {"person": [paperless.pk]}).content)
    client.logout()
    client.post(reverse("invite_code"), {"code": code})
    monkeypatch.setattr(views, "_limited", lambda *a, **k: False)
    session = client.session  # begun before the update, when a number was kept
    client.get(reverse("invite_accept"))
    kept = session.get(views.SESSION_PAPER) or {}
    session[views.SESSION_PAPER] = {**kept, "sends": 2}
    session.save()

    def ask():
        before = len(mail.outbox)
        client.post(
            reverse("invite_accept"), {"step": "email", "email": "slow.mailbox@example.com"}
        )
        return len(mail.outbox) - before

    assert [ask() for _ in range(views.EMAIL_CODE_SENDS + 1)][-1] == 0
    later = timezone.now() + datetime.timedelta(seconds=3700)
    monkeypatch.setattr(timezone, "now", lambda: later)
    assert ask() == 1


def test_the_boards_digest_leaves_out_the_nudge_once_everyone_signed_up(board):
    """D-STILL-NEEDED."""
    from core import reminders

    needed = reminders.ref("invitation_board")
    assert not reminders.needed(needed)
    p = _owner("Slow 1 (demo)", "slow1@example.com")
    services.create_invitation(person=p, actor=board)
    with system_access("t"):
        Invitation.objects.update(created_at=timezone.now() - datetime.timedelta(days=15))
    assert reminders.needed(needed)
