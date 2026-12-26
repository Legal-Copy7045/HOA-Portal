"""Pre-launch sends (D-PRELAUNCH, owner 2026-12-18): "can we build a prelaunch
mode that would allow the board to operate, send pre-launch comms by email,
but hold everything else?"; "it has to be a nuclear button though - 2
approvals before anything goes out ... so no one sends something by mistake";
card: "Everyone with an email on file".

While the pre-launch message hold is on (D173), an announcement drafted as a
pre-launch send goes past it once a board member, its writer included, sends it
with a fresh check (D-ASK, owner 2026-12-25: "Anything that is a communication
doesn't need an second approval"); the board can ask for two others on Approval
rules, and then no fallback shortens it. Then its emails
reach every owner with an address on file, its paper mailing may go through
the print-and-mail service, and everything else stays held.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest import mock

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMessage
from django.urls import reverse

from audit.models import AuditEvent
from comms import mailhold, owner_comms
from comms.models import (
    CommunicationDecision,
    CommunicationDelivery,
    HeldMessage,
    Mailing,
    OwnerCommunication,
)
from comms.services import CommsError, draft_mailed_announcement
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import approval_rules, fresh_mfa, setup_mode
from core import email as core_email
from core.models import ApprovalRuleUse
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_worker():
    with mock.patch("core.background._defer"), mock.patch("community.tasks.notify_board.defer"):
        yield


@pytest.fixture
def production(settings):
    """The production stage of the live portal: where the hold applies."""
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    return settings


@pytest.fixture
def w():
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    owners = [
        make_member(lots=[lots[0]], email="owner.one@example.com"),
        make_member(lots=[lots[1]], email="owner.two@example.com"),
    ]
    # An owner with no login and no address: paper only.
    paper = PersonFactory(email="")
    community.record_ownership(person=paper, lot=lots[2], start_date=days_ago(300), actor=SYSTEM)
    # An owner with no login whose register entry has an address.
    on_file = PersonFactory(email="on.file@example.com")
    community.record_ownership(
        person=on_file,
        lot=LotFactory(street_address="5 Alpha Way"),
        start_date=days_ago(300),
        actor=SYSTEM,
    )
    return {
        "owners": owners,
        "paper": paper,
        "on_file": on_file,
        "board": make_member(board=True, email="board.one@example.com"),
        "board2": make_member(board=True, email="board.two@example.com"),
        "board3": make_member(board=True, email="board.three@example.com"),
        "manager": make_member(roles=[Role.MANAGER], email="manager.m@example.com"),
    }


def _fresh(user):
    return SimpleNamespace(
        user=user,
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def _stale(user):
    return SimpleNamespace(user=user, session={}, META={}, path="/")


def _draft(w, by="board"):
    return draft_mailed_announcement(
        title="The board will self-manage",
        body="From April 1 the board manages the association itself.",
        prelaunch=True,
        actor=w[by],
    )


def _approve(comm, user):
    return owner_comms.approve(comm, actor=user, request=_fresh(user))


def _ask_for_two():
    approval_rules._record(
        "owner_comms.prelaunch", approval_rules.APPROVERS, approval_rules.TWO, actor=None, how="t"
    )
    approval_rules.forget()


def _q(model, **filters):
    with system_access("t"):
        return list(model.objects.filter(**filters))


def _sent_to() -> set[str]:
    return {a for m in mail.outbox for a in m.recipients()}


# --- Drafting ------------------------------------------------------------------------------


def test_a_pre_launch_send_only_while_the_hold_is_on(settings, w):
    settings.DEPLOYMENT_STAGE = "poc"
    with pytest.raises(CommsError, match="only for while the pre-launch message hold is on"):
        _draft(w)
    assert not _q(OwnerCommunication)


def test_the_form_offers_it_only_while_the_hold_is_on(client, settings, production, w):
    client.force_login(w["board"])
    page = client.get(reverse("announcements")).content.decode()
    assert 'name="prelaunch"' in page
    mailhold.switch_off(actor=w["board"], request=_fresh(w["board"]))
    page = client.get(reverse("announcements")).content.decode()
    assert 'name="prelaunch"' not in page


def test_ticking_it_drafts_a_pre_launch_send_and_sends_nothing(client, production, w):
    client.force_login(w["board"])
    response = client.post(
        reverse("announcements"),
        {"title": "Hello neighbors", "body": "News.", "audience": "members", "prelaunch": "on"},
    )
    [comm] = _q(OwnerCommunication, kind="announcement")
    assert response.url == reverse("owner_communication", args=[comm.pk])
    assert owner_comms.is_prelaunch(comm)
    assert not mail.outbox and not _q(Mailing)
    page = client.get(response.url).content.decode()
    assert 'data-testid="prelaunch-send"' in page
    # The page says what it would do, by count, before anyone approves.
    assert "emailed to 3 owners" in page and "paper to 1 owner " in page


# --- Who sends it ----------------------------------------------------------------------------


def test_its_writer_sends_it_with_a_fresh_check_recorded_by_name(production, w):
    comm = _draft(w)
    with pytest.raises(owner_comms.CommunicationError):
        owner_comms.approve(comm, actor=w["board"], request=_stale(w["board"]))
    assert not mail.outbox and not _q(CommunicationDecision)
    st = _approve(comm, w["board"])
    assert st.state == owner_comms.SENT and st.need == 1
    with system_access("t"):
        assert ApprovalRuleUse.objects.filter(
            key=owner_comms.PRELAUNCH_RULE, by=w["board"]
        ).exists()


def test_two_board_members_other_than_the_writer_each_with_a_fresh_check(production, w):
    _ask_for_two()
    comm = _draft(w)
    with pytest.raises(owner_comms.CommunicationError, match="two other board members"):
        _approve(comm, w["board"])  # the writer
    st = _approve(comm, w["board2"])
    assert st.state == owner_comms.WAITING and st.need == 2
    assert not mail.outbox and not _q(Mailing)
    with pytest.raises(owner_comms.CommunicationError, match="different board member"):
        _approve(comm, w["board2"])
    st = _approve(comm, w["board3"])
    assert st.state == owner_comms.SENT
    assert [
        a.metadata["prelaunch"]
        for a in AuditEvent.objects.filter(action="owner_comm.approved").order_by("id")
    ] == [True, True]


def test_an_approval_without_a_fresh_check_is_refused(production, w):
    comm = _draft(w)
    with pytest.raises(owner_comms.CommunicationError):
        owner_comms.approve(comm, actor=w["board2"], request=_stale(w["board2"]))
    assert not _q(CommunicationDecision)


def test_the_manager_never_approves(production, w):
    comm = _draft(w, by="manager")
    with pytest.raises(PermissionDenied):
        _approve(comm, w["manager"])


def test_setup_mode_never_shortens_what_the_board_asks(production, w):
    _ask_for_two()
    setup_mode.start()
    comm = _draft(w)
    with pytest.raises(owner_comms.CommunicationError, match="two other board members"):
        _approve(comm, w["board"])
    st = _approve(comm, w["board2"])
    assert st.state == owner_comms.WAITING
    assert [d.alone for d in _q(CommunicationDecision)] == [False]


def test_an_alone_decision_never_completes_it(production, w):
    """Even a decision row marked alone (however it came) counts as one."""
    _ask_for_two()
    comm = _draft(w)
    with system_access("t"):
        CommunicationDecision.objects.create(
            communication=comm, kind="approve", alone=True, decided_by=w["board2"]
        )
    assert owner_comms.status(comm).state == owner_comms.WAITING


def test_the_approval_rule_has_no_fallback():
    entry = approval_rules.REGISTRY["owner_comms.prelaunch"]
    assert approval_rules.approvals_needed("owner_comms.prelaunch") == 1
    assert approval_rules.preset(entry.key, approval_rules.APPROVERS, approval_rules.HIGH) == (
        approval_rules.TWO
    )
    assert approval_rules.FALLBACK_SETUP not in entry.settings
    assert approval_rules.FALLBACK_SOLE not in entry.settings


def test_the_approve_page_asks_for_a_fresh_check_first(client, production, w):
    comm = _draft(w)
    client.force_login(w["board2"])
    response = client.post(reverse("owner_communication_approve", args=[comm.pk]))
    assert response.status_code == 302
    assert response.url != reverse("owner_communication", args=[comm.pk])
    assert not _q(CommunicationDecision)


# --- Only this message passes the hold ------------------------------------------------------


def _sent(w):
    comm = _draft(w)
    _approve(comm, w["board2"])
    mail.outbox.clear()
    return comm


def test_it_emails_every_owner_with_an_address_on_file(production, w):
    comm = _sent(w)
    owner_comms.deliver_now(comm)
    assert _sent_to() == {"owner.one@example.com", "owner.two@example.com", "on.file@example.com"}
    with system_access("t"):
        rows = {
            d.person_id: (d.channel, d.reason)
            for d in CommunicationDelivery.objects.filter(communication=comm)
        }
    assert rows[w["on_file"].pk] == ("email", "on_file")
    assert rows[w["paper"].pk] == ("paper", "no_consent")
    assert not _q(HeldMessage, channel="email")


def test_its_email_has_no_sign_in_link(production, w):
    comm = _sent(w)
    _subject, body = owner_comms.email_text(comm)
    assert "sign in" not in body.lower()


def test_everything_else_stays_held(production, w):
    _sent(w)
    with core_email.mail_kind("notice"), core_email.mail_about("arc_decision", 7):
        EmailMessage("Other", "Body", None, ["owner.one@example.com"]).send()
    assert not mail.outbox
    assert len(_q(HeldMessage, channel="email")) == 1


def test_a_waiting_or_forged_tag_passes_nothing(production, w):
    _ask_for_two()
    comm = _draft(w)
    _approve(comm, w["board2"])  # one of two
    with core_email.mail_kind("notice"), core_email.mail_about(owner_comms.ABOUT, comm.pk):
        EmailMessage("Forged", "Body", None, ["owner.one@example.com"]).send()
    assert not mail.outbox
    other = draft_mailed_announcement(title="Plain", body="Plain.", actor=w["board"])
    with core_email.mail_kind("notice"), core_email.mail_about(owner_comms.ABOUT, other.pk):
        EmailMessage("Forged", "Body", None, ["owner.one@example.com"]).send()
    assert not mail.outbox


def test_a_released_send_reaches_only_its_own_recipients(production, w):
    comm = _sent(w)
    with core_email.mail_kind("notice"), core_email.mail_about(owner_comms.ABOUT, comm.pk):
        EmailMessage("Same tag", "Body", None, ["stranger@example.com"]).send()
    assert not mail.outbox


def test_its_paper_mailing_may_go_through_the_service(production, w):
    comm = _sent(w)
    release = owner_comms.release_of(comm)
    assert release.mailing_id
    assert not mailhold.paper_refused(True, mailing_id=release.mailing_id)
    with mailhold.paper_context(release.mailing_id):
        mailhold.refuse_paper(live=True, service="postgrid")  # no raise
    assert mailhold.paper_refused(True)
    with mailhold.paper_context(release.mailing_id + 999), pytest.raises(mailhold.MailHoldError):
        mailhold.refuse_paper(live=True, service="postgrid")


def test_the_board_is_told_when_one_goes_out(production, w, django_capture_on_commit_callbacks):
    with (
        mock.patch("community.tasks.notify_board.defer") as told,
        django_capture_on_commit_callbacks(execute=True),
    ):
        comm = _draft(w)
        _approve(comm, w["board2"])
    kinds = [c.kwargs.get("kind") for c in told.call_args_list]
    assert kinds == ["prelaunch_sent"]


def test_a_usual_announcement_is_unchanged(production, w):
    comm = draft_mailed_announcement(title="Plain", body="Plain.", actor=w["board"])
    assert not owner_comms.is_prelaunch(comm)
    st = owner_comms.approve(comm, actor=w["board2"])
    assert st.state == owner_comms.SENT


# --- 0.139.0 release review ------------------------------------------------------------------


def test_the_owners_moved_to_email_get_no_letter_as_well(production, w):
    """BUG-001: only the owners the plan leaves on paper are in its mailing."""
    comm = _sent(w)
    release = owner_comms.release_of(comm)
    [mailing] = _q(Mailing, pk=release.mailing_id)
    people = {pid for g in mailing.groups for pid in g["people"]}
    assert people == {w["paper"].pk}
    assert release.paper_letters == 1


def test_it_is_refused_once_the_hold_is_off(production, w):
    """BUG-002: with mail open it would skip the owners' notice choices."""
    comm = _draft(w)
    mailhold.switch_off(actor=w["board"], request=_fresh(w["board"]))
    with pytest.raises(owner_comms.CommunicationError, match="hold is off"):
        _approve(comm, w["board2"])
    assert not _q(CommunicationDecision)
