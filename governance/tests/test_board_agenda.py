"""The board agenda and "Send for board approval" (D124): governing rules,
both decision paths, own matters, private items, publishing, the owners'
archive, topic requests, offline discussion and the governance calendar."""

from __future__ import annotations

import datetime
import time

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community_services
from community.rules import citation_problem, rule, validate_value
from community.tests.factories import LotFactory, make_member
from core import fresh_mfa
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from governance import agenda
from governance import services as governance
from governance.models import (
    AgendaItem,
    BoardDecisionResult,
    BoardVote,
    MeetingPublication,
    Resolution,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rules_before_0870(monkeypatch):
    """These tests walk the two-person path; the owner's starting values
    (D181 addendum) are tested in core/tests/test_approval_rules_start.py."""
    from core.tests.approval_before import before_0870

    before_0870(monkeypatch, "agenda.reply")


PRIVATE_TITLE = "Zebra collections matter for 9 Quail Court"


def _fresh(client):
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [{"method": "mfa", "type": "totp", "at": time.time()}]
    session.save()


@pytest.fixture
def board():
    lots = [LotFactory(street_address=f"{n} Alpha Way") for n in (1, 2, 3)]
    return [make_member(board=True, lots=[lot]) for lot in lots]


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory(street_address="7 Owner Lane")])


@pytest.fixture
def manager():
    return make_member(roles=["manager"])


def _rule(key, value, citation="t"):
    community_services.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


def _meeting(by, *, days=5, kind="board"):
    return governance.create_meeting(
        title="Board meeting",
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=days),
        actor=by,
    )


def _started(meeting):
    from governance.models import Meeting

    Meeting.objects.filter(pk=meeting.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )
    meeting.refresh_from_db()
    return meeting


def _budget(by):
    from ledger import services as ledger

    budget = ledger.create_budget(fiscal_year=2027, actor=by)
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=1_000_000,
        income_source="assessments",
        actor=by,
    )
    from ledger import budget_versions
    from ledger.tests.budget_helpers import propose_collecting

    propose_collecting(budget, 1_000_000, actor=by)
    budget_versions.ensure_balanced(budget, actor=by)  # 0.48.0: only a balanced one is sent
    return budget


def _item_for(source_key):
    agenda.sync_sources()
    return AgendaItem.objects.unscoped("t").get(source_key=source_key, state="proposed")


def _sign_all(decision, people, approve=True):
    for p in people:
        agenda.sign(decision, approve=approve, fresh=True, actor=p)


def _votes(item, choice="approve", overrides=None):
    eligible, _excluded = agenda.voters(item)
    votes = {p.pk: choice for p in eligible}
    votes.update(overrides or {})
    return votes


# --- Governing rules --------------------------------------------------------------------------


def test_majority_needs_a_bylaws_citation():
    assert validate_value("board.action_without_meeting", "Majority") == "majority"
    with pytest.raises(ValueError):
        validate_value("board.action_without_meeting", "two thirds")
    assert citation_problem("board.action_without_meeting", "majority", "")
    with pytest.raises(community_services.CommunityError, match="Bylaws"):
        community_services.set_rule(
            key="board.action_without_meeting", value="majority", citation="", actor=SYSTEM
        )
    _rule("board.action_without_meeting", "majority", "Bylaws §3.9")
    assert agenda.consent_rule() == ("majority", "Bylaws §3.9")


def test_defaults_unanimous_seven_days_and_open_meeting_items():
    mode, citation = agenda.consent_rule()
    assert mode == "unanimous" and "5727" in citation and "counsel" not in citation
    assert rule("board.consent_days") == 7
    assert agenda.open_meeting_kinds() == {"budget", "special_assessment"}
    with pytest.raises(ValueError):
        validate_value("board.consent_days", "31")
    assert validate_value("board.open_meeting_items", "Annual budget adoption, policy") == (
        "budget,policy"
    )
    assert validate_value("board.open_meeting_items", "none") == "none"
    _rule("board.open_meeting_items", "none")
    assert agenda.open_meeting_kinds() == set()


def test_the_rules_are_on_the_board_decisions_and_calendar_steps(client, board):
    from community import setup

    # B4 (0.104.0): Board decisions and Calendar, split out of Meetings and voting.
    keys = {s.key for s in setup.rules_for("board_decisions")} | {
        s.key for s in setup.rules_for("governance_calendar")
    }
    assert {
        "board.action_without_meeting",
        "board.consent_days",
        "board.open_meeting_items",
        "board.executive_session_topics",
        "govcal.budget_adoption_days",
    } <= keys
    client.force_login(board[0])
    page = client.get(reverse("setup_step", args=["board_decisions"])).content.decode()
    assert "How the board decides without a meeting" in page
    calendar = client.get(reverse("setup_step", args=["governance_calendar"])).content.decode()
    assert "Governance calendar" in calendar
    # Saving majority without a citation is refused on the wizard too.
    response = client.post(
        reverse("setup_step", args=["board_decisions"]),
        {"board-action_without_meeting__value": "majority", "action": "save"},
    )
    assert b"Bylaws" in response.content or response.status_code in (200, 302)
    from community.models import GoverningRule

    assert not GoverningRule.objects.filter(
        key="board.action_without_meeting", value="majority"
    ).exists()


def test_the_governing_documents_reader_sees_the_new_rules():
    docread = pytest.importorskip("community.docread")
    keys = {row["key"] for row in docread.catalogue()}
    assert "board.action_without_meeting" in keys
    assert "board.open_meeting_items" in keys


# --- Budget adoption, both paths --------------------------------------------------------------


