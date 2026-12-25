"""The 0.88.0 security review's ARC findings (decided overnight, 2026-12-09).

B1. An appeal too few board members may decide is referred to the board
    meeting when it is filed; the minutes field shows, and is required,
    exactly when the vote is at a meeting.
B2. A file removed from a draft is served to nobody and never read.
B3. Removed files do not count toward the attachment caps.
B4. The nightly referral sweep works on the locked row, once.
B5. Votes already cast that a referral makes enough decide the request.
B6. A new round counts its shortfall afresh; Remind only for someone a
    reminder reaches; a recused board member is labeled a board member.
C-N1. A mailed neighbor form counts as asked when it is actually mailed.
Fictional data only."""

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from arc import services, signoffs
from arc.models import ArcRequest, ArcState, Decision, DecisionVote, SignoffRequest
from arc.tests.test_owner_feedback_088 import _draft, _neighbors_state, _page, _panel
from arc.tests.test_signoffs import w as nw  # noqa: F401
from arc.tests.test_two_votes_send_back import in_review, near_deadline, w  # noqa: F401
from audit.models import AuditEvent
from community import services as community
from core.policy import SYSTEM
from core.scoping import system_access
from documents.attachments import attach
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db

REVIEW, APPEAL = services.VoteStage.REVIEW, services.VoteStage.APPEAL


def _decided(w):  # noqa: F811
    req = in_review(w)
    services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons="Too tall",
        actor=w["r1"],
        citation="Declaration § 9.3",
    )
    services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons="Too tall",
        actor=w["r2"],
        citation="Declaration § 9.3",
    )
    req.refresh_from_db()
    assert req.state == ArcState.DENIED
    return req


def _appeal(w, req):  # noqa: F811
    services.ARC.apply(req, "appeal", actor=w["owner"], note="Neighbor fences are 5 ft")
    req.refresh_from_db()
    return req


def _recuse(user, lot):
    """Make ``user`` an owner of ``lot`` (an affected home): recused."""
    from community.models import Person
    from community.tests.factories import days_ago

    with system_access("t"):
        person = Person.objects.get(user=user)
    community.record_ownership(person=person, lot=lot, start_date=days_ago(5), actor=SYSTEM)


# --- B1 -----------------------------------------------------------------------------------------


def test_a_short_appeal_is_referred_when_filed_and_decided_at_the_meeting(client, w):  # noqa: F811
    from governance.models_agenda import AgendaItem

    req = _decided(w)
    community.set_rule(
        key="arc.appeal_approvals_required", value="4", citation="Decl §9.5", actor=w["b1"]
    )
    req = _appeal(w, req)
    # Three board members, four required: on the next meeting's agenda at once.
    assert req.state == ArcState.APPEAL and req.referred_stage == APPEAL
    assert AuditEvent.objects.filter(action="arc.referred_to_meeting").count() == 1
    with system_access("t"):
        assert AgendaItem.objects.filter(title__contains=f"#{req.pk}").count() == 1
    # The form asks for the minutes, and the vote needs them.
    panel = _panel(_page(client, w["b1"], req))
    assert 'name="at_meeting"' in panel and "required" in panel.split('name="at_meeting"')[1][:80]
    with pytest.raises(services.ArcError, match="minutes"):
        services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="Fine", actor=w["b1"])
    for who in ("b1", "b2"):
        services.decide_appeal(
            req, outcome=ArcState.APPROVED, reasons="Fine", at_meeting="Minutes item 3",
            actor=w[who],
        )  # fmt: skip
    # At the meeting: everyone not recused (three), not the rule's four.
    decision = services.decide_appeal(
        req, outcome=ArcState.APPROVED, reasons="Fine", at_meeting="Minutes item 3", actor=w["b3"]
    )
    assert decision and decision.is_appeal and decision.at_board_meeting == "Minutes item 3"


def test_an_appeal_enough_may_decide_is_not_referred_and_needs_no_minutes(client, w):  # noqa: F811
    req = _appeal(w, _decided(w))
    assert req.referred_stage == ""
    panel = _panel(_page(client, w["b1"], req))
    assert 'name="at_meeting"' not in panel
    services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="Fine", actor=w["b1"])
    decision = services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="Ok", actor=w["b2"])
    assert decision and decision.at_board_meeting == ""


