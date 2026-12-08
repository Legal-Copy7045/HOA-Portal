"""Board meetings and board work, walked as every persona (B084 area governance, part B):
the board agenda and Send for board approval (D124), the guided meeting (0.71.0,
D-LIVE), the meeting workspace (0.69.0), the one Voting page and the meeting hub
(governance streamline), and the 0.68.0 board actions (decision panel, renewals set
aside, decisions waiting)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

B_NOT_BOARD = [
    "sole_owner",
    "joint_a",
    "committee_chair",
    "arc_reviewer",
    "tenant",
    "former_owner",
    "auditor",
    "phone_only",
]
B_PRIVATE = "Zebra collections matter (persona)"
B_PUBLIC = "Repave the pool deck (persona)"


def _b_refused(response) -> bool:
    return response.status_code in (403, 404)


def _b_meeting(world, *, kind="board", days=5, title="Board meeting (persona)", started=False):
    from core.scoping import system_access
    from governance import services as governance
    from governance.models import Meeting

    m = governance.create_meeting(
        title=title,
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=days),
        actor=world.user("president"),
    )
    if started:
        with system_access("persona: meeting started"):
            Meeting.objects.filter(pk=m.pk).update(
                starts_at=timezone.now() - datetime.timedelta(minutes=5)
            )
        m.refresh_from_db()
    return m


def _b_subject_lot(item, lot):
    from core.scoping import system_access
    from governance.models import AgendaItem

    with system_access("persona: the item is about a home"):
        AgendaItem.objects.filter(pk=item.pk).update(subject_lot=lot)
    item.refresh_from_db()
    return item


# --- Board agenda: Send for board approval (D124) ---------------------------------------------


def _b_policy(world, who="president", title="Adopt a parking policy (persona)"):
    from governance import agenda

    return agenda.add_item(title=title, kind="policy", needs_decision=True, actor=world.user(who))


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_a_board_member_sends_for_written_consent_and_every_member_signs(
    world, as_, effects, who
):
    from core.scoping import system_access
    from governance import agenda
    from governance.models import BoardDecisionResult, BoardVote

    item = _b_policy(world, who)
    decision = agenda.send(item, path="consent", actor=world.user(who))
    assert effects.audit("agenda.sent")[-1].actor_id == world.user(who).pk
    # Every board member is asked by email; nobody else is.
    asked = {k for k in P.BOARD if effects.emailed(k)}
    assert asked == set(P.BOARD), asked
    assert not effects.emailed("manager") and not effects.emailed("sole_owner")
    for member in P.BOARD:
        response = as_(member).post(reverse("agenda_sign", args=[item.pk]), {"choice": "approve"})
        assert response.status_code == 302, member
    item.refresh_from_db()
    assert item.state == "recorded"
    with system_access("persona: board votes"):
        assert BoardVote.objects.filter(decision=decision, how="signed").count() == 4
        result = BoardDecisionResult.objects.get(decision=decision)
    assert (result.outcome, result.approvals) == ("adopted", 4)
    assert item.resolution is not None and item.resolution.number
    assert len(effects.audit("agenda.vote_signed")) == 4
    assert effects.audit("agenda.decided")


@pytest.mark.scenario("board.agenda", persona="director")
def test_b_one_objection_lapses_a_unanimous_consent_to_the_next_meeting(world, as_):
    from governance import agenda

    meeting = _b_meeting(world)
    item = _b_policy(world)
    decision = agenda.send(item, path="consent", actor=world.user("president"))
    agenda.sign(decision, approve=True, actor=world.user("president"))
    as_("director").post(reverse("agenda_sign", args=[item.pk]), {"choice": "object"})
    item.refresh_from_db()
    assert item.state == "sent" and item.meeting_id == meeting.pk
    assert "Lapsed" in item.outcome_note


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_the_manager_prepares_but_never_sends_signs_or_publishes(world, as_):
    from django.core.exceptions import PermissionDenied

    from governance import agenda

    manager = world.user("manager")
    item = agenda.add_item(title="Gutter contract (persona)", needs_decision=True, actor=manager)
    with pytest.raises(PermissionDenied):
        agenda.send(item, path="consent", actor=manager)
    decision = agenda.send(item, path="consent", actor=world.user("secretary"))
    with pytest.raises(PermissionDenied):
        agenda.sign(decision, approve=True, actor=manager)
    meeting = _b_meeting(world, started=True)
    with pytest.raises(PermissionDenied):
        agenda.publish(meeting, actor=manager)
    assert as_("manager").get(reverse("board_agenda")).status_code == 200


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", [*B_NOT_BOARD, "sysadmin"])
def test_b_the_board_agenda_is_closed_to_everyone_but_the_board_and_manager(world, as_, who):
    from django.core.exceptions import PermissionDenied

    from governance import agenda

    item = _b_policy(world)
    decision = agenda.send(item, path="consent", actor=world.user("president"))
    for url in (reverse("board_agenda"), reverse("agenda_item", args=[item.pk])):
        assert _b_refused(as_(who).get(url)), f"{who}: {url}"
    assert _b_refused(as_(who).post(reverse("agenda_sign", args=[item.pk]), {"choice": "approve"}))
    with pytest.raises((PermissionDenied, agenda.AgendaError)):
        agenda.sign(decision, approve=True, actor=world.user(who))


@pytest.mark.scenario("board.agenda", persona="treasurer")
def test_b_a_board_member_abstains_on_their_own_home_and_is_not_counted(world, effects):
    """D65: an item about the treasurer's own home: they cannot send it or
    sign it; the others decide without them."""
    from core.scoping import system_access
    from governance import agenda
    from governance.models import BoardDecisionResult

    item = _b_subject_lot(_b_policy(world), world["treasurer"].lot)
    with pytest.raises(agenda.AgendaError):
        agenda.send(item, path="consent", actor=world.user("treasurer"))
    decision = agenda.send(item, path="consent", actor=world.user("president"))
    me = agenda._person(world.user("treasurer"))
    assert me.pk in decision.excluded and me.pk not in decision.eligible
    with pytest.raises(agenda.AgendaError, match="own matter"):
        agenda.sign(decision, approve=True, actor=world.user("treasurer"))
    for k in ("president", "secretary", "director"):
        agenda.sign(decision, approve=True, actor=world.user(k))
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision=decision)
    assert (result.approvals, result.excluded) == (3, 1)


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_board_votes_and_results_are_append_only(world):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance import agenda
    from governance.models import BoardDecisionResult, BoardVote

    item = _b_policy(world)
    decision = agenda.send(item, path="consent", actor=world.user("secretary"))
    for k in P.BOARD:
        agenda.sign(decision, approve=True, actor=world.user(k))
    with system_access("persona: append-only"):
        vote = BoardVote.objects.filter(decision=decision).first()
        with pytest.raises(AppendOnlyError):
            vote.save()
        with pytest.raises(AppendOnlyError):
            BoardVote.objects.filter(decision=decision).delete()
        with pytest.raises(AppendOnlyError):
            BoardDecisionResult.objects.filter(decision=decision).update(approvals=0)


def _b_held_with_private(world):
    from governance import agenda
    from governance import services as governance

    president = world.user("president")
    meeting = _b_meeting(world, started=True)
    public = agenda.add_item(title=B_PUBLIC, meeting=meeting, needs_decision=True, actor=president)
    private = agenda.add_item(
        title=B_PRIVATE,
        meeting=meeting,
        needs_decision=True,
        private=True,
        private_topic="collections",
        actor=president,
    )
    for item in (public, private):
        eligible, _ = agenda.voters(item)
        agenda.record_meeting_votes(
            item, votes={p.pk: "approve" for p in eligible}, actor=president
        )
    governance.set_meeting_status(meeting, "held", actor=president)
    meeting.refresh_from_db()
    return meeting


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_b", "tenant", "committee_chair", "phone_only"]
)
def test_b_a_published_meeting_shows_owners_one_generic_line_never_the_private_item(
    world, as_, effects, who
):
    from governance import agenda

    meeting = _b_held_with_private(world)
    pub = agenda.publish(meeting, actor=world.user("president"))
    assert pub.content["executive_session"] is True and pub.sha256
    assert b"Zebra" not in pub.version.file.open("rb").read()
    for url in (
        reverse("meeting_detail", args=[meeting.pk]),
        reverse("meetings_archive_meeting", args=[meeting.pk]),
        reverse("archive_resolutions"),
        reverse("search") + "?q=collections+matter",
    ):
        response = as_(who).get(url)
        assert response.status_code == 200, f"{who}: {url}"
        assert "Zebra" not in response.content.decode(), f"{who}: {url}"
    # Searching the archive for the private title finds nothing (the box echoes the query).
    page = as_(who).get(reverse("meetings_archive") + "?q=Zebra").content.decode()
    assert "Nothing published matches" in page and 'data-testid="board-hits"' not in page
    page = as_(who).get(reverse("meetings_archive_meeting", args=[meeting.pk])).content.decode()
    assert "Executive session: confidential matters" in page and B_PUBLIC in page
    for m in effects.emails:
        assert "Zebra" not in m.subject + m.body


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_the_board_sees_the_private_item_and_its_board_only_pdf(world, as_):
    from governance import agenda

    meeting = _b_held_with_private(world)
    pub = agenda.publish(meeting, actor=world.user("secretary"))
    assert b"Zebra" in pub.private_document.current_version.file.open("rb").read()
    page = as_("secretary").get(reverse("meetings_archive") + "?q=Zebra").content.decode()
    assert 'data-testid="board-hits"' in page and "Zebra" in page


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", ["sole_owner", "joint_b", "two_lots", "buyer"])
def test_b_an_owner_asks_for_a_topic_and_is_told_when_it_is_on_the_agenda(world, as_, effects, who):
    from governance import agenda

    lot = agenda.topic_lots(world.user(who))[0]
    req = agenda.request_topic(
        lot=lot, title="Speed bumps (persona)", wants_to_speak=True, actor=world.user(who)
    )
    meeting = _b_meeting(world)
    effects.mark()
    agenda.send(req.agenda_item, path="meeting", meeting=meeting, actor=world.user("president"))
    req.refresh_from_db()
    assert req.state == "accepted"
    told = effects.emailed(who)
    assert told and "agenda" in told[-1].subject.lower(), who
    page = as_(who).get(reverse("my_topic_requests")).content.decode()
    assert "Speed bumps (persona)" in page and "On the agenda of the board meeting" in page


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", ["joint_a", "tenant", "view_only", "former_owner", "manager"])
def test_b_a_topic_request_is_the_owners_own(world, as_, who):
    from django.core.exceptions import PermissionDenied

    from governance import agenda

    owner_lot = agenda.topic_lots(world.user("sole_owner"))[0]
    req = agenda.request_topic(
        lot=owner_lot, title="Mine (persona)", actor=world.user("sole_owner")
    )
    assert "Mine (persona)" not in as_(who).get(reverse("my_topic_requests")).content.decode()
    assert as_(who).post(reverse("topic_request_withdraw", args=[req.pk])).status_code == 404
    with pytest.raises((PermissionDenied, agenda.AgendaError)):
        agenda.request_topic(lot=owner_lot, title="Not mine", actor=world.user(who))


@pytest.mark.scenario("board.agenda", persona="director")
def test_b_an_offline_reply_needs_a_second_board_member_and_reaches_the_owner(world, as_, effects):
    from governance import agenda

    req = agenda.request_topic(
        lot=world["sole_owner"].lot, title="Dog park (persona)", actor=world.user("sole_owner")
    )
    item = req.agenda_item
    agenda.start_offline(item, actor=world.user("president"))
    agenda.add_comment(item, body="Board-only thought about cost", actor=world.user("director"))
    reply = agenda.propose_reply(
        item, text="We will price it in spring.", actor=world.user("president")
    )
    with pytest.raises(agenda.AgendaError, match="second board member"):
        agenda.agree_reply(reply, actor=world.user("president"))
    effects.mark()
    agenda.agree_reply(reply, actor=world.user("director"))
    req.refresh_from_db()
    assert req.state == "answered"
    told = effects.emailed("sole_owner")
    assert told and "price it in spring" in told[-1].body
    assert "Board-only" not in told[-1].body
    page = as_("sole_owner").get(reverse("my_topic_requests")).content.decode()
    assert "Board-only thought" not in page


# --- Guided meeting (0.71.0, D-LIVE) ------------------------------------------------------------


def _b_live(client, m, action, **data):
    return client.post(reverse("meeting_live_action", args=[m.pk, action]), data)


def _b_item(world, m, *, title=B_PUBLIC, lot=None, private=False):
    from governance import agenda

    item = agenda.add_item(
        title=title,
        kind="other",
        meeting=m,
        needs_decision=True,
        motion_text=f"Moved: {title}.",
        private=private,
        private_topic="collections" if private else "",
        actor=world.user("president"),
    )
    return _b_subject_lot(item, lot) if lot is not None else item


def _b_started(world, as_, chair="president", present=P.BOARD, kind="board"):
    m = _b_meeting(world, started=True, kind=kind)
    assert _b_live(as_(chair), m, "start").status_code == 302
    for k in present:
        _b_live(as_(k), m, "check_in")
    return m


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_a_guided_meeting_from_start_to_an_adopted_resolution(world, as_, effects, who):
    """Each board member chairs once: start, everyone checks in on their own
    device (the sign-in's second factor is fresh), item, amend, open, vote,
    a change before the close, close, end; draft minutes carry it all."""
    from core.scoping import system_access
    from governance import agenda, live_meeting
    from governance.models import BoardDecisionResult, BoardVote, MeetingCheckIn

    m = _b_started(world, as_, chair=who)
    item = _b_item(world, m)
    with system_access("persona: check-ins"):
        assert MeetingCheckIn.objects.filter(meeting=m, how="device").count() == 4
    assert live_meeting.quorum(m)["met"] is True
    _b_live(as_(who), m, "item", item=item.pk)
    _b_live(as_(who), m, "amend", motion="Moved: repave for up to $9,000.")
    _b_live(as_(who), m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision.text == "Moved: repave for up to $9,000."
    for k in P.BOARD:
        _b_live(as_(k), m, "cast", choice="approve", decision=decision.pk)
    other = next(k for k in P.BOARD if k != who)
    _b_live(as_(other), m, "cast", choice="object", decision=decision.pk)
    _b_live(as_(who), m, "close_vote")
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision=decision)
        hows = set(BoardVote.objects.filter(decision=decision).values_list("how", flat=True))
    assert (result.outcome, result.approvals, result.objections) == ("adopted", 3, 1)
    assert result.resolution_id and hows == {"own"}
    cast = effects.audit("meeting.vote_cast")
    assert len(cast) == 5 and all(e.metadata["under_checkin"] for e in cast)
    _b_live(as_(who), m, "end")
    m.refresh_from_db()
    assert m.status == "held"
    draft = agenda.minutes_draft(m)
    assert all(a["present"] for a in draft["attendance"])
    assert draft["public"][0]["decision"]["approvals"] == 3


@pytest.mark.scenario("board.guided_meeting", persona="secretary")
def test_b_check_in_needs_a_fresh_second_factor(world, as_):
    from core import fresh_mfa
    from core.scoping import system_access
    from governance.models import MeetingCheckIn

    m = _b_started(world, as_, present=())
    client = as_("secretary")
    session = client.session
    session[fresh_mfa.SESSION_KEY] = []  # the sign-in's check is no longer recent
    session.save()
    response = _b_live(client, m, "check_in")
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    with system_access("persona: check-ins"):
        assert not MeetingCheckIn.objects.filter(person=world["secretary"].person).exists()


@pytest.mark.scenario("board.guided_meeting", persona="director")
def test_b_a_member_is_recused_on_their_own_home_and_cannot_chair_it(world, as_):
    from core.scoping import system_access
    from governance import live_meeting
    from governance.models import LiveBallot

    m = _b_started(world, as_, chair="director")
    item = _b_item(world, m, lot=world["director"].lot)
    _b_live(as_("director"), m, "item", item=item.pk)
    _b_live(as_("director"), m, "open_vote")
    assert live_meeting.open_decision(m) is None  # not on their own matter
    _b_live(as_("president"), m, "take_chair")
    _b_live(as_("president"), m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision.excluded == [world["director"].person.pk]
    page = as_("director").get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "You&#x27;re recused" in page or "You're recused" in page
    _b_live(as_("director"), m, "cast", choice="approve", decision=decision.pk)
    with system_access("persona: ballots"):
        assert not LiveBallot.objects.filter(person=world["director"].person).exists()


@pytest.mark.scenario("board.guided_meeting", persona="manager")
def test_b_the_manager_reads_the_live_meeting_and_never_votes(world, as_):
    from governance import live_meeting

    m = _b_started(world, as_)
    item = _b_item(world, m)
    _b_live(as_("president"), m, "item", item=item.pk)
    _b_live(as_("president"), m, "open_vote")
    decision = live_meeting.open_decision(m)
    mgr = as_("manager")
    assert mgr.get(reverse("meeting_live", args=[m.pk])).status_code == 200
    assert mgr.get(reverse("meeting_present", args=[m.pk])).status_code == 200
    for action, data in (
        ("check_in", {}),
        ("cast", {"choice": "approve", "decision": decision.pk}),
        ("close_vote", {}),
        ("end", {}),
    ):
        assert _b_live(mgr, m, action, **data).status_code == 403, action
    assert live_meeting.live_of(m).ended_at is None


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", [*B_NOT_BOARD, "sysadmin"])
def test_b_owners_watch_now_discussing_and_never_open_the_board_pages(world, as_, who):
    from governance import live_meeting

    m = _b_started(world, as_)
    _b_item(world, m, title=B_PRIVATE, private=True)
    public = _b_item(world, m)
    _b_live(as_("president"), m, "item", item=public.pk)
    c = as_(who)
    assert c.get(reverse("meeting_live", args=[m.pk])).status_code == 404
    assert c.get(reverse("meeting_present", args=[m.pk])).status_code == 404
    assert _b_live(c, m, "check_in").status_code == 404
    assert _b_live(c, m, "end").status_code == 404
    assert live_meeting.live_of(m).ended_at is None
    watch = c.get(reverse("meeting_live_status", args=[m.pk]))
    if watch.status_code == 200:
        text = watch.content.decode()
        assert f"Now discussing: item 1: {B_PUBLIC}" in text and "Zebra" not in text
    else:
        assert who in ("former_owner", "sysadmin", "auditor"), (who, watch.status_code)


@pytest.mark.scenario("board.guided_meeting", persona="treasurer")
def test_b_a_phone_vote_is_confirmed_or_disputed_only_by_its_member(world, as_):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance import live_meeting
    from governance.models import BoardVote, PhoneVoteAnswer

    m = _b_started(world, as_, present=("president", "secretary", "director"))
    item = _b_item(world, m)
    president = as_("president")
    _b_live(president, m, "phone_present", person=world["treasurer"].person.pk)
    _b_live(president, m, "item", item=item.pk)
    _b_live(president, m, "open_vote")
    decision = live_meeting.open_decision(m)
    _b_live(president, m, "cast", choice="approve", decision=decision.pk)
    _b_live(
        president,
        m,
        "phone_vote",
        person=world["treasurer"].person.pk,
        choice="approve",
        decision=decision.pk,
    )
    _b_live(president, m, "close_vote")
    with system_access("persona: phone vote"):
        vote = BoardVote.objects.get(decision=decision, person=world["treasurer"].person)
    assert (vote.how, vote.recorded_by_id) == ("recorded", world.user("president").pk)
    with pytest.raises(live_meeting.LiveMeetingError):
        live_meeting.answer_phone_vote(vote.pk, confirmed=True, actor=world.user("secretary"))
    page = as_("treasurer").get(reverse("phone_votes")).content.decode()
    assert "Confirm the votes the chair recorded for you" in page
    as_("treasurer").post(reverse("phone_votes"), {"action": "confirm", "vote": vote.pk})
    with system_access("persona: answer"):
        answer = PhoneVoteAnswer.objects.get(vote=vote)
    assert answer.confirmed
    with pytest.raises(AppendOnlyError):
        answer.save()


# --- Meeting workspace (0.69.0) -----------------------------------------------------------------


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_b_the_board_and_manager_run_the_meeting_from_its_workspace(world, as_, effects, who):
    """The workspace's five steps; the notice is drafted from it (0.83.0: the
    manager or a board member drafts, a board member other than the drafter
    approves on the notice's page, then email and paper go out together)."""
    from comms import owner_comms
    from governance import services as governance

    m = _b_meeting(world, days=20)
    url = reverse("meeting_detail", args=[m.pk])
    html = as_(who).get(url + "?step=next").content.decode()
    assert 'data-testid="meeting-steps"' in html, who
    for key in ("notice", "agenda", "packet", "meeting", "minutes"):
        assert f'id="ws-{key}"' in html, key
    response = as_(who).post(reverse("meeting_action", args=[m.pk, "notice"]))
    comm = governance.notice_status(m)["communication"]
    assert response.status_code == 302
    assert response["Location"] == reverse("owner_communication", args=[comm.pk])
    m.refresh_from_db()
    assert m.notice_sent_at is None and not effects.emails  # drafted: nothing sent yet
    # The drafter never approves their own draft.
    as_(who).post(reverse("owner_communication_approve", args=[comm.pk]))
    assert owner_comms.status(comm).state == owner_comms.WAITING
    approver = "secretary" if who != "secretary" else "treasurer"
    response = as_(approver).post(reverse("owner_communication_approve", args=[comm.pk]))
    assert response.status_code == 302
    assert owner_comms.status(comm).state == owner_comms.SENT
    owner_comms.deliver_now(comm)
    m.refresh_from_db()
    assert m.notice_sent_at is not None
    told = effects.emailed("sole_owner")
    assert told and told[-1].body.startswith(comm.body)
    assert not effects.emailed("paper_owner")
    assert effects.letters_for("paper_owner"), "the paper owner gets the notice by post"
    assert effects.audit("meeting.noticed")
    response = as_(who).post(reverse("meeting_packet", args=[m.pk]), {"variant": "board"})
    assert response.status_code == 302 and "step=packet" in response["Location"]


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "tenant", "committee_member", "buyer"])
def test_b_owners_keep_the_public_meeting_page_never_the_workspace(world, as_, who):
    from governance import agenda

    m = _b_meeting(world, days=20)
    agenda.add_item(title="Pond repairs (persona)", meeting=m, actor=world.user("president"))
    agenda.add_item(
        title=B_PRIVATE,
        meeting=m,
        private=True,
        private_topic="legal",
        actor=world.user("president"),
    )
    for query in ("", "?step=agenda", "?step=minutes"):
        response = as_(who).get(reverse("meeting_detail", args=[m.pk]) + query)
        assert response.status_code == 200, (who, query)
        html = response.content.decode()
        assert 'data-testid="meeting-steps"' not in html
        assert "Pond repairs (persona)" in html and agenda.EXECUTIVE_LINE in html
        assert "Zebra" not in html and "Build packet" not in html
    assert _b_refused(as_(who).post(reverse("meeting_action", args=[m.pk, "notice"])))
    assert _b_refused(as_(who).get(reverse("meeting_agenda", args=[m.pk])))
    m.refresh_from_db()
    assert m.notice_sent_at is None


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "committee_chair", "phone_only"])
def test_b_an_executive_session_is_board_only(world, as_, who):
    m = _b_meeting(world, kind="executive", days=20)
    for query in ("", "?step=agenda"):
        assert _b_refused(as_(who).get(reverse("meeting_detail", args=[m.pk]) + query))
    html = as_("president").get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "Not for executive sessions" in html