def test_budget_by_written_consent_when_the_rule_allows_it(
    board, owner, django_capture_on_commit_callbacks, background_worker
):
    _rule("board.open_meeting_items", "none")
    budget = _budget(board[0])
    item = _item_for("budget")
    assert "Adopt the FY2027 budget" in item.title and "income $10,000" in item.motion_text
    # Owner 2026-12-15: the board reviews the budget and the amount together.
    assert "and sets the monthly assessment at" in item.motion_text
    with django_capture_on_commit_callbacks(execute=True):
        decision = agenda.send(item, path="consent", actor=board[0])
    assert decision.closes_at.date() == (timezone.now() + datetime.timedelta(days=7)).date()
    assert any("[Board]" in m.subject for m in mail.outbox)
    mail.outbox.clear()
    with background_worker():
        _sign_all(decision, board)
    item.refresh_from_db()
    budget.refresh_from_db()
    assert item.state == "recorded" and budget.status == "adopted"
    assert item.resolution is not None and item.resolution.votes_for == 3
    assert "Unanimous written consent" in item.resolution.citation
    # 0.83.0: the adopted-budget notice is drafted for the board's approval
    # (email and paper go out together once another board member approves).
    assert "owners' notice is drafted, to check and send from its page" in item.outcome_note
    from ledger import services as ledger_services

    assert ledger_services.budget_notice_status(budget, "adopted")["state"] == "waiting"
    assert not AuditEvent.objects.filter(action="budget.notice_sent").exists()
    votes = BoardVote.objects.unscoped("test").filter(decision=decision)
    assert votes.count() == 3 and all(v.fresh_check and v.how == "signed" for v in votes)


def test_budget_is_an_open_meeting_item_so_consent_is_refused(board):
    _budget(board[0])
    item = _item_for("budget")
    assert not agenda.consent_offered(item)
    with pytest.raises(agenda.AgendaError, match="meeting owners may attend"):
        agenda.send(item, path="consent", actor=board[0])


def test_budget_at_the_meeting(board, owner):
    budget = _budget(board[0])
    meeting = _meeting(board[0])
    item = _item_for("budget")
    assert agenda.send(item, path="meeting", actor=board[0]) == meeting
    item.refresh_from_db()
    assert item.state == "sent" and item.meeting == meeting
    with pytest.raises(agenda.AgendaError, match="once it has started"):
        agenda.record_meeting_votes(item, votes=_votes(item), actor=board[1])
    _started(meeting)
    item.refresh_from_db()
    agenda.record_meeting_votes(
        item, votes=_votes(item, overrides={agenda._person(board[2]).pk: "object"}), actor=board[1]
    )
    item.refresh_from_db()
    budget.refresh_from_db()
    assert item.state == "recorded" and budget.status == "adopted"
    assert item.resolution.meeting == meeting and item.resolution.votes_against == 1
    # The rule printed says how the votes are counted (#466 BUG-002).
    decision = BoardVote.objects.unscoped("t").filter(decision__item=item).first().decision
    assert "present and voting" in decision.rule_citation
    draft = agenda.minutes_draft(meeting)
    row = next(r for r in draft["public"] if r["item"].pk == item.pk)
    assert row["decision"]["resolution"]["number"] == item.resolution.number


def test_meeting_vote_needs_a_quorum(board):
    meeting = _started(_meeting(board[0]))
    item = agenda.add_item(
        title="Paint the pavilion", meeting=meeting, needs_decision=True, actor=board[0]
    )
    absent = {agenda._person(u).pk: "absent" for u in board[1:]}
    with pytest.raises(agenda.AgendaError, match="quorum"):
        agenda.record_meeting_votes(item, votes=_votes(item, overrides=absent), actor=board[0])


# --- Reserve plan -----------------------------------------------------------------------------


def _reserves(by):
    from core.models import FeatureSetting
    from ledger import reserve_plan

    FeatureSetting.objects.update_or_create(key="reserves", defaults={"enabled": True})
    reserve_plan.save_component(
        name="Pond liner",
        category="stormwater",
        replacement_cost_cents=4_500_000,
        useful_life_years=20,
        remaining_life_years=3,
        actor=by,
    )


def test_reserve_plan_majority_passes_with_one_objection(board):
    from ledger import reserve_plan

    _rule("board.action_without_meeting", "majority", "Bylaws §3.9")
    _reserves(board[0])
    item = _item_for("reserve_plan")
    decision = agenda.send(item, path="consent", actor=board[0])
    assert decision.rule == "majority"
    agenda.sign(decision, approve=False, fresh=True, actor=board[2])
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    item.refresh_from_db()
    assert item.state == "voting"
    agenda.sign(decision, approve=True, fresh=True, actor=board[1])
    item.refresh_from_db()
    assert item.state == "recorded"
    result = BoardDecisionResult.objects.get(decision=decision)
    assert (result.approvals, result.objections) == (2, 1)
    assert reserve_plan.latest_snapshot() is not None
    assert "Majority written consent" in item.resolution.citation
    # The plan no longer waits: no new item.
    agenda.sync_sources()
    assert (
        not AgendaItem.objects.unscoped("t")
        .filter(source_key="reserve_plan", state="proposed")
        .exists()
    )


def test_reserve_plan_at_the_meeting(board):
    from ledger import reserve_plan

    _reserves(board[0])
    meeting = _meeting(board[0])
    item = _item_for("reserve_plan")
    agenda.send(item, path="meeting", actor=board[0])
    _started(meeting)
    item.refresh_from_db()
    agenda.record_meeting_votes(item, votes=_votes(item), actor=board[0])
    item.refresh_from_db()
    assert item.state == "recorded" and reserve_plan.latest_snapshot() is not None


# --- Lapse and failure -----------------------------------------------------------------------