def test_a_board_member_sees_the_vote_a_due_referral_would_give_them(client, w):  # noqa: F811
    """A short review near its deadline, not referred yet: the board member's
    vote would refer it, so the form shows (with the minutes field) now,
    not after the nightly sweep; the committee member's never asks for them."""
    from arc.tests.test_owner_feedback_088 import _short_committee

    req = _short_committee(w)
    assert not req.referred_stage
    board = _panel(_page(client, w["b1"], req))
    assert 'name="at_meeting"' in board and "required" in board.split('name="at_meeting"')[1][:80]
    assert services.needs_meeting_reference(req, REVIEW, w["b1"])
    reviewer = _panel(_page(client, w["r1"], req))
    assert 'name="outcome"' in reviewer and 'name="at_meeting"' not in reviewer
    # Not yet due: no form for the board member, no minutes for anyone.
    far = _short_committee(w, near=False)
    assert 'name="outcome"' not in _panel(_page(client, w["b1"], far))
    assert not services.needs_meeting_reference(far, REVIEW, w["b1"])


# --- B2, B3 ------------------------------------------------------------------------------------


def test_a_removed_file_is_served_to_nobody_and_never_read(client, w, monkeypatch):  # noqa: F811
    from core import ai

    req, wrong, right = _draft(w)
    services.remove_file(req, wrong.pk, actor=w["owner"])
    for who in (w["owner"], w["manager"], w["b1"]):
        client.force_login(who)
        assert client.get(reverse("arc_file", args=[req.pk, wrong.pk])).status_code == 404
    client.force_login(w["owner"])
    assert client.get(reverse("arc_file", args=[req.pk, right.pk])).status_code == 200
    monkeypatch.setattr(ai, "api_key", lambda: "test-key")
    monkeypatch.setattr(ai, "paid_key", lambda *_: True)
    with pytest.raises(signoffs.SignoffError, match="Choose one of this request's files"):
        signoffs.request_reading(req, wrong.pk, actor=w["manager"])


def test_removed_files_do_not_count_toward_the_caps(w, settings):  # noqa: F811
    from documents.services import DocumentError

    settings.ATTACHMENTS_PER_OBJECT_MAX = 2
    req, wrong, _right = _draft(w)
    with pytest.raises(DocumentError, match="maximum number of files"):
        attach(req, pdf("third.pdf"), actor=w["owner"])
    services.remove_file(req, wrong.pk, actor=w["owner"])
    assert attach(req, pdf("third.pdf"), actor=w["owner"])


# --- B4, B5 ------------------------------------------------------------------------------------


def test_the_sweep_refers_on_the_locked_row_once(w, monkeypatch):  # noqa: F811
    from arc.tests.test_owner_feedback_088 import _short_committee

    req = _short_committee(w)
    seen = []
    real = services.refer_when_due

    def spy(locked, stage):
        seen.append((connection.in_atomic_block, locked.referred_stage))
        return real(locked, stage)

    monkeypatch.setattr(services, "refer_when_due", spy)
    assert services.refer_short_requests() == 1
    assert services.refer_short_requests() == 0  # already referred: read again, skipped
    assert seen == [(True, "")]
    assert AuditEvent.objects.filter(action="arc.referred_to_meeting").count() == 1
    req.refresh_from_db()
    assert req.referred_stage == REVIEW


def test_votes_a_referral_makes_enough_decide_the_request(w):  # noqa: F811
    community.set_rule(key="arc.approvals_required", value="4", citation="Decl §9.3", actor=w["b1"])
    for b in ("b1", "b2", "b3"):
        _recuse(w[b], w["neighbor_lot"])  # no board member may decide this one
    req = in_review(w)
    for r in ("r1", "r2", "r3"):
        pending = services.decide(req, outcome=ArcState.APPROVED, actor=w[r])
        assert not pending
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW and not req.referred_stage
    near_deadline(req)
    assert services.refer_short_requests() == 1
    req.refresh_from_db()
    # At the meeting everyone not recused (the three) is enough: decided.
    assert req.referred_stage == REVIEW and req.state == ArcState.APPROVED
    decision = Decision.objects.get(request=req)
    assert sorted(decision.agreed_by) == sorted(w[r].pk for r in ("r1", "r2", "r3"))
    assert decision.decided_by is None


def test_a_referral_decides_nothing_while_the_votes_disagree(w):  # noqa: F811
    community.set_rule(key="arc.approvals_required", value="4", citation="Decl §9.3", actor=w["b1"])
    for b in ("b1", "b2", "b3"):
        _recuse(w[b], w["neighbor_lot"])
    req = in_review(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r2"])
    services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons="Too tall",
        actor=w["r3"],
        citation="Declaration § 9.3",
    )
    near_deadline(req)
    services.refer_short_requests()
    req.refresh_from_db()
    assert req.referred_stage == REVIEW and req.state == ArcState.IN_REVIEW
    assert not Decision.objects.filter(request=req).exists()


# --- B6 ----------------------------------------------------------------------------------------