@pytest.mark.scenario("board.meeting_workspace", persona="auditor")
def test_b_the_auditor_reads_an_executive_session_and_acts_on_nothing(world, as_):
    """The auditor reads board records (document.view_board) but runs no step."""
    m = _b_meeting(world, kind="executive", days=20)
    assert as_("auditor").get(reverse("meeting_detail", args=[m.pk])).status_code == 200
    for action in ("notice", "held", "minutes"):
        response = as_("auditor").post(reverse("meeting_action", args=[m.pk, action]))
        assert response.status_code == 403, action
    m.refresh_from_db()
    assert m.status != "held"


@pytest.mark.scenario("board.meeting_workspace", persona="secretary")
def test_b_the_board_sees_the_owners_page_on_request(world, as_):
    from governance import agenda

    m = _b_meeting(world, days=20)
    agenda.add_item(
        title=B_PRIVATE,
        meeting=m,
        private=True,
        private_topic="legal",
        actor=world.user("secretary"),
    )
    html = as_("secretary").get(reverse("meeting_detail", args=[m.pk]) + "?view=owner")
    text = html.content.decode()
    assert 'data-testid="meeting-steps"' not in text and "Zebra" not in text
    assert 'data-testid="workspace-link"' in text


# --- One Voting page and the meeting hub (governance streamline) -------------------------------