def test_unanimous_objection_lapses_and_moves_to_the_next_meeting(board):
    meeting = _meeting(board[0])
    item = agenda.add_item(
        title="Adopt a parking policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    agenda.sign(decision, approve=False, fresh=True, actor=board[1])
    item.refresh_from_db()
    assert item.state == "sent" and item.meeting == meeting
    assert "Lapsed" in item.outcome_note
    assert BoardDecisionResult.objects.get(decision=decision).outcome == "lapsed"
    assert not Resolution.objects.exists()


def test_an_earlier_consent_is_shown_without_the_counsel_reminder(client, board, monkeypatch):
    # D-NO-COUNSEL-ASIDE: records made before keep their words; pages leave the reminder out.
    old = "15 Pa.C.S. § 5727 (unanimous unless the Bylaws provide otherwise; check with counsel)"
    new = "15 Pa.C.S. § 5727, unanimous unless the Bylaws provide otherwise"
    monkeypatch.setattr(agenda, "consent_rule", lambda: ("unanimous", old))
    item = agenda.add_item(
        title="Adopt a pond policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    client.force_login(board[0])
    page = client.get(reverse("agenda_item", args=[item.pk])).content.decode()
    assert new in page and "check with counsel" not in page
    for member in board:
        agenda.sign(decision, approve=True, fresh=True, actor=member)
    resolution = Resolution.objects.get()
    assert old in resolution.citation  # the record is as it was made
    page = client.get(reverse("resolutions")).content.decode()
    assert new in page and "check with counsel" not in page
    from governance import search

    assert search.resolutions(board[0], "counsel") == []
    assert len(search.resolutions(board[0], "5727")) == 1


def test_missing_signature_at_the_deadline_lapses(board):
    item = agenda.add_item(
        title="Adopt a pool policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    assert agenda.close_due(timezone.now() + datetime.timedelta(days=8)) == 1
    item.refresh_from_db()
    assert item.state == "lapsed" and "schedule the next board meeting" in item.outcome_note
    result = BoardDecisionResult.objects.get(decision=decision)
    assert result.how == "deadline" and result.decided_by is None
    # Back on the agenda: it can be sent again.
    agenda.send(item, path="consent", actor=board[0])


def test_a_signature_needs_a_serving_member_and_no_fresh_check(board, owner):
    """D168 (owner, 2026-12-01): signing a written consent needs only the
    signed-in session; whether a fresh check was there is recorded."""
    item = agenda.add_item(
        title="Adopt a pet policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    with pytest.raises(PermissionDenied):
        agenda.sign(decision, approve=True, fresh=True, actor=owner)
    agenda.sign(decision, approve=True, fresh=False, actor=board[0])
    assert BoardVote.objects.unscoped("test").get(person__user=board[0]).fresh_check is False
    with pytest.raises(agenda.AgendaError, match="already"):
        agenda.sign(decision, approve=True, fresh=True, actor=board[0])


def test_the_sign_page_needs_no_fresh_check(client, board):
    item = agenda.add_item(
        title="Adopt a fence policy", kind="policy", needs_decision=True, actor=board[0]
    )
    agenda.send(item, path="consent", actor=board[0])
    client.force_login(board[1])
    url = reverse("agenda_sign", args=[item.pk])
    response = client.post(url, {"choice": "approve"})
    assert response.status_code == 302 and "reauthenticate" not in response["Location"]
    assert BoardVote.objects.unscoped("test").filter(how="signed", fresh_check=False).count() == 1
    assert AuditEvent.objects.filter(action="agenda.vote_signed").exists()
    # A fresh check, when there is one, is recorded on the vote.
    client.force_login(board[2])
    _fresh(client)
    client.post(url, {"choice": "approve"})
    assert BoardVote.objects.unscoped("test").filter(how="signed", fresh_check=True).count() == 1


# --- Own matters -----------------------------------------------------------------------------


def _final_notice_case(lot, by):
    from ledger import services as ledger

    ledger.post_charge(
        lot=lot, kind="other_charge", amount_cents=5000, description="x", actor=SYSTEM
    )
    case = ledger.open_case(lot=lot, actor=by)
    for step in ("send_reminder", "send_second_reminder", "send_final_notice"):
        case = ledger.COLLECTION.apply(case, step, actor=by, note="n")
    return case


def test_own_home_abstains_and_is_not_counted(board):
    from community.models import Lot

    lot = Lot.objects.unscoped("t").get(street_address="3 Alpha Way")
    case = _final_notice_case(lot, board[0])
    item = _item_for("collection_referral")
    assert item.private and item.private_locked and item.private_topic == "collections"
    assert "Alpha" not in item.title
    with pytest.raises(agenda.AgendaError, match="stays private"):
        agenda.update_item(
            item,
            title=item.title,
            description="",
            motion_text="",
            needs_decision=True,
            private=False,
            actor=board[0],
        )
    with pytest.raises(agenda.AgendaError):
        agenda.send(item, path="consent", actor=board[2])  # their own home
    decision = agenda.send(item, path="consent", actor=board[0])
    me = agenda._person(board[2])
    assert me.pk in decision.excluded and me.pk not in decision.eligible
    refused_before = AuditEvent.objects.filter(action="policy.own_matter_refused").count()
    with pytest.raises(agenda.AgendaError, match="own matter"):
        agenda.sign(decision, approve=True, fresh=True, actor=board[2])
    # Owner 2026-12-08: the refused own-home signature is audited (D65), ids only.
    refusal = AuditEvent.objects.filter(action="policy.own_matter_refused").order_by("-id")
    assert refusal.count() == refused_before + 1
    row = refusal.first()
    assert row.actor_id == board[2].pk and row.outcome == "denied"
    assert row.metadata["area"] == "agenda" and row.metadata["action"] == "sign"
    assert "Alpha" not in str(row.metadata)
    assert not BoardVote.objects.unscoped("test").filter(decision=decision, person=me).exists()
    _sign_all(decision, board[:2])
    item.refresh_from_db()
    case.refresh_from_db()
    assert item.state == "recorded" and case.state == "referred"
    result = BoardDecisionResult.objects.get(decision=decision)
    assert result.excluded == 1 and result.approvals == 2
    # A private decision gets a board-only number, no public resolution.
    assert result.resolution is None and result.executive_number.startswith("EX-")
    assert not Resolution.objects.exists()


# --- Append-only, authorization, audit ---------------------------------------------------------


def test_votes_and_results_are_append_only(board):
    item = agenda.add_item(
        title="Adopt a tree policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    _sign_all(decision, board)
    vote = BoardVote.objects.unscoped("test").first()
    with pytest.raises(AppendOnlyError):
        vote.save()
    with pytest.raises(AppendOnlyError):
        BoardVote.objects.unscoped("test").all().delete()
    with pytest.raises(AppendOnlyError):
        BoardDecisionResult.objects.all().update(approvals=0)
    with pytest.raises(PermissionError):
        item.delete()


def test_owners_and_committee_members_get_404(client, board, owner):
    from governance import services as gov

    committee = gov.create_committee(name="Landscape", actor=board[0])
    member = make_member(lots=[LotFactory(street_address="8 Owner Lane")])
    gov.appoint_committee_member(committee, person=agenda._person(member), actor=board[0])
    item = agenda.add_item(title="Something", actor=board[0])
    meeting = _meeting(board[0])
    for user in (owner, member, make_member(roles=["auditor"])):
        client.force_login(user)
        for url in (
            reverse("board_agenda"),
            reverse("agenda_item", args=[item.pk]),
            reverse("meeting_agenda", args=[meeting.pk]),
        ):
            assert client.get(url).status_code == 404, url


def test_the_manager_prepares_but_never_sends_decides_or_publishes(client, board, manager):
    item = agenda.add_item(title="Gutter contract", needs_decision=True, actor=manager)
    agenda.update_item(
        item,
        title="Gutter contract",
        description="Draft",
        motion_text="Resolved, ...",
        needs_decision=True,
        private=False,
        actor=manager,
    )
    with pytest.raises(PermissionDenied):
        agenda.send(item, path="consent", actor=manager)
    decision = agenda.send(item, path="consent", actor=board[0])
    with pytest.raises(PermissionDenied):
        agenda.sign(decision, approve=True, fresh=True, actor=manager)
    meeting = _started(_meeting(board[0]))
    other = agenda.add_item(title="On the fly", meeting=meeting, needs_decision=True, actor=manager)
    assert other.added_at_meeting
    with pytest.raises(PermissionDenied):
        agenda.record_meeting_votes(other, votes={}, actor=manager)
    with pytest.raises(PermissionDenied):
        agenda.publish(meeting, actor=manager)
    client.force_login(manager)
    assert client.get(reverse("board_agenda")).status_code == 200


def test_audit_carries_ids_and_flags_never_titles(board):
    item = agenda.add_item(
        title=PRIVATE_TITLE,
        private=True,
        private_topic="collections",
        needs_decision=True,
        kind="other",
        actor=board[0],
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    _sign_all(decision, board)
    events = AuditEvent.objects.filter(action__startswith="agenda.")
    assert {"agenda.item_added", "agenda.sent", "agenda.vote_signed", "agenda.decided"} <= set(
        events.values_list("action", flat=True)
    )
    for e in events:
        assert "Zebra" not in str(e.metadata) and "collections" not in str(e.metadata)


def test_board_emails_never_carry_a_private_title(board, django_capture_on_commit_callbacks):
    item = agenda.add_item(
        title=PRIVATE_TITLE,
        private=True,
        private_topic="collections",
        needs_decision=True,
        actor=board[0],
    )
    with django_capture_on_commit_callbacks(execute=True):
        decision = agenda.send(item, path="consent", actor=board[0])
        _sign_all(decision, board)
    assert mail.outbox
    for m in mail.outbox:
        assert "Zebra" not in m.subject + m.body


# --- Private items, publishing and the archive --------------------------------------------------


def _held_meeting_with_items(board):
    meeting = _started(_meeting(board[0]))
    public = agenda.add_item(
        title="Repave the entrance",
        meeting=meeting,
        needs_decision=True,
        tags=["maintenance"],
        actor=board[0],
    )
    private = agenda.add_item(
        title=PRIVATE_TITLE,
        meeting=meeting,
        needs_decision=True,
        private=True,
        private_topic="collections",
        actor=board[0],
    )
    agenda.record_meeting_votes(public, votes=_votes(public), actor=board[0])
    agenda.record_meeting_votes(private, votes=_votes(private), actor=board[0])
    governance.set_meeting_status(meeting, "held", actor=board[0])
    meeting.refresh_from_db()
    return meeting, public, private


def test_private_items_never_reach_owners(client, board, owner, django_capture_on_commit_callbacks):
    meeting, public, private = _held_meeting_with_items(board)
    public.refresh_from_db()
    private.refresh_from_db()
    # Public numbers have no gaps: the private decision took none.
    assert public.resolution.number.endswith("-01")
    with django_capture_on_commit_callbacks(execute=True):
        pub = agenda.publish(meeting, actor=board[0])
    assert "Zebra" not in str(pub.content) and "collections" not in str(pub.content).lower()
    assert pub.content["executive_session"] is True
    data = pub.version.file.open("rb").read()
    assert b"Zebra" not in data and b"Executive session: confidential matters" in data
    assert pub.private_document is not None
    private_pdf = pub.private_document.current_version.file.open("rb").read()
    assert b"Zebra" in private_pdf
    assert pub.sha256
    client.force_login(owner)
    for url in (
        reverse("meeting_detail", args=[meeting.pk]),
        reverse("meetings_archive"),
        reverse("meetings_archive_meeting", args=[meeting.pk]),
        reverse("archive_resolutions"),
        reverse("resolutions") + "?all=1",
        reverse("search") + "?q=collections+matter",
        reverse("documents"),
    ):
        page = client.get(url).content.decode()
        assert "Zebra" not in page and "9 Quail" not in page, url
        assert "Collections or delinquency" not in page, url
    page = client.get(reverse("meetings_archive_meeting", args=[meeting.pk])).content.decode()
    assert "Executive session: confidential matters" in page and "Repave the entrance" in page
    # Searching for the private title finds nothing (the box echoes the query).
    page = client.get(reverse("meetings_archive") + "?q=Zebra").content.decode()
    assert "Nothing published matches" in page and 'data-testid="board-hits"' not in page
    for m in mail.outbox:
        assert "Zebra" not in m.subject + m.body


def test_the_board_sees_everything_and_searches_private_items(client, board):
    meeting, _public, _private = _held_meeting_with_items(board)
    client.force_login(board[1])
    page = client.get(reverse("meeting_agenda", args=[meeting.pk]), follow=True).content.decode()
    assert "Zebra" in page and "Executive session (board only)" in page
    page = client.get(reverse("meetings_archive") + "?q=Zebra").content.decode()
    assert 'data-testid="board-hits"' in page and "Zebra" in page


def test_a_published_outcome_of_a_private_item(board, owner):
    meeting, _public, private = _held_meeting_with_items(board)
    with pytest.raises(PermissionDenied):
        agenda.set_public_outcome(private, publish=True, text="x", actor=owner)
    with pytest.raises(agenda.AgendaError):
        agenda.set_public_outcome(private, publish=True, text="", actor=board[0])
    agenda.set_public_outcome(
        private, publish=True, text="The board referred one account to counsel.", actor=board[0]
    )
    preview = agenda.publication_content(meeting)
    assert [o["text"] for o in preview["outcomes"]] == [
        "The board referred one account to counsel."
    ]
    pub = agenda.publish(meeting, actor=board[0])
    numbers = sorted(Resolution.objects.values_list("number", flat=True))
    assert numbers == [f"{timezone.localdate().year}-01", f"{timezone.localdate().year}-02"]
    texts = [r["text"] for r in pub.content["resolutions"]]
    assert "The board referred one account to counsel." in texts
    assert "Zebra" not in str(pub.content)
    # Republishing adds a version, never a second resolution.
    pub2 = agenda.publish(meeting, actor=board[0])
    assert pub2.number == 2 and Resolution.objects.count() == 2
    assert MeetingPublication.objects.filter(meeting=meeting).count() == 2


def test_publish_only_after_the_meeting_and_never_an_executive_session(board):
    meeting = _meeting(board[0])
    with pytest.raises(agenda.AgendaError, match="held"):
        agenda.publish(meeting, actor=board[0])
    executive = _meeting(board[0], kind="executive")
    with pytest.raises(agenda.AgendaError, match="board only"):
        agenda.publish(executive, actor=board[0])


def test_owner_meeting_page_shows_public_titles_and_one_generic_line(client, board, owner):
    meeting = _meeting(board[0])
    agenda.add_item(title="Pool opening date", meeting=meeting, actor=board[0])
    agenda.add_item(
        title=PRIVATE_TITLE,
        meeting=meeting,
        private=True,
        private_topic="collections",
        actor=board[0],
    )
    agenda.add_item(
        title="Second secret",
        meeting=meeting,
        private=True,
        private_topic="personnel",
        actor=board[0],
    )
    client.force_login(owner)
    page = client.get(reverse("meeting_detail", args=[meeting.pk])).content.decode()
    assert "Pool opening date" in page
    assert page.count("Executive session: confidential matters") == 1
    assert "Zebra" not in page and "Second secret" not in page and "personnel" not in page.lower()


def test_on_the_fly_items_and_the_order(board):
    meeting = _meeting(board[0])
    a = agenda.add_item(title="A", meeting=meeting, actor=board[0])
    b = agenda.add_item(title="B", meeting=meeting, actor=board[0])
    agenda.move(b, up=True, actor=board[0])
    assert [i.title for i in agenda.meeting_items(meeting)] == ["Call to order", "B", "A"]
    assert not a.added_at_meeting
    _started(meeting)
    with pytest.raises(agenda.AgendaError, match="fixed"):
        agenda.move(a, up=True, actor=board[0])
    c = agenda.add_item(title="C", meeting=meeting, actor=board[1])
    assert c.added_at_meeting


def test_packets_list_public_items_and_one_line(board):
    meeting = _meeting(board[0])
    agenda.add_item(title="Pool opening date", meeting=meeting, actor=board[0])
    agenda.add_item(
        title=PRIVATE_TITLE,
        meeting=meeting,
        private=True,
        private_topic="collections",
        actor=board[0],
    )
    owner_lines = agenda.packet_agenda_lines(meeting, board=False)
    assert owner_lines == [
        "1. Call to order",
        "2. Pool opening date",
        agenda.EXECUTIVE_LINE,
    ]
    assert any("Zebra" in line for line in agenda.packet_agenda_lines(meeting, board=True))


# --- Owners ask for a topic ---------------------------------------------------------------------


def test_owner_topic_request_accept_and_notify(
    client, board, owner, django_capture_on_commit_callbacks
):
    lot = agenda.topic_lots(owner)[0]
    req = agenda.request_topic(lot=lot, title="Speed bumps", wants_to_speak=True, actor=owner)
    item = req.agenda_item
    assert item.state == "proposed" and not item.private
    meeting = _meeting(board[0])
    with django_capture_on_commit_callbacks(execute=True):
        agenda.send(item, path="meeting", meeting=meeting, actor=board[0])
    req.refresh_from_db()
    assert req.state == "accepted"
    assert any(owner.email in m.to and "agenda" in m.subject for m in mail.outbox)
    client.force_login(owner)
    page = client.get(reverse("my_topic_requests")).content.decode()
    assert "Speed bumps" in page and "On the agenda of the board meeting" in page
    page = client.get(reverse("requests") + "?mine=1").content.decode()
    assert "Speed bumps" in page


def test_topic_limit_private_tick_and_decline(board, owner, django_capture_on_commit_callbacks):
    lot = agenda.topic_lots(owner)[0]
    private = agenda.request_topic(
        lot=lot, title="My account question", about_own_home=True, actor=owner
    )
    assert private.agenda_item.private and private.agenda_item.private_locked
    agenda.request_topic(lot=lot, title="Two", actor=owner)
    third = agenda.request_topic(lot=lot, title="Three", actor=owner)
    with pytest.raises(agenda.AgendaError, match="3 topic requests"):
        agenda.request_topic(lot=lot, title="Four", actor=owner)
    with pytest.raises(agenda.AgendaError):
        agenda.decline_topic(third, reason="", actor=board[0])
    with django_capture_on_commit_callbacks(execute=True):
        agenda.decline_topic(third, reason="Handled by the manager.", actor=board[0])
    third.refresh_from_db()
    assert third.state == "declined"
    assert any("Handled by the manager." in m.body for m in mail.outbox)
    agenda.request_topic(lot=lot, title="Four", actor=owner)  # room again


def test_topic_requests_are_the_owners_own(client, board, owner):
    other = make_member(lots=[LotFactory(street_address="9 Other Lane")])
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Mine", actor=owner)
    client.force_login(other)
    assert "Mine" not in client.get(reverse("my_topic_requests")).content.decode()
    assert client.post(reverse("topic_request_withdraw", args=[req.pk])).status_code == 404
    assert client.get(reverse("topic_request_file", args=[req.pk, 1])).status_code == 404
    with pytest.raises(agenda.AgendaError):
        agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="x", actor=other)
    tenant_like = make_member()
    with pytest.raises(PermissionDenied):
        agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="x", actor=tenant_like)


def test_discuss_offline_and_close_with_a_reply_two_members_agree(
    client, board, owner, django_capture_on_commit_callbacks
):
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Dog park", actor=owner)
    item = req.agenda_item
    agenda.start_offline(item, actor=board[0])
    req.refresh_from_db()
    assert req.state == "considering"
    agenda.add_comment(item, body="Board-only thought about cost", actor=board[1])
    from core.my_items import items_for

    mine = [(i.area, i.title) for i in items_for(board[2])]
    assert ("Board agenda", "Dog park") in mine
    assert "Dog park" not in [i.title for i in items_for(owner)]
    client.force_login(owner)
    page = client.get(reverse("my_topic_requests")).content.decode()
    assert "Being considered by the board" in page and "Board-only thought" not in page
    reply = agenda.propose_reply(
        item, text="We will add it to next year's budget review.", actor=board[0]
    )
    with pytest.raises(agenda.AgendaError, match="second board member"):
        agenda.agree_reply(reply, actor=board[0])
    with django_capture_on_commit_callbacks(execute=True):
        agenda.agree_reply(reply, actor=board[1])
    req.refresh_from_db()
    item.refresh_from_db()
    assert req.state == "answered" and item.state == "noted"
    assert any(
        "next year's budget review" in m.body and "Board-only" not in m.body for m in mail.outbox
    )
    page = client.get(reverse("my_topic_requests")).content.decode()
    assert "next year&#x27;s budget review" in page or "next year's budget review" in page
    assert "Board-only thought" not in page


def test_offline_item_can_be_sent_for_consent(board, owner):
    req = agenda.request_topic(lot=agenda.topic_lots(owner)[0], title="Bike rack", actor=owner)
    item = req.agenda_item
    agenda.start_offline(item, actor=board[0])
    decision = agenda.send(
        item, path="consent", motion_text="Resolved, a bike rack.", actor=board[0]
    )
    item.refresh_from_db()
    assert not item.offline and item.needs_decision and decision.text == "Resolved, a bike rack."


# --- The governance calendar ---------------------------------------------------------------------


def test_governance_calendar_adds_each_cycle_once(board):
    from governance import govcal
    from governance.models import GovernanceTopicCycle

    today = datetime.date(2026, 11, 29)
    # Fiscal year = calendar year by default: FY2027 starts Jan 1, adoption
    # due Dec 2, preparation due Nov 2 (past: not added).
    added = govcal.sync(today)
    assert added >= 1
    adoption = AgendaItem.objects.unscoped("t").get(source_key="govcal:budget_adoption")
    assert adoption.due_on == datetime.date(2026, 12, 2) and "FY2027" in adoption.title
    assert "5302" in adoption.description
    assert govcal.sync(today) == 0  # idempotent
    assert GovernanceTopicCycle.objects.filter(topic="budget_adoption").count() == 1
    with pytest.raises(PermissionError):
        GovernanceTopicCycle.objects.first().delete()


def test_the_board_is_reminded_once_a_year_to_check_the_countys_records(board):
    """Owner 2026-12-26: a sale nobody reported shows only there."""
    from governance import govcal

    govcal.sync(datetime.date(2027, 9, 15))
    asked = AgendaItem.objects.unscoped("t").filter(source_key="govcal:county_sales")
    assert not asked.exists()  # 45 days before October 31
    for _ in range(2):
        govcal.sync(datetime.date(2027, 9, 16))
    item = asked.get()
    assert item.due_on == datetime.date(2027, 10, 31) and "county" in item.title
    assert item.link_url == reverse("people") and not item.needs_decision
    _rule("govcal.county_sales_days", "0")
    govcal.sync(datetime.date(2028, 10, 1))
    assert asked.count() == 1


def test_governance_calendar_lead_time_and_switch_off(board):
    from governance import govcal

    _rule("govcal.budget_adoption_days", "0")
    _rule("govcal.tax_1099_days", "90")
    meeting = governance.create_meeting(
        title="December board meeting",
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=board[0],
    )
    govcal.sync(timezone.localdate())
    assert not AgendaItem.objects.unscoped("t").filter(source_key="govcal:budget_adoption").exists()
    item = AgendaItem.objects.unscoped("t").filter(source_key="govcal:tax_1099").first()
    if item is not None and item.due_on >= timezone.localtime(meeting.starts_at).date():
        assert item.meeting == meeting


def test_every_governance_topic_has_its_rule_and_guide():
    from community import pa_law
    from community.rules import REGISTRY
    from governance import govcal

    for key in govcal.TOPICS:
        assert f"govcal.{key}_days" in REGISTRY
        assert pa_law.guide(f"govcal.{key}_days") is not None


def test_pages_load_for_the_board(client, board, owner):
    _budget(board[0])
    meeting = _meeting(board[0])
    agenda.sync_sources()
    item = AgendaItem.objects.unscoped("t").filter(source_key="budget").first()
    client.force_login(board[0])
    assert client.get(reverse("board_agenda")).status_code == 200
    page = client.get(reverse("agenda_item", args=[item.pk])).content.decode()
    assert 'data-testid="send-for-approval"' in page and 'data-testid="open-meeting-only"' in page
    assert client.get(reverse("meeting_agenda", args=[meeting.pk]), follow=True).status_code == 200
    response = client.post(
        reverse("board_agenda"),
        {"title": "Board added item", "kind": "other", "description": "Notes"},
    )
    assert response.status_code == 302
    assert AgendaItem.objects.unscoped("t").filter(title="Board added item").exists()
    client.force_login(owner)
    assert client.get(reverse("meetings_archive")).status_code == 200
    assert client.get(reverse("archive_resolutions")).status_code == 200


# --- Asynchronous first (owner, D124) -----------------------------------------------------------


def test_written_consent_is_the_default_choice(client, board):
    item = agenda.add_item(title="Adopt a signs policy", kind="policy", actor=board[0])
    client.force_login(board[0])
    page = client.get(reverse("agenda_item", args=[item.pk])).content.decode()
    assert 'name="path" value="consent" checked' in page
    assert (
        'name="path" value="meeting">' in page
        or 'value="meeting" >' in page
        or ('value="meeting"' in page and 'value="meeting" checked' not in page)
    )


def test_majority_that_cannot_pass_moves_to_the_next_meeting_with_the_reason(board):
    _rule("board.action_without_meeting", "majority", "Bylaws §3.9")
    meeting = _meeting(board[0])
    item = agenda.add_item(
        title="Adopt a noise policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    agenda.sign(decision, approve=False, fresh=True, actor=board[1])
    agenda.sign(decision, approve=False, fresh=True, actor=board[2])
    item.refresh_from_db()
    assert item.meeting == meeting and item.state == "sent"
    assert (
        "can no longer approve" in item.outcome_note and "moved to the meeting" in item.outcome_note
    )
    assert BoardDecisionResult.objects.get(decision=decision).outcome == "failed"


def test_majority_short_at_the_deadline_moves_to_the_next_meeting(board):
    _rule("board.action_without_meeting", "majority", "Bylaws §3.9")
    meeting = _meeting(board[0], days=20)
    item = agenda.add_item(
        title="Adopt a lighting policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    agenda.close_due(timezone.now() + datetime.timedelta(days=8))
    item.refresh_from_db()
    assert item.meeting == meeting and "not enough approvals by the deadline" in item.outcome_note


def test_minutes_list_actions_taken_without_a_meeting(board):
    earlier = _started(_meeting(board[0]))
    governance.set_meeting_status(earlier, "held", actor=board[0])
    public = agenda.add_item(
        title="Adopt a trash policy", kind="policy", needs_decision=True, actor=board[0]
    )
    _sign_all(agenda.send(public, path="consent", actor=board[0]), board)
    private = agenda.add_item(
        title=PRIVATE_TITLE,
        private=True,
        private_topic="collections",
        needs_decision=True,
        actor=board[0],
    )
    _sign_all(agenda.send(private, path="consent", actor=board[0]), board)
    meeting = _meeting(board[0], days=1)  # consents came before it started
    governance.set_meeting_status(meeting, "held", actor=board[0])
    meeting.refresh_from_db()
    public.refresh_from_db()
    pub = agenda.publish(meeting, actor=board[0])
    rows = pub.content["without_meeting"]
    assert [r["title"] for r in rows] == ["Adopt a trash policy"]
    assert rows[0]["decision"]["resolution"]["number"] == public.resolution.number
    assert len(rows[0]["decision"]["votes"]) == 3
    assert pub.content["executive_session"] is True
    assert "Zebra" not in str(pub.content)
    data = pub.version.file.open("rb").read()
    assert (
        b"Actions taken without a meeting since the last meeting" in data and b"Zebra" not in data
    )
    # The earlier meeting's minutes do not list them.
    assert agenda.actions_without_meeting(earlier) == []


def test_a_postponed_meetings_minutes_list_consents_up_to_the_day_it_was_held(board):
    """Planned for one day and held a week later: a consent adopted between is in
    its minutes, and not again in the next meeting's."""
    from governance.models import LiveMeeting, Meeting

    item = agenda.add_item(
        title="Adopt a trash policy", kind="policy", needs_decision=True, actor=board[0]
    )
    _sign_all(agenda.send(item, path="consent", actor=board[0]), board)
    decided = BoardDecisionResult.objects.get(decision__item=item).decided_at
    held = _meeting(board[0])
    Meeting.objects.filter(pk=held.pk).update(starts_at=decided - datetime.timedelta(days=4))
    held.refresh_from_db()
    assert agenda.actions_without_meeting(held) == []
    LiveMeeting.objects.create(
        meeting=held,
        started_at=decided + datetime.timedelta(days=3),
        started_by=board[0],
        chair=board[0],
    )
    later = _meeting(board[0], days=30)
    assert agenda.actions_without_meeting(held) == [item]
    assert agenda.actions_without_meeting(later) == []


def test_the_meeting_before_a_postponed_one_is_by_the_day_held(board):
    """One planned first and held last: a consent is in one meeting's minutes only."""
    from governance.models import LiveMeeting, Meeting

    item = agenda.add_item(
        title="Adopt a trash policy", kind="policy", needs_decision=True, actor=board[0]
    )
    _sign_all(agenda.send(item, path="consent", actor=board[0]), board)
    decided = BoardDecisionResult.objects.get(decision__item=item).decided_at
    day = datetime.timedelta(days=1)
    postponed, on_time = _meeting(board[0]), _meeting(board[0], days=9)
    for meeting, planned in ((postponed, 1), (on_time, 3)):
        Meeting.objects.filter(pk=meeting.pk).update(starts_at=decided + planned * day)
        meeting.refresh_from_db()
    for meeting, held in ((on_time, 3), (postponed, 6)):
        LiveMeeting.objects.create(
            meeting=meeting, started_at=decided + held * day, started_by=board[0], chair=board[0]
        )
        # Also while the postponed one is still to be held.
        assert agenda.actions_without_meeting(on_time) == [item]
    assert agenda.actions_without_meeting(postponed) == []


def test_reminder_two_days_before_the_deadline_once(board, django_capture_on_commit_callbacks):
    item = agenda.add_item(
        title="Adopt a sign-in policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    assert agenda.send_reminders(timezone.now()) == 0  # seven days left
    mail.outbox.clear()
    soon = decision.closes_at - datetime.timedelta(days=1)
    with django_capture_on_commit_callbacks(execute=True):
        assert agenda.send_reminders(soon) == 1
    to = sorted(a for m in mail.outbox for a in m.to)
    assert to == sorted([board[1].email, board[2].email])
    # 0.60.0 (owner: emails carry enough information): a public item's
    # reminder names it, the count so far and the link; private items stay
    # unnamed (test_board_emails_never_carry_a_private_title).
    assert all("Adopt a sign-in policy" in m.subject for m in mail.outbox)
    assert all("1 approved and 0 objected" in m.body for m in mail.outbox)
    assert all(f"/board/agenda/{item.pk}/" in m.body for m in mail.outbox)
    assert agenda.send_reminders(soon) == 0
    from core.my_items import items_for

    assert ("Board agenda", "Adopt a sign-in policy") in [
        (i.area, i.title) for i in items_for(board[1])
    ]
    assert ("Board agenda", "Adopt a sign-in policy") not in [
        (i.area, i.title) for i in items_for(board[0])
    ]


def test_the_propose_hook_for_other_areas_is_idempotent(board):
    from governance import agenda_sources

    class Obj:
        pk = 4242

    source = agenda_sources.ApprovalSource(
        key="test_year_end_sweep",
        kind="reserve_plan",
        label="Sweep to reserve",
        pending=lambda: [],
        get=lambda pk: Obj(),
        title=lambda o: "Sweep the surplus to reserve",
        motion=lambda o: "Resolved, that the board sweeps $1.00 to reserve.",
        url=lambda o: "/",
        on_adopted=lambda o, r, a, q: "Swept",
    )
    agenda_sources.register(source)
    try:
        first = agenda.propose("test_year_end_sweep", Obj(), actor=board[0])
        assert agenda.propose("test_year_end_sweep", Obj(), actor=board[0]) == first
        decision = agenda.send(first, path="consent", actor=board[0])
        _sign_all(decision, board)
        first.refresh_from_db()
        assert first.state == "recorded" and first.outcome_note == "Swept"
        assert first.resolution is not None
    finally:
        agenda_sources.SOURCES.pop("test_year_end_sweep", None)


def test_a_topic_adopted_by_written_consent_is_answered_and_frees_the_limit(board, owner):
    """0.91.0 walk fix: the owner's request no longer shows "Being
    considered" once the board adopts it, nor counts toward the three."""
    from governance.models import TopicRequestState

    lot = agenda.topic_lots(owner)[0]
    req = agenda.request_topic(lot=lot, title="Fictional bench by the pond", actor=owner)
    agenda.request_topic(lot=lot, title="Two", actor=owner)
    agenda.request_topic(lot=lot, title="Three", actor=owner)
    decision = agenda.send(
        req.agenda_item, path="consent", motion_text="Install a bench (test).", actor=board[0]
    )
    req.refresh_from_db()
    assert req.state == TopicRequestState.CONSIDERING
    _sign_all(decision, board)
    req.refresh_from_db()
    assert req.state == TopicRequestState.ANSWERED
    assert req.board_reply.startswith("The board adopted this on")
    agenda.request_topic(lot=lot, title="Four", actor=owner)  # room again


@pytest.mark.django_db
def test_two_syncs_at_once_take_turns(monkeypatch):
    """0.110 walk: the Board agenda opened on two screens at once added the same waiting record
    twice and the second page failed with a server error. The sync holds one lock for its whole
    run, so the second waits and finds the first one's item."""
    taken = []
    real = agenda.lock

    def spy(model, *keys, **kw):
        from django.db import connection

        taken.append((model, keys, connection.in_atomic_block))
        return real(model, *keys, **kw)

    monkeypatch.setattr(agenda, "lock", spy)
    agenda.sync_sources()
    assert taken == [(AgendaItem, ("sync_sources",), True)]


def test_a_buyer_does_not_see_the_sellers_topic_requests(client, owner):
    """CodeRabbit sweep (templates-5): My topic requests lists only what this
    household asked since it took the home, never the seller's requests."""
    from community.models import Person
    from community.tests.factories import days_ago
    from core.scoping import system_access

    lot = agenda.topic_lots(owner)[0]
    agenda.request_topic(lot=lot, title="Seller private question", about_own_home=True, actor=owner)
    buyer = make_member()
    with system_access("test"):
        buyer_person = Person.objects.get(user=buyer)
    community_services.transfer_lot(
        lot=lot, new_owners=[buyer_person], transfer_date=days_ago(0), actor=SYSTEM
    )
    assert list(agenda.my_topic_requests(buyer)) == []
    agenda.request_topic(lot=lot, title="Buyer question", actor=buyer)
    assert [r.title for r in agenda.my_topic_requests(buyer)] == ["Buyer question"]
    client.force_login(buyer)
    page = client.get(reverse("my_topic_requests")).content.decode()
    assert "Buyer question" in page and "Seller private question" not in page


def test_the_sellers_open_topics_do_not_use_up_the_buyers_limit(owner):
    """0.157.0 review: the buyer can't see them, so they never count."""
    from community.models import Person
    from community.tests.factories import days_ago
    from core.scoping import system_access

    lot = agenda.topic_lots(owner)[0]
    for n in range(agenda.MAX_OPEN_TOPIC_REQUESTS):
        agenda.request_topic(lot=lot, title=f"Seller question {n}", actor=owner)
    buyer = make_member()
    with system_access("test"):
        buyer_person = Person.objects.get(user=buyer)
    community_services.transfer_lot(
        lot=lot, new_owners=[buyer_person], transfer_date=days_ago(0), actor=SYSTEM
    )
    for n in range(agenda.MAX_OPEN_TOPIC_REQUESTS):
        agenda.request_topic(lot=lot, title=f"Buyer question {n}", actor=buyer)
    with pytest.raises(agenda.AgendaError, match="already has"):
        agenda.request_topic(lot=lot, title="One too many", actor=buyer)


def test_a_topic_withdrawn_meanwhile_stays_withdrawn(board, owner, monkeypatch):
    """#507: the request was read before the owner withdrew it."""
    from governance.models import TopicRequest, TopicRequestState

    lot = agenda.topic_lots(owner)[0]
    req = agenda.request_topic(lot=lot, title="Fictional bench by the pond", actor=owner)
    TopicRequest.objects.unscoped("test").filter(pk=req.pk).update(
        state=TopicRequestState.WITHDRAWN
    )
    told = []
    monkeypatch.setattr(agenda, "topic_request_for_item", lambda item: req)  # read before
    monkeypatch.setattr(agenda, "_tell_requester_accepted", lambda *a: told.append(a))
    agenda._topic_follows(req.agenda_item, board[0], considering=True)
    agenda._topic_follows(req.agenda_item, board[0], meeting=object())
    agenda._topic_adopted(req.agenda_item, board[0], "")
    stored = TopicRequest.objects.unscoped("test").get(pk=req.pk)
    assert stored.state == TopicRequestState.WITHDRAWN and told == []


def test_a_consent_decided_before_the_reminder_goes_is_not_asked_for(
    board, django_capture_on_commit_callbacks
):
    """D-STILL-NEEDED."""
    item = agenda.add_item(
        title="Adopt a sign-in policy", kind="policy", needs_decision=True, actor=board[0]
    )
    decision = agenda.send(item, path="consent", actor=board[0])
    soon = decision.closes_at - datetime.timedelta(days=1)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        assert agenda.send_reminders(soon) == 1
        assert agenda.reminder_needed([decision.pk])
        _sign_all(decision, board)
    assert not any("reminder" in m.subject for m in mail.outbox)
    assert not agenda.reminder_needed([decision.pk])
