"""Catch-up part 41: who hears of a decision after a sale, one ask round per
neighbor answer, and an approval already acknowledged."""

# ruff: noqa: F811 - pytest fixtures imported by name

from contextlib import suppress

import pytest
from django.core import mail
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from arc import appeals, form_files, notify, services, signoffs
from arc import approval_notice as an
from arc.models import (
    ArcRequest,
    ArcState,
    ScanReading,
    SignoffProposal,
    SignoffRequest,
    SignoffState,
)
from arc.tests import test_arc, test_signoffs
from arc.tests import test_form_files as forms
from arc.tests.test_approval_acknowledgement import _ack, _consent
from arc.tests.test_neighbor_objections import _mark_on_paper
from arc.tests.test_paper_acknowledged import _paper, _sent
from arc.tests.test_paper_inbox import deliver, emails, raw_email, ref_of, scan_png, scans
from arc.tests.test_paper_inbox import w as iw  # noqa: F401 - fixture
from audit.models import AuditEvent
from comms import inbox
from comms.models import InboxState
from community import services as community
from community.models import Role
from community.tests.factories import make_member
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from documents.attachments import attachments_for
from documents.models import AttachmentScan, ScanResult

pytestmark = pytest.mark.django_db

w = test_arc.w
nw = test_signoffs.w


def _sold(w):
    buyer = make_member()
    community.transfer_lot(
        w["lot"], new_owners=[buyer.person], transfer_date=timezone.localdate(), actor=SYSTEM
    )
    _consent(buyer)
    return buyer


def _to():
    return {a for m in mail.outbox for a in m.to}


@pytest.mark.parametrize("outcome", [ArcState.DENIED, ArcState.APPROVED])
def test_a_buyer_never_hears_of_the_sellers_request(w, outcome):
    """Decided the day the home was sold: a sale withdraws only what still waits."""
    req = test_arc.submitted(w)
    decision = services.decide(
        req,
        outcome=outcome,
        reasons="Height",
        citation="Declaration Article VI",
        actor=w["reviewer"],
    )
    buyer = _sold(w)
    assert not ArcRequest.objects.for_user(buyer).filter(pk=req.pk).exists()
    req.refresh_from_db()
    mail.outbox.clear()
    notify.send_decision_email(decision.pk)
    assert buyer.email not in _to()
    assert (w["owner"].email in _to()) is (outcome == ArcState.DENIED)  # their own request
    with system_access("t"):
        assert an.owners_still(req, decision) == []
        mail.outbox.clear()
        if outcome == ArcState.DENIED:
            appeals._remind(req, decision, timezone.localdate())
    assert mail.outbox == []
    assert not [i for i in items_for(buyer) if f"#{req.pk}" in i.title]


def test_a_co_owner_from_before_the_request_still_hears(w):
    other = make_member(lots=[w["lot"]])
    _consent(other)
    req = test_arc.submitted(w)
    decision = services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons="Height",
        citation="Declaration Article VI",
        actor=w["reviewer"],
    )
    mail.outbox.clear()
    notify.send_decision_email(decision.pk)
    assert _to() == {w["owner"].email, other.email}


def test_an_approval_already_acknowledged_is_not_asked_about_again(w):
    _consent(w["owner"])
    req = test_arc.submitted(w)
    first = services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    with system_access("t"):
        assert "Please acknowledge this approval" in notify.decision_email(first, req)[1]
    _ack(req, w["owner"])
    second = services._record_decision(
        req, outcome=ArcState.APPROVED, reasons="", conditions="", citation="", actor=w["reviewer"]
    )
    mail.outbox.clear()
    notify.send_decision_email(second.pk)
    (message,) = mail.outbox
    assert "Please acknowledge" not in message.body and "we will remind you" not in message.body
    assert "You may start the work as approved." in message.body
    assert "there is nothing more to acknowledge" in message.body
    assert not getattr(message, "portal_buttons", None)


def _signoff(nw, capture):
    return _sent(nw, capture)[nw["paper_lot"].pk]


def test_a_co_owners_clean_form_keeps_an_objection_of_the_same_round(
    nw, django_capture_on_commit_callbacks
):
    signoff = _signoff(nw, django_capture_on_commit_callbacks)
    with system_access("t"):
        services._ask_neighbors_again(nw["req"])  # changed, not sent out again yet
    signoff.refresh_from_db()
    _mark_on_paper(nw, signoff)
    signoff.refresh_from_db()
    _paper(signoff, make_member(roles=[Role.MANAGER]), name="Co Owner")
    assert signoffs.open_objections([nw["req"].pk]) == {nw["req"].pk: 1}
    with system_access("t"):
        assert {r.ask_round for r in signoff.responses.all()} == {2}
        services._ask_neighbors_again(nw["req"])
    signoff.refresh_from_db()
    _paper(signoff, make_member(roles=[Role.MANAGER]), name="Co Owner")
    assert signoffs.open_objections([nw["req"].pk]) == {}