def _b_annual(world):
    return _b_meeting(world, kind="annual", days=20, title="Annual owners' meeting (persona)")


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_the_board_creates_a_formal_vote_for_an_owners_meeting_from_voting(world, as_, who):
    from core.scoping import system_access
    from governance.models import Vote

    annual = _b_annual(world)
    html = as_(who).get(reverse("voting_manage")).content.decode()
    assert "New vote" in html
    now = timezone.localtime()
    response = as_(who).post(
        reverse("votes"),
        {
            "title": f"Repave the loop ({who})",
            "options": "Yes\nNo",
            "kind": "formal",
            "meeting": annual.pk,
            "opens_at": now.strftime("%Y-%m-%dT%H:%M"),
            "closes_at": (now + datetime.timedelta(days=8)).strftime("%Y-%m-%dT%H:%M"),
        },
    )
    assert response.status_code == 302, response.content.decode()[:500]
    with system_access("persona: votes"):
        vote = Vote.objects.get(title=f"Repave the loop ({who})")
    assert vote.kind == "formal" and vote.meeting_id == annual.pk


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_a", "tenant", "manager", "auditor", "arc_reviewer", "sysadmin"]
)
def test_b_only_the_board_creates_votes_elections_and_surveys(world, as_, who):
    from core.scoping import system_access
    from governance.models import Election, Vote

    c = as_(who)
    assert _b_refused(c.post(reverse("votes"), {"title": "X (persona)", "options": "A\nB"}))
    assert _b_refused(c.post(reverse("elections"), {"title": "X (persona)", "seats": 1}))
    assert _b_refused(c.post(reverse("surveys"), {"title": "X (persona)"}))
    with system_access("persona: none"):
        assert not Vote.objects.filter(title="X (persona)").exists()
        assert not Election.objects.filter(title="X (persona)").exists()


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["sole_owner", "joint_b", "two_lots", "paper_owner", "phone_only"])
def test_b_owners_give_a_proxy_from_voting_for_a_coming_owners_meeting(world, as_, who):
    from governance import elections

    annual = _b_annual(world)
    _b_meeting(world, title="Board meeting (persona)")
    html = as_(who).get(reverse("voting")).content.decode()
    assert f"{reverse('meeting_detail', args=[annual.pk])}#proxy" in html
    elections.grant_proxy(
        annual,
        lot=world[who].lot,
        holder=elections._person(world.user("secretary")),
        actor=world.user(who),
    )
    assert "Change your proxy for Annual owners" in as_(who).get(reverse("voting")).content.decode()


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["tenant", "manager", "auditor"])
def test_b_people_without_a_vote_get_no_proxy_link(world, as_, who):
    _b_annual(world)
    response = as_(who).get(reverse("voting"))
    assert response.status_code in (200, 302, 403)
    assert b"#proxy" not in response.content


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "committee_chair"])
def test_b_owners_never_see_written_consents(world, as_, who):
    assert _b_refused(as_(who).get(reverse("consents")))
    html = as_(who).get(reverse("resolutions")).content.decode()
    assert "Written consents" not in html


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["secretary", "manager"])
def test_b_minutes_are_uploaded_from_the_meeting_page_and_owners_read_them(world, as_, who):
    from core.scoping import system_access
    from documents.models import Document
    from documents.tests.helpers import pdf
    from governance import services as governance

    m = _b_meeting(world, title="Board meeting (persona)")
    governance.set_meeting_status(m, "held", actor=world.user("president"))
    url = reverse("meeting_action", args=[m.pk, "minutes"])
    assert as_("sole_owner").post(url, {"how": "upload", "file": pdf()}).status_code == 403
    assert as_(who).post(url, {"how": "upload", "file": pdf()}).status_code == 302
    m.refresh_from_db()
    with system_access("persona: minutes"):
        doc = Document.objects.get(pk=m.minutes_document_id)
    assert doc.category == "minutes" and doc.visibility == "owners"
    assert doc.title.startswith("Minutes: Board meeting")
    again = as_(who).post(url, {"how": "upload", "file": pdf()})
    assert again.status_code == 200 and b"already attached" in again.content