def test_a_new_round_counts_its_shortfall_afresh(w):  # noqa: F811
    from arc.tests.test_owner_feedback_088 import _short_committee

    req = _short_committee(w, near=False)
    services.refer_when_due(req, REVIEW)
    req.refresh_from_db()
    assert req.reviewer_short_since is not None
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        state=ArcState.CHANGES_REQUESTED, changes_requested_at=timezone.now()
    )
    req.refresh_from_db()
    services.resubmit(req, actor=w["owner"])
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW and req.review_round == 2
    assert req.reviewer_short_since is None


def test_remind_only_for_a_login_a_reminder_reaches(client, w):  # noqa: F811
    """B6: an inactive login is never a voter (eligibility needs an active
    login), and a login without an email address gets no Remind button."""
    from django.contrib.auth import get_user_model

    req = in_review(w)
    users = get_user_model().objects
    users.filter(pk=w["r2"].pk).update(email="")
    users.filter(pk=w["r3"].pk).update(is_active=False)
    rows = {r["user"].pk: r for r in services.voters(req, REVIEW, viewer=w["b1"])}
    assert w["r3"].pk not in rows
    assert rows[w["r2"].pk]["can_remind"] is False
    assert rows[w["r1"].pk]["can_remind"] is True
    panel = _panel(_page(client, w["b1"], req))
    who = panel.split('data-testid="who-votes"')[1].split("</ul>")[0]
    assert who.count('data-testid="voter-remind"') == 1


def test_a_recused_board_member_is_labeled_a_board_member(client, w):  # noqa: F811
    from arc.tests.test_owner_feedback_088 import _short_committee

    _recuse(w["b2"], w["neighbor_lot"])
    req = _short_committee(w)
    services.refer_if_short(req, REVIEW)
    req.refresh_from_db()
    rows = {r["user"].pk: r for r in services.voters(req, REVIEW, viewer=w["b1"])}
    assert rows[w["b2"].pk].get("cannot") and rows[w["b2"].pk]["as_committee"] is False
    assert rows[w["neighbor_reviewer"].pk]["as_committee"] is True
    who = _panel(_page(client, w["b1"], req)).split('data-testid="who-votes"')[1]
    assert "Board member · cannot vote on this request" in who
    assert "Committee member · cannot vote on this request" in who


# --- C-N1 --------------------------------------------------------------------------------------


def _mail_the_form(nw):  # noqa: F811
    from comms import document_send

    req = _neighbors_state(nw)
    result = document_send.send("arc_signoff_form", str(req.pk), channel="mail", actor=nw["board"])
    return req, result


def _asked(req):
    with system_access("t"):
        return list(
            SignoffRequest.objects.filter(arc_request=req, lot__isnull=False).values_list(
                "lot_id", "sent_at"
            )
        )


def test_a_mailed_form_counts_as_asked_only_once_it_is_mailed(nw):  # noqa: F811
    from comms import papermail
    from comms.models import Mailing

    req, result = _mail_the_form(nw)
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
    mailed_lots = {g["lot"] for g in mailing.groups}
    # Queued, not mailed: nobody it went to is asked, no deadline runs.
    assert all(sent is None for lot, sent in _asked(req) if lot in mailed_lots)
    assert signoffs.deadline(req) is None
    papermail.record_mailed(mailing, actor=nw["board"], mailed_on=timezone.localdate())
    asked = dict(_asked(req))
    assert all(asked[lot] is not None for lot in mailed_lots)
    assert signoffs.deadline(req) is not None


def test_a_mailing_not_sent_starts_no_clock(nw):  # noqa: F811
    from comms import papermail
    from comms.models import Mailing

    req, result = _mail_the_form(nw)
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
    papermail.record_mailed(mailing, actor=nw["board"], discard=True)
    mailed_lots = {g["lot"] for g in mailing.groups}
    assert all(sent is None for lot, sent in _asked(req) if lot in mailed_lots)


def test_a_mailing_marked_later_dates_the_ask_from_the_mailing_day(nw):  # noqa: F811
    import datetime

    from comms import papermail
    from comms.models import Mailing

    req, result = _mail_the_form(nw)
    with system_access("t"):
        mailing = Mailing.objects.get(pk=result["mailing_id"])
    yesterday = timezone.localdate() - datetime.timedelta(days=1)
    papermail.record_mailed(mailing, actor=nw["board"], mailed_on=yesterday)
    sent = [s for _lot, s in _asked(req) if s is not None]
    assert sent and all(timezone.localdate(s) == yesterday for s in sent)


def test_votes_stay_append_only(w):  # noqa: F811
    from core.append_only import AppendOnlyError

    req = in_review(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    with pytest.raises(AppendOnlyError):
        DecisionVote.objects.get(request=req).delete()