def _propose(nw, signoff, name, position):
    with system_access("t"):
        reading, _ = ScanReading.objects.get_or_create(
            arc_request=nw["req"],
            attachment_id=1,
            defaults={"requested_by": nw["board"], "state": "done"},
        )
        return SignoffProposal.objects.create(
            reading=reading, signoff=signoff, signer_name=name, position=position
        )


def test_a_corrected_name_keeps_the_objection_on_its_signer(nw, django_capture_on_commit_callbacks):
    signoff = _signoff(nw, django_capture_on_commit_callbacks)
    manager = make_member(roles=[Role.MANAGER])
    marked = _propose(nw, signoff, "Pat Papre", signoffs.PROPOSAL_OBJECTION_MARKED)
    signoffs.confirm_proposal(marked, actor=manager, signer_name="Pat Paper")
    clean = _propose(nw, signoff, "Casey Paper", SignoffState.ACKNOWLEDGED)
    signoffs.confirm_proposal(clean, actor=manager)
    (row,) = signoffs.summary(nw["req"])["objections"]
    assert row.shown_answer.signer_name == "Pat Paper"


def test_an_answer_is_not_kept_when_the_request_could_not_go_on(
    nw, monkeypatch, django_capture_on_commit_callbacks
):
    signoff = _signoff(nw, django_capture_on_commit_callbacks)
    proposal = _propose(nw, signoff, "Pat Paper", SignoffState.ACKNOWLEDGED)

    def stops(*args, **kwargs):
        raise RuntimeError("stopped")

    monkeypatch.setattr(signoffs, "pass_on", stops)
    with pytest.raises(RuntimeError):
        signoffs.confirm_proposal(proposal, actor=make_member(roles=[Role.MANAGER]))
    proposal.refresh_from_db()
    with system_access("t"):
        assert proposal.state == "pending" and not signoff.responses.exists()
        assert SignoffRequest.objects.get(pk=signoff.pk).state == SignoffState.PENDING


def test_a_receipt_naming_nobody_at_a_co_owners_address_is_theirs(w):
    from comms import bounces
    from comms.models import OutgoingEmail

    other = make_member(lots=[w["lot"]])
    _consent(other)
    req = test_arc.submitted(w)
    decision = services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons="Height",
        citation="Declaration Article VI",
        actor=w["reviewer"],
    )
    with system_access("t"):
        OutgoingEmail.objects.create(
            ref="t41",
            provider="ses",
            mail_kind="notice",
            about=notify.about(decision),
            address_hash=bounces.address_hash(other.email),
        )
    fresh = ArcRequest.objects.unscoped("t").get(pk=req.pk)
    assert notify.unsent_for(fresh, w["manager"])[decision.pk]["label"] == "Sending"


@pytest.mark.parametrize("why", ["photo_not_kept", "scan_unanswered"])
def test_a_paper_form_with_a_file_nobody_can_see_stays_in_the_inbox(iw, monkeypatch, why):
    other = ("two.heic", "image/heic", b"\x00\x00\x00\x18ftypheic" + bytes(40))
    if why == "scan_unanswered":
        from documents import scanning
        from documents.models import ScanResult

        other = ("two.png", "image/png", scan_png(iw)[0][2] + b"tail")
        real = scanning.scan

        def scan(upload):
            upload.seek(0)
            tail = upload.read().endswith(b"tail")
            upload.seek(0)
            return (ScanResult.ERROR, "clamav", "") if tail else real(upload)

        monkeypatch.setattr(scanning, "scan", scan)
    deliver(raw_email(subject=f"Form {ref_of(iw)}", files=[*scan_png(iw), other]))
    assert scans() == []
    assert inbox.current_state(emails()[0]) == InboxState.INBOX
    event = AuditEvent.objects.get(action="arc.paper_unmatched")
    assert event.metadata["reason"] == "unread_file"