# --- Board actions (0.68.0) ---------------------------------------------------------------------


@pytest.fixture
def b_renewals(world):
    from documents import renewals
    from operations.models import Contract, ExpenseCategory, Vendor

    ends = timezone.localdate() - datetime.timedelta(days=200)
    board = world.user("treasurer")
    policy = renewals.record_policy(
        actor=board,
        kind="general_liability",
        carrier="Example Mutual (persona)",
        policy_number="GL-P1",
        coverage_cents=100_000_000,
        starts_on=ends - datetime.timedelta(days=365),
        ends_on=ends,
    )
    contract = Contract.objects.create(
        vendor=Vendor.objects.create(name="Green Lawn (persona)"),
        title="Mowing (persona)",
        category=ExpenseCategory.objects.get_or_create(code="5100", name="Landscaping")[0],
        schedule="annual",
        amount_cap_cents=50_000,
        starts_on=ends - datetime.timedelta(days=365),
        ends_on=ends,
        citation="Minutes 2026-01",
        state="active",
        entered_by=board,
    )
    return policy, contract


def _b_set_aside_post(policy, action="snooze"):
    data = {
        "kind": "policy",
        "object_id": policy.pk,
        "deadline": policy.ends_on.isoformat(),
        "action": action,
        "days": "90",
    }
    if action == "handled":
        data["note"] = "Renewed by phone (persona)"
    return data


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_b_a_stale_renewal_is_snoozed_or_handled_and_leaves_my_items(
    world, as_, effects, b_renewals, who
):
    from core.my_items import items_for

    policy, _contract = b_renewals
    url = reverse("renewal_policy", args=[policy.pk])
    assert any(i.url == url for i in items_for(world.user("president")))
    response = as_(who).post(reverse("renewal_set_aside"), _b_set_aside_post(policy, "handled"))
    assert response.status_code == 302, who
    assert not any(i.url == url for i in items_for(world.user("president")))
    event = effects.audit("renewals.set_aside")[-1]
    assert event.actor_id == world.user(who).pk and event.metadata["action"] == "handled"
    assert "phone" not in str(event.metadata)


