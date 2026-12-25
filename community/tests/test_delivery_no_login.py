"""Email for owners without a login (D-NOLOGIN, owner 2026-12-17): "owners
need to exist in the portal, whether they choose to create a login is their
choice"; statements, letters and voting notices go by email at the email on
file to an owner who chose email, login or not; and the board records an
owner's request for email (or mail again) without an account.
All data here is fictional."""

from __future__ import annotations

import datetime
import json
import time
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import delivery_requests as dr
from community import services
from community.models import (
    ContactProfile,
    DeliveryRequest,
    DeliveryRequestDecision,
    Person,
)
from community.tests.factories import LotFactory, days_ago, make_member
from core import approval_rules
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()


def _fresh(client, user):
    client.force_login(user)
    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def _fresh_request(rf, user):
    request = rf.post("/")
    request.user = user
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    return request


def _owner(lot, name, email="", *, consent=None):
    """A current owner with no login."""
    with system_access("test setup"):
        person = Person.objects.create(display_name=name, email=email)
    services.record_ownership(person=person, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    if consent is not None:
        with system_access("test setup"):
            ContactProfile.objects.update_or_create(
                person=person,
                defaults={
                    "electronic_notice_consent": consent,
                    "consent_changed_at": timezone.now(),
                },
            )
    return person


def _profile(person):
    with system_access("t"):
        return ContactProfile.objects.filter(person=person).first()


# --- Delivery at the email on file, login or not -------------------------------------------


def test_email_on_file_is_the_login_email_else_the_record():
    lot = LotFactory()
    casey = _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    assert services.email_on_file(casey) == "casey.m@example.com"
    member = make_member(lots=[LotFactory()])
    with system_access("t"):
        person = Person.objects.select_related("user").get(user=member)
    assert services.email_on_file(person) == member.email.lower()


def test_a_consenting_owner_without_a_login_gets_statements_by_email_not_paper():
    lot = LotFactory()
    casey = _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    assert services.statement_by_email(casey, _profile(casey))
    assert not services.statement_by_post(casey, _profile(casey))
    paper, emailed, _asked = services.paper_statement_lots()
    assert lot.pk in emailed and lot.pk not in paper


def test_without_consent_or_without_an_email_it_stays_paper():
    lot, other = LotFactory(), LotFactory()
    morgan = _owner(lot, "Morgan Fictional", "morgan.f@example.com", consent=False)
    pat = _owner(other, "Pat Imaginary", "", consent=True)
    assert services.statement_by_post(morgan, _profile(morgan))
    assert services.statement_by_post(pat, _profile(pat))


def test_the_statement_email_reaches_them_without_signed_in_links(mailoutbox):
    from community.models import Account
    from ledger import statement_email

    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    [r] = statement_email.recipients(account)
    assert r.email == "casey.m@example.com" and not r.has_login
    assert statement_email.send_for_account(account, year=TODAY.year, month=TODAY.month) == 1
    [msg] = mailoutbox
    assert msg.to == ["casey.m@example.com"]
    assert reverse("my_account") not in msg.body
    assert reverse("my_profile") not in msg.body
    assert "Activate your portal account" in msg.body
    assert "To get them by mail again, contact the association." in msg.body


def test_generated_letters_go_by_email_to_a_consenting_owner_without_a_login():
    from comms import document_send

    lot = LotFactory()
    casey = _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    morgan = _owner(LotFactory(), "Morgan Fictional", "morgan.f@example.com", consent=False)
    assert document_send.chosen_way(casey) == document_send.EMAIL
    assert document_send.chosen_way(morgan) == document_send.MAIL


def test_arc_notices_reach_a_consenting_owner_without_a_login():
    from arc import approval_notice

    casey = _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    assert approval_notice.email_targets([casey.pk]) == {casey.pk: ["casey.m@example.com"]}


# --- Voting notices (owner 2026-12-17: "Email only, no paper") -----------------------------


def test_voting_notice_goes_by_email_and_that_home_gets_no_letter(
    mailoutbox, django_capture_on_commit_callbacks
):
    from governance import paper_voting

    emailed_lot, paper_lot, login_lot = LotFactory(), LotFactory(), LotFactory()
    _owner(emailed_lot, "Casey Madeup", "casey.m@example.com", consent=True)
    _owner(paper_lot, "Morgan Fictional", "morgan.f@example.com", consent=False)
    make_member(lots=[login_lot])
    unreached = paper_voting.unreached_lot_ids()
    assert paper_lot.pk in unreached
    assert emailed_lot.pk not in unreached and login_lot.pk not in unreached
    assert paper_voting.notice_email_targets() == {emailed_lot.pk: ["casey.m@example.com"]}

    target = _vote_target()
    with (
        mock.patch("governance.window.window", return_value=(None, None)),
        mock.patch("governance.vote_documents.frozen", return_value=None),
        mock.patch.object(paper_voting, "record_event") as audit,
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert paper_voting.email_notices(target) == 1
    [msg] = mailoutbox
    assert msg.to == ["casey.m@example.com"]
    assert "Voting is open" in msg.subject
    assert "this notice comes by email" in msg.body
    assert "{contact}" not in msg.body and "{association}" not in msg.body
    meta = audit.call_args.kwargs["metadata"]
    assert meta["recipients"] == 1 and "@" not in json.dumps(meta)


# --- The board records the owner's request -------------------------------------------------


@pytest.fixture
def w(rf):
    board = make_member(board=True)
    other_board = make_member(board=True)
    lot = LotFactory()
    casey = _owner(lot, "Casey Madeup", "casey.m@example.com")
    return {
        "board": board,
        "other": other_board,
        "casey": casey,
        "lot": lot,
        "req": _fresh_request(rf, board),
        "other_req": _fresh_request(rf, other_board),
    }


def _record(w, *, choice="email", actor=None, request=None):
    return dr.record(
        w["casey"],
        choice=choice,
        asked_on=TODAY - datetime.timedelta(days=2),
        how="letter",
        note="Signed form from Casey, filed in Documents.",
        actor=actor or w["board"],
        request=request or w["req"],
    )


def test_one_board_member_records_it_and_it_applies_at_once(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    with (
        mock.patch("core.approval_rules.alone", return_value="rule"),
        mock.patch("core.approval_rules.record_alone") as recorded,
        django_capture_on_commit_callbacks(execute=True),
    ):
        req = _record(w)
    assert recorded.called
    assert dr.hasattr_decision(req) and req.decision.outcome == "approved"
    profile = _profile(w["casey"])
    assert profile.electronic_notice_consent and profile.consent_changed_at
    assert services.statement_by_email(w["casey"], profile)
    [msg] = mailoutbox
    assert msg.to == ["casey.m@example.com"]
    assert "will come by email" in msg.subject
    for action in ("person.delivery_request_recorded", "person.delivery_request_decided"):
        event = AuditEvent.objects.get(action=action)
        assert "@" not in json.dumps(event.metadata)
        assert "Casey" not in json.dumps(event.metadata)


def test_switching_back_to_mail(w, django_capture_on_commit_callbacks):
    with (
        mock.patch("core.approval_rules.alone", return_value="rule"),
        mock.patch("core.approval_rules.record_alone"),
    ):
        _record(w)
        _record(w, choice="post")
    assert not _profile(w["casey"]).electronic_notice_consent
    assert services.statement_by_post(w["casey"], _profile(w["casey"]))


def test_when_the_rule_needs_another_board_member_it_waits_in_my_items(w):
    from core.my_items import items_for

    with mock.patch("core.approval_rules.alone", return_value=""):
        req = _record(w)
        assert not dr.hasattr_decision(req)
        assert not _profile(w["casey"]) or not _profile(w["casey"]).electronic_notice_consent
        with pytest.raises(dr.DeliveryError, match="different board member"):
            dr.approve(req, actor=w["board"], request=w["req"])
        with mock.patch("core.approval_rules.starter_could_finish", return_value=False):
            titles = [i.title for i in items_for(w["other"])]
            assert "Casey Madeup asked for notices by email" in titles
            assert "Casey Madeup asked for notices by email" not in [
                i.title for i in items_for(w["board"])
            ]
        dr.approve(req, actor=w["other"], request=w["other_req"])
    assert _profile(w["casey"]).electronic_notice_consent


def test_refuse_needs_a_reason_and_the_recorder_withdraws(w):
    with mock.patch("core.approval_rules.alone", return_value=""):
        req = _record(w)
        with pytest.raises(dr.DeliveryError, match="Say why"):
            dr.refuse(req, note="", actor=w["other"], request=w["other_req"])
        decision = dr.refuse(req, note="", actor=w["board"], request=w["req"])
    assert decision.outcome == "withdrawn"
    assert not _profile(w["casey"]) or not _profile(w["casey"]).electronic_notice_consent


def test_refused_for_someone_with_a_login(w):
    member = make_member(lots=[LotFactory()])
    with system_access("t"):
        person = Person.objects.get(user=member)
    with pytest.raises(dr.DeliveryError, match="They have a login"):
        dr.record(
            person,
            choice="email",
            asked_on=TODAY,
            how="phone",
            note="Called the office.",
            actor=w["board"],
            request=w["req"],
        )


def test_email_needs_an_email_on_record_and_a_note(w):
    with system_access("t"):
        Person.objects.filter(pk=w["casey"].pk).update(email="")
        w["casey"].refresh_from_db()
    with pytest.raises(dr.DeliveryError, match="Email on record"):
        _record(w)
    with pytest.raises(dr.DeliveryError, match="Say how you know"):
        dr.record(
            w["casey"],
            choice="post",
            asked_on=TODAY,
            how="phone",
            note="",
            actor=w["board"],
            request=w["req"],
        )


def test_not_without_a_fresh_check_once_the_board_switches_it_on(w, rf):
    approval_rules._record(
        "community.delivery_request", approval_rules.FRESH, True, actor=None, how="test"
    )
    request = rf.post("/")
    request.user = w["board"]
    request.session = {}
    with pytest.raises(services.StaffFreshCheckNeeded):
        _record(w, request=request)
    with system_access("t"):
        assert not DeliveryRequest.objects.exists()


def test_never_ones_own_household(w, rf):
    """D65: a board member who shares the home records nothing for a co-owner."""
    board_owner = make_member(board=True, lots=[w["lot"]])
    with pytest.raises(dr.DeliveryError, match="shares a home"):
        _record(w, actor=board_owner, request=_fresh_request(rf, board_owner))


def test_owners_cannot_record_or_decide(w, client):
    owner = make_member(lots=[LotFactory()])
    _fresh(client, owner)
    response = client.post(
        reverse("person_delivery", args=[w["casey"].pk]),
        {"choice": "email", "asked_on": TODAY.isoformat(), "how": "letter", "note": "Fake ask"},
    )
    assert response.status_code in (403, 404)
    with system_access("t"):
        assert not DeliveryRequest.objects.exists()


def test_records_are_append_only(w):
    with (
        mock.patch("core.approval_rules.alone", return_value="rule"),
        mock.patch("core.approval_rules.record_alone"),
    ):
        req = _record(w)
    with system_access("t"), pytest.raises(AppendOnlyError):
        req.note = "changed"
        req.save()
    with system_access("t"), pytest.raises(AppendOnlyError):
        DeliveryRequestDecision.objects.get(request=req).delete()


def test_the_person_page_shows_the_box_and_records_it(w, client):
    _fresh(client, w["board"])
    page = client.get(reverse("person_detail", args=[w["casey"].pk]))
    assert b'data-testid="person-delivery-request"' in page.content
    with (
        mock.patch("core.approval_rules.alone", return_value="rule"),
        mock.patch("core.approval_rules.record_alone"),
    ):
        response = client.post(
            reverse("person_delivery", args=[w["casey"].pk]),
            {
                "choice": "email",
                "asked_on": TODAY.isoformat(),
                "how": "letter",
                "note": "Signed form, filed in Documents.",
            },
            follow=True,
        )
    assert b"Recorded and applied" in response.content
    assert _profile(w["casey"]).electronic_notice_consent
    assert b'data-testid="delivery-history"' in response.content


# --- 0.134.0 release fixes (release review and Aikido on the prepared work) -------------------


def test_a_new_email_on_record_puts_an_email_choice_back_to_mail_and_tells_the_old_address(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    """MEDIUM (all three reviewers): one board member changing Email on record
    must not redirect statements and notices of an owner who chose email."""
    with (
        mock.patch("core.approval_rules.alone", return_value="rule"),
        mock.patch("core.approval_rules.record_alone"),
    ):
        _record(w)
    assert services.statement_by_email(w["casey"], _profile(w["casey"]))
    mailoutbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        done = services.set_email_by_board(
            w["casey"], "casey.new@example.com", actor=w["other"], request=w["other_req"]
        )
    assert done["changed"] and done["email_choice_reset"]
    w["casey"].refresh_from_db()
    profile = _profile(w["casey"])
    assert not profile.electronic_notice_consent and profile.consent_changed_at is None
    assert services.statement_by_post(w["casey"], profile)
    [msg] = mailoutbox
    assert msg.to == ["casey.m@example.com"]
    assert "casey.new@example.com" not in msg.body
    assert "by mail" in msg.body
    event = AuditEvent.objects.get(action="person.email_set_by_board")
    assert event.metadata["email_choice_reset"] is True
    assert "@" not in json.dumps(event.metadata)


def test_a_new_email_on_record_leaves_a_mail_choice_alone(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        done = services.set_email_by_board(
            w["casey"], "casey.new@example.com", actor=w["other"], request=w["other_req"]
        )
    assert done["changed"] and not done["email_choice_reset"]
    assert not _profile(w["casey"]) or not _profile(w["casey"]).electronic_notice_consent
    [told] = mailoutbox  # release review BUG-001: the earlier address hears of it
    assert told.to == ["casey.m@example.com"] and "Until you ask" not in told.body


def test_approving_refuses_when_the_email_on_record_changed_since(w):
    with mock.patch("core.approval_rules.alone", return_value=""):
        req = _record(w)
        with system_access("t"):
            Person.objects.filter(pk=w["casey"].pk).update(email="casey.new@example.com")
        with pytest.raises(dr.DeliveryError, match="email on record changed"):
            dr.approve(req, actor=w["other"], request=w["other_req"])
    assert not _profile(w["casey"]) or not _profile(w["casey"]).electronic_notice_consent


def test_a_board_member_of_the_household_gets_no_approve_button(w, rf):
    """EXP-004: the card never offers Approve to a recused board member."""
    with mock.patch("core.approval_rules.alone", return_value=""):
        _record(w)
    board_owner = make_member(board=True, lots=[w["lot"]])
    assert not dr.card(board_owner, w["casey"])["may_decide"]
    assert dr.card(w["other"], w["casey"])["may_decide"]


def _vote_target():
    """A real vote (D-SENDREC: the send record names it, and the send reads
    it again)."""
    from governance import services as gov
    from governance.models import VoteKind

    return gov.create_vote(
        title="Lakeview fence rule",
        kind=VoteKind.FORMAL,
        options=["Yes", "No"],
        actor=make_member(board=True),
    )


def test_a_failed_voting_notice_email_puts_that_home_in_a_paper_batch(
    mailoutbox, django_capture_on_commit_callbacks
):
    """BUG-002: the email is not sent silently; a home it did not reach gets
    the letter after all."""
    from governance import paper_voting

    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    target = _vote_target()
    with (
        mock.patch("governance.window.window", return_value=(None, None)),
        mock.patch("governance.vote_documents.frozen", return_value=None),
        mock.patch.object(paper_voting, "record_event"),
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("mail down")),
        mock.patch.object(paper_voting, "_paper_after_failed_email") as paper,
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert paper_voting.email_notices(target) == 1
    paper.assert_called_once()
    assert paper.call_args.args[1] == [lot.pk]


def test_a_bounced_address_gets_the_voting_letter_not_the_email():
    """Aikido (PR 217): a hard bounce since last cleared means paper."""
    from comms import bounces
    from comms.models import EmailBounce
    from governance import paper_voting

    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    assert paper_voting.notice_email_targets() == {lot.pk: ["casey.m@example.com"]}
    with system_access("t"):
        EmailBounce.objects.create(
            address_hash=bounces.address_hash("casey.m@example.com"),
            kind="hard",
            mail_kind="notice",
            received_at=timezone.now(),
            dedupe="test-bounce-casey",
        )
    assert paper_voting.notice_email_targets() == {}
    assert lot.pk in paper_voting.unreached_lot_ids()


def test_the_voting_notice_is_emailed_once_per_opening(
    mailoutbox, django_capture_on_commit_callbacks
):
    """Aikido (PR 217): a second prepare() with no paper batch sends nothing."""
    from governance import paper_voting
    from governance import services as gov
    from governance.models import VoteKind

    _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    board = make_member(board=True)
    vote = gov.create_vote(
        title="Pond fountain?", kind=VoteKind.FORMAL, options=["Yes", "No"], actor=board
    )
    with (
        mock.patch("governance.window.window", return_value=(None, None)),
        mock.patch("governance.vote_documents.frozen", return_value=None),
        django_capture_on_commit_callbacks(execute=True),
    ):
        paper_voting.prepare(vote, actor=board)
        paper_voting.prepare(vote, actor=board)
    assert [m.to for m in mailoutbox] == [["casey.m@example.com"]]


def test_a_letter_is_not_emailed_to_an_email_on_record_nobody_chose():
    """BUG-003: without a login, only an owner who chose email is emailed."""
    from comms import document_send

    casey = _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    morgan = _owner(LotFactory(), "Morgan Fictional", "morgan.f@example.com")
    doc = mock.MagicMock()
    with mock.patch.object(document_send, "_people", return_value=[casey, morgan]):
        targets = document_send.email_targets(doc)
    assert [t["email"] for t in targets] == ["casey.m@example.com"]


def test_whoever_set_the_email_cannot_also_move_them_to_email_alone(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    """Release review BUG-001: set a new address, then record email alone: it
    waits for another board member, and the earlier address is told."""
    with django_capture_on_commit_callbacks(execute=True):
        services.set_email_by_board(
            w["casey"], "casey.new@example.com", actor=w["board"], request=w["req"]
        )
    [told] = mailoutbox
    assert told.to == ["casey.m@example.com"] and "casey.new" not in told.body
    w["casey"].refresh_from_db()
    with (
        mock.patch("core.approval_rules.alone", return_value="rule"),
        mock.patch("core.approval_rules.record_alone"),
    ):
        req = _record(w)
        assert not dr.hasattr_decision(req)
        with pytest.raises(dr.DeliveryError):
            dr.approve(req, actor=w["board"], request=w["req"])
        dr.approve(req, actor=w["other"], request=w["other_req"])
    assert _profile(w["casey"]).electronic_notice_consent


def test_an_email_the_register_fills_in_never_inherits_an_email_choice():
    """Release review EXP-001."""
    casey = _owner(LotFactory(), "Casey Madeup", "", consent=True)
    assert services.fill_email_from_register(casey.pk, "casey.m@example.com")
    profile = _profile(casey)
    assert not profile.electronic_notice_consent and profile.consent_changed_at is None


def test_a_waiting_request_leaves_my_items_once_they_sign_up(w):
    """Release review BUG-003."""
    from accounts.models import User

    with mock.patch("core.approval_rules.alone", return_value=""):
        _record(w)
    assert dr.board_items(w["other"])
    user = User.objects.create_user(email="casey.login@example.com", password=None)
    with system_access("t"):
        Person.objects.filter(pk=w["casey"].pk).update(user=user)
    assert dr.board_items(w["other"]) == []


def test_when_the_mail_service_is_down_every_emailed_home_gets_a_letter(
    django_capture_on_commit_callbacks,
):
    """Release review BUG-002: a backend failure is never silent."""
    from governance import paper_voting

    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    with (
        mock.patch("governance.window.window", return_value=(None, None)),
        mock.patch("governance.vote_documents.frozen", return_value=None),
        mock.patch.object(paper_voting, "record_event"),
        mock.patch("django.core.mail.get_connection", side_effect=OSError("down")),
        mock.patch.object(paper_voting, "_paper_after_failed_email") as paper,
        django_capture_on_commit_callbacks(execute=True),
    ):
        paper_voting.email_notices(_vote_target())
    assert paper.call_args.args[1] == [lot.pk]


# --- Aikido PR 224 ------------------------------------------------------------------------


def test_a_no_login_co_owner_gets_the_notice_when_a_co_owner_has_a_login():
    from governance import paper_voting

    lot = LotFactory()
    make_member(lots=[lot])
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    assert paper_voting.notice_email_targets() == {lot.pk: ["casey.m@example.com"]}
    assert lot.pk not in paper_voting.unreached_lot_ids()


def test_a_failed_statement_email_without_a_login_mails_the_statement(
    django_capture_on_commit_callbacks,
):
    from community.models import Account
    from ledger import statement_email

    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    with (
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("mail down")),
        mock.patch("ledger.statement_send.send") as mailed,
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert statement_email.send_for_account(account, year=TODAY.year, month=TODAY.month) == 0
    mailed.assert_called_once()
    assert mailed.call_args.kwargs["channel"] == "mail"


def test_a_request_is_refused_once_a_login_is_linked(w):
    from accounts.models import User

    with mock.patch("core.approval_rules.alone", return_value=""):
        req = _record(w)
        user = User.objects.create_user(email="casey.login@example.com", password=None)
        with system_access("t"):
            Person.objects.filter(pk=w["casey"].pk).update(user=user)
        with pytest.raises(dr.DeliveryError, match="They have a login"):
            dr.approve(req, actor=w["other"], request=w["other_req"])


def test_a_failed_statement_email_for_a_past_month_mails_that_month(
    django_capture_on_commit_callbacks,
):
    """Aikido PR 224 round 2: never today's statement for a past month's run."""
    from community.models import Account
    from ledger import statement_email

    lot = LotFactory()
    _owner(lot, "Casey Madeup", "casey.m@example.com", consent=True)
    past = TODAY.replace(day=1) - datetime.timedelta(days=1)
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
        Account.objects.filter(pk=account.pk).update(opened_on=past.replace(day=1))
        account.refresh_from_db()
    with (
        mock.patch("ledger.statement_send.send") as mailed,
        django_capture_on_commit_callbacks(execute=True),
    ):
        statement_email._mail_after_failed_email(account, year=past.year, month=past.month)
    assert mailed.call_args.kwargs["period"] == f"{past.year:04d}-{past.month:02d}"


def test_an_email_choice_reset_skips_someone_who_just_signed_up_and_is_audited():
    """Aikido PR 224 round 2: the login is read now, and the reset is audited."""
    from django.db import transaction

    from accounts.models import User

    casey = _owner(LotFactory(), "Casey Madeup", "casey.m@example.com", consent=True)
    with transaction.atomic():
        assert services._reset_email_choice_on_new_address(casey)
    assert AuditEvent.objects.filter(action="profile.delivery_reset").count() == 1
    morgan = _owner(LotFactory(), "Morgan Fictional", "morgan.f@example.com", consent=True)
    user = User.objects.create_user(email="morgan.login@example.com", password=None)
    with system_access("t"):
        Person.objects.filter(pk=morgan.pk).update(user=user)
    with transaction.atomic():
        assert not services._reset_email_choice_on_new_address(morgan)  # stale copy, no user
    assert _profile(morgan).electronic_notice_consent