@pytest.mark.parametrize("why", ["removed", "blocked"])
def test_a_file_stopped_while_the_form_is_made_is_not_in_it(nw, monkeypatch, why):
    """Taken off the request, or stopped by a newer scan, once its sheet was made (#635)."""
    w = nw
    services.remove_file(w["req"], attachments_for(w["req"]).get().pk, actor=w["applicant"])
    plan = forms._add(w, "site plan.pdf", forms._pdf("Fence line"))
    forms._add(w, "gate.pdf", forms._pdf("Gate detail"))
    behind = form_files.behind

    def late(*args, **kw):
        whole = behind(*args, **kw)
        if len(args[1].printed) == 2:
            if why == "removed":
                services.remove_file(w["req"], plan.pk, actor=w["applicant"])
            else:
                AttachmentScan.objects.create(attachment=plan, result=ScanResult.INFECTED)
        return whole

    monkeypatch.setattr(form_files, "behind", late)
    form, sheets = forms._split(forms._print(w))
    assert len(sheets) == 1 and "Gate detail" in sheets[0]
    assert ("site plan.pdf: it has not passed the safety scan" in form) is (why == "blocked")


def test_two_answers_in_one_moment_are_taken_one_after_the_other(
    nw, monkeypatch, django_capture_on_commit_callbacks
):
    """SIR-4800: the request is held before the answer is recorded, so the later of two sees
    the earlier and sends the request on."""
    signoff = _signoff(nw, django_capture_on_commit_callbacks)
    proposal = _propose(nw, signoff, "Pat Paper", SignoffState.ACKNOWLEDGED)
    order, hold, respond = [], signoffs.hold_answers, signoffs.respond
    monkeypatch.setattr(signoffs, "hold_answers", lambda r: (order.append("hold"), hold(r)))
    monkeypatch.setattr(
        signoffs, "respond", lambda *a, **k: (order.append("answer"), respond(*a, **k))[1]
    )
    signoffs.confirm_proposal(proposal, actor=make_member(roles=[Role.MANAGER]))
    assert order[:2] == ["hold", "answer"]


def test_an_answer_on_a_page_from_before_the_change_is_not_taken(
    nw, client, django_capture_on_commit_callbacks
):
    """The page they answer on carries its round: they look at the changed project first."""
    signoff = _sent(nw, django_capture_on_commit_callbacks)[nw["portal_lot"].pk]
    link = reverse("signoff_detail", args=[signoff.pk])
    client.force_login(nw["neighbor"])
    assert 'name="round" value="1"' in client.get(link).content.decode()
    with system_access("t"):
        services._ask_neighbors_again(nw["req"])
        SignoffRequest.objects.filter(pk=signoff.pk).update(sent_at=timezone.now())
    answer = {"position": "approved", "signer_name": "Nina Neighbor", "round": "1"}
    # Another mistake on the old page first: it stays the old page.
    page = client.post(link, {**answer, "signer_name": " "}).content.decode()
    assert "Type your name" in page and 'name="round" value="1"' in page
    bare = {k: v for k, v in answer.items() if k != "round"}  # a page from before 0.195.0
    assert "The project was changed" in client.post(link, bare).content.decode()
    page = client.post(link, answer).content.decode()
    assert "The project was changed after you opened this page" in page
    assert 'name="round" value="2"' in page and " checked>" not in page
    with system_access("t"):
        assert not signoff.responses.exists()
    assert client.post(link, {**answer, "round": "2"}).status_code == 302
    signoff.refresh_from_db()
    assert signoff.state == SignoffState.APPROVED


def test_the_answers_lock_comes_before_the_requests_row(nw):
    """Never the other way around: an upload, or a home added, at the moment a neighbor
    answers would each wait for the other."""
    req, owner = nw["req"], nw["req"].applicant.user
    manager, lots = make_member(roles=[Role.MANAGER]), [nw["portal_lot"]]
    for step in (
        lambda: services.add_owner_files(req, [], actor=owner, request=None),
        lambda: services.add_permit_files(req, [], actor=owner, request=None),
        lambda: services.set_affected_lots(req, lots, actor=manager),
        lambda: signoffs.add_signoff_lot(req, nw["portal_lot"], actor=owner),
    ):
        with CaptureQueriesContext(connection) as ran, suppress(Exception), transaction.atomic():
            step()
        table = f'FROM "{ArcRequest._meta.db_table}"'
        locks = [
            "answers" if "pg_advisory_xact_lock" in q["sql"] else "row"
            for q in ran.captured_queries
            if "pg_advisory_xact_lock" in q["sql"]
            or ("FOR UPDATE" in q["sql"] and table in q["sql"])
        ]
        assert locks[:2] == ["answers", "row"]