@pytest.mark.scenario("board.actions", persona="manager")
def test_b_only_the_board_sets_a_contract_term_aside(world, b_renewals):
    from django.core.exceptions import PermissionDenied

    from core.append_only import AppendOnlyError
    from documents import renewals
    from documents.models import RenewalSetAside

    _policy, contract = b_renewals
    term = renewals.current_contract_term(contract)
    for action in ("handled", "snooze"):
        with pytest.raises(PermissionDenied):
            renewals.set_aside(
                "contract",
                contract.pk,
                term.deadline,
                action=action,
                note="x",
                days=60,
                actor=world.user("manager"),
            )
    row = renewals.set_aside(
        "contract",
        contract.pk,
        term.deadline,
        action="snooze",
        days=60,
        actor=world.user("director"),
    )
    with pytest.raises(AppendOnlyError):
        RenewalSetAside.objects.filter(pk=row.pk).update(note="changed")


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "auditor", "arc_reviewer", "sysadmin"])
def test_b_others_cannot_set_a_renewal_aside(world, as_, b_renewals, who):
    from documents.models import RenewalSetAside

    policy, _contract = b_renewals
    response = as_(who).post(reverse("renewal_set_aside"), _b_set_aside_post(policy))
    assert _b_refused(response), (who, response.status_code)
    assert not RenewalSetAside.objects.exists()


def _b_arc_in_review(world):
    from arc import services as arc

    owner = world.user("sole_owner")
    req = arc.create_request(
        lot=world["sole_owner"].lot,
        title="Rear fence (persona)",
        description="Four foot black aluminum.",
        actor=owner,
    )
    arc.ARC.apply(req, "submit", actor=owner)
    arc.set_affected_lots(req, [world.lots["two_lots_1"]], actor=world.user("manager"))
    return arc.ARC.apply(req, "accept", actor=world.user("manager"))


@pytest.mark.scenario("board.actions", persona="arc_reviewer")
def test_b_the_arc_reviewer_gets_one_decision_panel_the_applicant_none(world, as_):
    req = _b_arc_in_review(world)
    page = as_("arc_reviewer").get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-decision-panel"' in page
    assert 'data-testid="votes-so-far"' in page and "you have not voted" in page
    assert reverse("arc_decide", args=[req.pk, "decision"]) in page
    owner = as_("sole_owner").get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-decision-panel"' not in owner
    assert 'data-testid="vote-tally"' not in owner


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_decisions_waiting_lists_a_written_consent_for_each_board_member(world, as_, who):
    from governance import agenda

    sender = "president" if who != "president" else "secretary"
    item = _b_policy(world, sender, title="Adopt a pool policy (persona)")
    agenda.send(item, path="consent", actor=world.user(sender))
    response = as_(who).get(reverse("agenda_decisions"))
    assert response.status_code == 302 and response["Location"] == reverse("decisions")
    response = as_(who).get(reverse("decisions"))
    assert response.status_code == 200
    assert "Adopt a pool policy (persona)" in response.content.decode()


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", ["sole_owner", "manager", "auditor", "committee_chair", "tenant"])
def test_b_decisions_waiting_is_the_boards_alone(world, as_, who):
    from governance import agenda

    item = _b_policy(world, title="Adopt a pool policy (persona)")
    agenda.send(item, path="consent", actor=world.user("president"))
    response = as_(who).get(reverse("decisions"))
    assert _b_refused(response) or "Adopt a pool policy (persona)" not in response.content.decode()
