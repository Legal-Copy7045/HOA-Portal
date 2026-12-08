"""Board meetings and board work, walked as every persona (B084 area governance, part B).

* ``board.agenda``: the board agenda and Send for board approval (D124): written
  consent signed on the sign page, a lapse on one objection, own-home abstention
  (D65, audited), the manager who prepares but never sends or signs, private items
  kept from owners when the meeting is published, owners' topic requests and the
  offline reply two board members agree.
* ``board.guided_meeting``: the guided meeting (0.71.0, D-LIVE): check-in with a
  fresh second factor, the chair, votes on each member's own device, recusal, the
  manager who reads but never votes, present by phone, owners watching.
* ``board.meeting_workspace``: the meeting workspace (0.69.0): five steps; the notice
  drafted there and approved by a different board member (0.83.0), then emailed and
  queued on paper; owners keep the public page.
* ``governance.voting_page``: the one Voting page and the meeting hub: the board
  creates votes, owners give a proxy, written consents are the board's, minutes
  are uploaded from the meeting page.
* ``board.actions``: 0.68.0 board actions: a stale renewal set aside, the ARC
  decision panel, decisions waiting.

Each function also walks the settings that change it (the "Variants" sections:
governing rules, security level, feature switches, notice delivery, the mail hold),
each state set as SYSTEM inside the test's savepoint.

Everything a persona does goes through the page they would use, signed in through
the real sign-in pages. Services are called directly only to set the scene (a
meeting, an item) or where no page exists; each such call says so. Expected
refusals are exact (403 where a permission is missing, 404 where the record is out
of the persona's scope) and every refusal also checks that nothing was recorded,
emailed or audited. The persona decision table is in HANDBACK_area_governance.md.
"""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P
from regression.scenarios import variants

pytestmark = pytest.mark.django_db

B_PRIVATE = "Zebra collections matter (persona)"
B_PUBLIC = "Repave the pool deck (persona)"
B_POLICY = "Adopt a parking policy (persona)"

# Logins with a home of their own and no board or staff rights: the same answer on
# every board page. Household contacts are listed apart (some owner pages differ).
B_HOUSEHOLD = ["tenant", "authorized", "view_only"]
B_HOMEOWNERS = [
    k for k in P.LOGINS if k not in (*P.BOARD, *P.STAFF, *B_HOUSEHOLD, "former_owner", "unenrolled")
]
B_NOT_SIGNED_IN = ["unenrolled", "anonymous"]


def _b_signed_out(response) -> bool:
    """A login without a second factor, or nobody, is sent to the sign-in pages."""
    return response.status_code == 302 and response["Location"].startswith(
        ("/accounts/", "/account/")
    )


# Audit rows every request makes on its own: a sign-in (the scenario signs each persona in
# through the real pages) and the sysadmin's audited page views. Not the step under test.
_B_BACKGROUND_AUDIT = ("auth.", "phone_signin.", "sysadmin.request")


def _b_audited(effects) -> list[str]:
    """The audit actions a step recorded, without sign-ins and sysadmin page views."""
    return [e.action for e in effects.audit() if not e.action.startswith(_B_BACKGROUND_AUDIT)]


def _b_count(model, **filters) -> int:
    from core.scoping import system_access

    with system_access("persona: count"):
        return model.objects.filter(**filters).count()


def _b_rule(key, value, citation="Bylaws (persona)"):
    """A governing rule as the board's settings page records it (variant state)."""
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(key=key, value=value, citation=citation, actor=SYSTEM)


# --- Scene setters (services: the board's own setup, not the step under test) ---------------


def _b_meeting(world, *, kind="board", days=5, title="Board meeting (persona)", started=False):
    """A scheduled meeting (scene). ``started``: its start time has passed."""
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
        with system_access("persona: the meeting has started"):
            Meeting.objects.filter(pk=m.pk).update(
                starts_at=timezone.now() - datetime.timedelta(minutes=5)
            )
        m.refresh_from_db()
    return m


def _b_item(world, *, title=B_POLICY, meeting=None, private=False, lot=None, who="president"):
    """An agenda item (scene; the add-item page is walked by the manager's test)."""
    from core.scoping import system_access
    from governance import agenda
    from governance.models import AgendaItem

    item = agenda.add_item(
        title=title,
        kind="policy" if meeting is None else "other",
        meeting=meeting,
        needs_decision=True,
        motion_text=f"Moved: {title}.",
        private=private,
        private_topic="collections" if private else "",
        actor=world.user(who),
    )
    if lot is not None:
        with system_access("persona: the item is about a home"):
            AgendaItem.objects.filter(pk=item.pk).update(subject_lot=lot)
        item.refresh_from_db()
    return item


def _b_send_for_consent(as_, who, item):
    return as_(who).post(
        reverse("agenda_item", args=[item.pk]), {"action": "send", "path": "consent"}
    )


def _b_sign(as_, who, item, choice="approve"):
    return as_(who).post(reverse("agenda_sign", args=[item.pk]), {"choice": choice})


@pytest.fixture
def b_consent(world, as_):
    """A policy the president sent for written consent through the item page."""
    item = _b_item(world)
    assert _b_send_for_consent(as_, "president", item).status_code == 302
    item.refresh_from_db()
    return item


# --- board.agenda: Send for board approval (D124) ---------------------------------------------


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_sends_an_item_for_written_consent_and_every_board_member_is_asked(
    world, as_, effects, who
):
    from governance import agenda
    from governance.models import BoardDecision

    item = _b_item(world)
    response = _b_send_for_consent(as_, who, item)
    assert response.status_code == 302
    assert response["Location"] == reverse("agenda_item", args=[item.pk])
    decision = agenda._open_consent(item)
    assert decision is not None and decision.path == "consent"
    assert _b_count(BoardDecision, item=item) == 1
    [sent] = effects.audit("agenda.sent")
    assert sent.actor_id == world.user(who).pk
    # Every serving board member is asked by email, naming the item; nobody else.
    for member in P.BOARD:
        [mail] = effects.emailed(member)
        assert B_POLICY in mail.subject and "Board agenda" in mail.subject
    asked = {a for m in effects.emails for a in m.to}
    assert asked == {world[k].email for k in P.BOARD}


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_signs_a_written_consent_on_the_sign_page(
    world, as_, effects, b_consent, who
):
    from core.scoping import system_access
    from governance.models import BoardVote

    effects.mark()
    response = _b_sign(as_, who, b_consent)
    assert response.status_code == 302
    with system_access("persona: votes"):
        vote = BoardVote.objects.get(person=world[who].person)
    assert (vote.choice, vote.how) == ("approve", "signed")
    [signed] = effects.audit("agenda.vote_signed")
    assert signed.actor_id == world.user(who).pk
    # Signing again is refused; the vote stays one.
    _b_sign(as_, who, b_consent, "object")
    assert _b_count(BoardVote, person=world[who].person) == 1


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_president_sees_the_consent_adopted_with_a_resolution_once_all_four_sign(
    world, as_, effects, b_consent
):
    from core.scoping import system_access
    from governance.models import BoardDecisionResult

    effects.mark()
    for member in P.BOARD:
        _b_sign(as_, member, b_consent)
    b_consent.refresh_from_db()
    assert b_consent.state == "recorded"
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision__item=b_consent)
    assert (result.outcome, result.approvals, result.objections) == ("adopted", 4, 0)
    assert result.resolution is not None
    assert result.resolution.number.startswith(f"{timezone.localdate().year}-")
    assert len(effects.audit("agenda.decided")) == 1
    # The board is told the outcome, naming the item.
    for member in P.BOARD:
        assert any(B_POLICY in m.subject for m in effects.emailed(member)), member


@pytest.mark.scenario("board.agenda", persona="director")
def test_b_director_objects_and_a_unanimous_consent_lapses_to_the_next_meeting(
    world, as_, b_consent
):
    from governance.models import BoardDecisionResult

    meeting = _b_meeting(world)
    _b_sign(as_, "president", b_consent)
    _b_sign(as_, "director", b_consent, "object")
    b_consent.refresh_from_db()
    assert b_consent.state == "sent" and b_consent.meeting_id == meeting.pk
    assert "Lapsed" in b_consent.outcome_note
    assert _b_count(BoardDecisionResult, decision__item=b_consent, outcome="lapsed") == 1
    assert b_consent.resolution_id is None


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_manager_adds_an_item_on_the_board_agenda_page(world, as_, effects):
    from core.scoping import system_access
    from governance.models import AgendaItem

    response = as_("manager").post(
        reverse("board_agenda"),
        {"title": "Gutter contract (persona)", "kind": "other", "needs_decision": "on"},
    )
    assert response.status_code == 302
    with system_access("persona: item"):
        item = AgendaItem.objects.get(title="Gutter contract (persona)")
    assert response["Location"] == reverse("agenda_item", args=[item.pk])
    assert item.state == "proposed" and item.needs_decision
    [added] = effects.audit("agenda.item_added")
    assert added.actor_id == world.user("manager").pk


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_manager_gets_403_sending_an_item_for_board_approval(world, as_, effects):
    from governance.models import BoardDecision

    item = _b_item(world, who="manager")
    effects.mark()
    assert _b_send_for_consent(as_, "manager", item).status_code == 403
    item.refresh_from_db()
    assert item.state == "proposed" and _b_count(BoardDecision, item=item) == 0
    assert _b_audited(effects) == [] and effects.emails == []


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_manager_gets_403_signing_a_written_consent(world, as_, effects, b_consent):
    from governance.models import BoardVote

    effects.mark()
    assert _b_sign(as_, "manager", b_consent).status_code == 403
    assert _b_count(BoardVote, decision__item=b_consent) == 0
    assert _b_audited(effects) == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize(
    "who", [*B_HOMEOWNERS, *B_HOUSEHOLD, "former_owner", "auditor", "sysadmin"]
)
def test_b_everyone_but_the_board_and_manager_gets_404_on_the_board_agenda(
    world, as_, effects, b_consent, who
):
    from governance.models import BoardDecision, BoardVote

    other = _b_item(world, title="Second policy (persona)")
    effects.mark()
    c = as_(who)
    assert c.get(reverse("board_agenda")).status_code == 404
    assert c.get(reverse("agenda_item", args=[b_consent.pk])).status_code == 404
    assert _b_sign(as_, who, b_consent).status_code == 404
    assert _b_send_for_consent(as_, who, other).status_code == 404
    assert _b_count(BoardVote, decision__item=b_consent) == 0
    assert _b_count(BoardDecision, item=other) == 0
    assert _b_audited(effects) == [] and effects.emails == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_reaches_the_board_agenda(world, as_, b_consent, who):
    from governance.models import BoardVote

    assert _b_signed_out(as_(who).get(reverse("board_agenda")))
    assert _b_signed_out(_b_sign(as_, who, b_consent))
    assert _b_count(BoardVote, decision__item=b_consent) == 0


@pytest.mark.scenario("board.agenda", persona="treasurer")
def test_b_treasurer_cannot_send_an_item_about_their_own_home_and_the_refusal_is_audited(
    world, as_, effects
):
    from governance.models import BoardDecision

    item = _b_item(world, lot=world["treasurer"].lot)
    effects.mark()
    response = _b_send_for_consent(as_, "treasurer", item)
    assert response.status_code == 302  # back to the item, with the reason
    assert _b_count(BoardDecision, item=item) == 0 and effects.emails == []
    [refused] = effects.audit("policy.own_matter_refused")
    assert refused.actor_id == world.user("treasurer").pk
    assert (refused.metadata["area"], refused.metadata["action"]) == ("agenda", "send")
    assert effects.audit("agenda.sent") == []


@pytest.mark.scenario("board.agenda", persona="treasurer")
def test_b_treasurer_cannot_sign_on_their_own_home_and_the_others_decide_without_them(
    world, as_, effects
):
    from core.scoping import system_access
    from governance import agenda
    from governance.models import BoardDecisionResult, BoardVote

    item = _b_item(world, lot=world["treasurer"].lot)
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    me = world["treasurer"].person
    assert me.pk in decision.excluded and me.pk not in decision.eligible
    effects.mark()
    _b_sign(as_, "treasurer", item)
    assert _b_count(BoardVote, person=me) == 0
    # Excluded when the consent was sent (recorded on the decision); the refused signature
    # itself records nothing (no vote, no vote_signed event; see the notes).
    assert effects.audit("agenda.vote_signed") == []
    for k in ("president", "secretary", "director"):
        _b_sign(as_, k, item)
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision=decision)
    assert (result.outcome, result.approvals, result.excluded) == ("adopted", 3, 1)


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_board_votes_and_results_cannot_be_changed_or_deleted(world, as_, b_consent):
    """No page edits a vote; the model and the database refuse it (ORM check)."""
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance.models import BoardDecisionResult, BoardVote

    for k in P.BOARD:
        _b_sign(as_, k, b_consent)
    with system_access("persona: append-only"):
        vote = BoardVote.objects.filter(decision__item=b_consent).first()
        with pytest.raises(AppendOnlyError):
            vote.save()
        with pytest.raises(AppendOnlyError):
            BoardVote.objects.filter(decision__item=b_consent).delete()
        with pytest.raises(AppendOnlyError):
            BoardDecisionResult.objects.filter(decision__item=b_consent).update(approvals=0)
    assert _b_count(BoardVote, decision__item=b_consent) == 4


@pytest.fixture
def b_published(world, as_):
    """A started board meeting with a public and a private item: the president
    records the votes, marks it held and publishes it, all on the pages."""
    from governance import agenda

    meeting = _b_meeting(world, started=True)
    president = as_("president")
    for item in (
        _b_item(world, title=B_PUBLIC, meeting=meeting),
        _b_item(world, title=B_PRIVATE, meeting=meeting, private=True),
    ):
        eligible, _excluded = agenda.voters(item)
        data = {"action": "record_votes", "people": [p.pk for p in eligible]}
        data.update({f"vote_{p.pk}": "approve" for p in eligible})
        assert president.post(reverse("agenda_item", args=[item.pk]), data).status_code == 302
        item.refresh_from_db()
        assert item.state == "recorded", item.title
    assert president.post(reverse("meeting_action", args=[meeting.pk, "held"])).status_code == 302
    response = president.post(reverse("meeting_agenda", args=[meeting.pk]), {"action": "publish"})
    assert response["Location"] == reverse("meetings_archive_meeting", args=[meeting.pk])
    meeting.refresh_from_db()
    return meeting


@pytest.mark.scenario("board.agenda", persona="manager")
def test_b_manager_gets_403_publishing_a_held_meeting(world, as_, effects):
    from governance import services as governance
    from governance.models import MeetingPublication

    meeting = _b_meeting(world, started=True)
    _b_item(world, title=B_PUBLIC, meeting=meeting)
    governance.set_meeting_status(meeting, "held", actor=world.user("president"))  # scene
    effects.mark()
    response = as_("manager").post(
        reverse("meeting_agenda", args=[meeting.pk]), {"action": "publish"}
    )
    assert response.status_code == 403
    assert _b_count(MeetingPublication, meeting=meeting) == 0
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_president_publishes_a_held_meeting_with_a_generic_executive_line(
    world, effects, b_published
):
    from core.scoping import system_access
    from governance.models import MeetingPublication

    with system_access("persona: publication"):
        pub = MeetingPublication.objects.get(meeting=b_published)
        owner_pdf = pub.version.file.open("rb").read()
        board_pdf = pub.private_document.current_version.file.open("rb").read()
    assert pub.content["executive_session"] is True and len(pub.sha256) == 64
    assert owner_pdf.startswith(b"%PDF") and b"Zebra" not in owner_pdf
    assert b"Executive session: confidential matters" in owner_pdf
    assert b"Zebra" in board_pdf
    from audit.models import AuditEvent

    with system_access("persona: audit"):
        published = AuditEvent.objects.filter(action="agenda.published").last()
    assert published.actor_id == world.user("president").pk
    assert "Zebra" not in str(published.metadata)


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_b", "tenant", "committee_chair", "phone_only"]
)
def test_b_owner_reads_the_published_meeting_without_the_private_item(world, as_, b_published, who):
    c = as_(who)
    for url in (
        reverse("meeting_detail", args=[b_published.pk]),
        reverse("meetings_archive_meeting", args=[b_published.pk]),
        reverse("archive_resolutions"),
        reverse("search") + "?q=collections+matter",
    ):
        response = c.get(url)
        assert response.status_code == 200, url
        assert "Zebra" not in response.content.decode(), url
    page = c.get(reverse("meetings_archive_meeting", args=[b_published.pk])).content.decode()
    assert "Executive session: confidential matters" in page and B_PUBLIC in page
    # Searching the archive for the private title finds nothing (the box echoes the query).
    page = c.get(reverse("meetings_archive") + "?q=Zebra").content.decode()
    assert "Nothing published matches" in page and 'data-testid="board-hits"' not in page


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_secretary_finds_the_private_item_in_the_archive(world, as_, b_published):
    page = as_("secretary").get(reverse("meetings_archive") + "?q=Zebra").content.decode()
    assert 'data-testid="board-hits"' in page and "Zebra" in page


# Owners' topic requests ----------------------------------------------------------------------

B_TOPIC_ASKERS = [
    *P.BOARD,
    "sole_owner",
    "joint_b",
    "mixed_sole",
    "two_lots",
    "buyer",
    "phone_only",
    "authorized",
]
B_TOPIC_REFUSED = ["manager", "auditor", "sysadmin", "former_owner", "tenant", "view_only"]


def _b_ask_topic(as_, world, who, title="Speed bumps (persona)"):
    from governance import agenda

    lot = agenda.topic_lots(world.user(who))[0]
    return as_(who).post(
        reverse("my_topic_requests"),
        {"lot": str(lot.pk), "title": title, "description": "On the loop.", "wants_to_speak": "on"},
    )


def _b_topic(title):
    from core.scoping import system_access
    from governance.models_agenda import TopicRequest

    with system_access("persona: topic"):
        return TopicRequest.objects.get(title=title)


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", B_TOPIC_ASKERS)
def test_b_owner_asks_for_a_topic_and_is_emailed_when_it_is_put_on_a_meeting(
    world, as_, effects, who
):
    response = _b_ask_topic(as_, world, who)
    assert response.status_code == 302 and response["Location"] == reverse("my_topic_requests")
    req = _b_topic("Speed bumps (persona)")
    assert req.requested_by_id == world.user(who).pk and req.state == "submitted"
    assert req.agenda_item.state == "proposed" and not req.agenda_item.private
    meeting = _b_meeting(world, days=9)
    acceptor = "secretary" if who != "secretary" else "president"
    effects.mark()
    response = as_(acceptor).post(
        reverse("agenda_item", args=[req.agenda_item.pk]),
        {"action": "accept_topic", "meeting": meeting.pk},
    )
    assert response.status_code == 302
    req.refresh_from_db()
    assert req.state == "accepted" and req.agenda_item.meeting_id == meeting.pk
    [told] = effects.emailed(who)
    assert "Speed bumps (persona)" in told.subject and "agenda" in told.subject
    page = as_(who).get(reverse("my_topic_requests")).content.decode()
    assert "Speed bumps (persona)" in page and "On the agenda of the board meeting" in page


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", B_TOPIC_REFUSED)
def test_b_people_without_a_home_of_their_own_get_404_on_topic_requests(world, as_, effects, who):
    from governance.models_agenda import TopicRequest

    c = as_(who)
    assert c.get(reverse("my_topic_requests")).status_code == 404
    lot = world.lots["sole_owner"]
    response = c.post(reverse("my_topic_requests"), {"lot": lot.pk, "title": "Not mine (persona)"})
    assert response.status_code == 404
    assert _b_count(TopicRequest, title="Not mine (persona)") == 0
    assert effects.emails == [] and _b_audited(effects) == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", [k for k in P.LOGINS if k not in ("sole_owner", "unenrolled")])
def test_b_only_the_asker_withdraws_their_topic_request(world, as_, who):
    _b_ask_topic(as_, world, "sole_owner", "Mine (persona)")
    req = _b_topic("Mine (persona)")
    assert as_(who).post(reverse("topic_request_withdraw", args=[req.pk])).status_code == 404
    page = as_(who).get(reverse("my_topic_requests"))
    assert "Mine (persona)" not in page.content.decode()
    req.refresh_from_db()
    assert req.state == "submitted"


@pytest.mark.scenario("board.agenda", persona="sole_owner")
def test_b_sole_owner_withdraws_their_own_topic_request(world, as_):
    _b_ask_topic(as_, world, "sole_owner", "Mine (persona)")
    req = _b_topic("Mine (persona)")
    response = as_("sole_owner").post(reverse("topic_request_withdraw", args=[req.pk]))
    assert response.status_code == 302
    req.refresh_from_db()
    assert req.state == "withdrawn"


@pytest.mark.scenario("board.agenda", persona="director")
def test_b_director_agrees_the_offline_reply_and_the_owner_gets_it_without_board_comments(
    world, as_, effects
):
    from core.scoping import system_access
    from governance.models_agenda import AgendaReply

    _b_ask_topic(as_, world, "sole_owner", "Dog park (persona)")
    req = _b_topic("Dog park (persona)")
    url = reverse("agenda_item", args=[req.agenda_item.pk])
    as_("president").post(url, {"action": "offline"})
    as_("director").post(url, {"action": "comment", "body": "Board-only thought about cost"})
    as_("president").post(url, {"action": "reply", "text": "We will price it in spring."})
    with system_access("persona: reply"):
        reply = AgendaReply.objects.get(item=req.agenda_item)
    effects.mark()
    as_("president").post(url, {"action": "agree", "reply": reply.pk})  # the proposer: refused
    req.refresh_from_db()
    assert req.state == "considering" and effects.emailed("sole_owner") == []
    as_("director").post(url, {"action": "agree", "reply": reply.pk})
    req.refresh_from_db()
    assert req.state == "answered"
    [told] = effects.emailed("sole_owner")
    assert "Dog park (persona)" in told.subject and "price it in spring" in told.body
    assert "Board-only" not in told.body
    page = as_("sole_owner").get(reverse("my_topic_requests")).content.decode()
    assert "Board-only thought" not in page


# --- board.guided_meeting (0.71.0, D-LIVE) -----------------------------------------------------


def _b_live(client, m, action, **data):
    return client.post(reverse("meeting_live_action", args=[m.pk, action]), data)


def _b_started_live(world, as_, chair="president", present=P.BOARD, kind="board"):
    m = _b_meeting(world, started=True, kind=kind)
    assert _b_live(as_(chair), m, "start").status_code == 302
    for k in present:
        _b_live(as_(k), m, "check_in")
    return m


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_chairs_a_guided_meeting_to_an_adopted_resolution(world, as_, effects, who):
    from core.scoping import system_access
    from governance import agenda, live_meeting
    from governance.models import BoardDecisionResult, BoardVote, MeetingCheckIn

    m = _b_started_live(world, as_, chair=who)
    item = _b_item(world, title=B_PUBLIC, meeting=m)
    assert _b_count(MeetingCheckIn, meeting=m, how="device") == 4
    assert live_meeting.quorum(m) == {"present": 4, "of": 4, "needed": 3, "met": True}
    chair = as_(who)
    _b_live(chair, m, "item", item=item.pk)
    _b_live(chair, m, "amend", motion="Moved: repave for up to $9,000.")
    _b_live(chair, m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision.text == "Moved: repave for up to $9,000."
    for k in P.BOARD:
        _b_live(as_(k), m, "cast", choice="approve", decision=decision.pk)
    changer = next(k for k in P.BOARD if k != who)
    _b_live(as_(changer), m, "cast", choice="object", decision=decision.pk)  # until the close
    _b_live(chair, m, "close_vote")
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision=decision)
        votes = dict(BoardVote.objects.filter(decision=decision).values_list("person", "choice"))
        hows = set(BoardVote.objects.filter(decision=decision).values_list("how", flat=True))
    assert (result.outcome, result.approvals, result.objections) == ("adopted", 3, 1)
    assert result.resolution_id and hows == {"own"}
    assert votes[world[changer].person.pk] == "object"
    cast = effects.audit("meeting.vote_cast")
    assert len(cast) == 5 and all(e.metadata["under_checkin"] is True for e in cast)
    _b_live(chair, m, "end")
    m.refresh_from_db()
    assert m.status == "held"
    draft = agenda.minutes_draft(m)
    assert [a["present"] for a in draft["attendance"]] == [True] * 4
    assert draft["public"][0]["decision"]["approvals"] == 3


@pytest.mark.scenario("board.guided_meeting", persona="secretary")
def test_b_secretary_without_a_recent_second_factor_is_sent_to_confirm_before_check_in(world, as_):
    from core import fresh_mfa
    from governance.models import MeetingCheckIn

    m = _b_started_live(world, as_, present=())
    client = as_("secretary")
    session = client.session
    session[fresh_mfa.SESSION_KEY] = []  # the sign-in's check is no longer within the window
    session.save()
    response = _b_live(client, m, "check_in")
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert _b_count(MeetingCheckIn, person=world["secretary"].person) == 0


@pytest.mark.scenario("board.guided_meeting", persona="director")
def test_b_director_is_recused_on_their_own_home_and_cannot_open_its_vote_or_vote(
    world, as_, effects
):
    from governance import live_meeting
    from governance.models import LiveBallot

    m = _b_started_live(world, as_, chair="director")
    item = _b_item(world, title=B_PUBLIC, meeting=m, lot=world["director"].lot)
    _b_live(as_("director"), m, "item", item=item.pk)
    _b_live(as_("director"), m, "open_vote")
    assert live_meeting.open_decision(m) is None
    _b_live(as_("president"), m, "take_chair")
    _b_live(as_("president"), m, "open_vote")
    decision = live_meeting.open_decision(m)
    assert decision.excluded == [world["director"].person.pk]
    page = as_("director").get(reverse("meeting_live", args=[m.pk]) + "?part=1").content.decode()
    assert "You&#x27;re recused" in page or "You're recused" in page
    _b_live(as_("director"), m, "cast", choice="approve", decision=decision.pk)
    assert _b_count(LiveBallot, person=world["director"].person) == 0
    assert effects.audit("meeting.live_chair_taken")[-1].actor_id == world.user("president").pk


@pytest.mark.scenario("board.guided_meeting", persona="manager")
def test_b_manager_reads_the_live_meeting_and_gets_403_on_every_board_step(world, as_):
    from governance import live_meeting
    from governance.models import LiveBallot, MeetingCheckIn

    m = _b_started_live(world, as_)
    item = _b_item(world, title=B_PUBLIC, meeting=m)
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
    assert _b_count(MeetingCheckIn, person__user=world.user("manager")) == 0
    assert _b_count(LiveBallot, person__user=world.user("manager")) == 0
    assert live_meeting.open_decision(m) == decision and live_meeting.live_of(m).ended_at is None


# Owners and household watch (200); the auditor reads board records and watches too.
B_WATCHERS = [*B_HOMEOWNERS, *B_HOUSEHOLD, "auditor"]


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", B_WATCHERS)
def test_b_owner_watches_now_discussing_and_gets_404_on_the_board_pages(world, as_, who):
    from governance import live_meeting
    from governance.models import MeetingCheckIn

    m = _b_started_live(world, as_)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    public = _b_item(world, title=B_PUBLIC, meeting=m)
    _b_live(as_("president"), m, "item", item=public.pk)
    c = as_(who)
    watch = c.get(reverse("meeting_live_status", args=[m.pk]))
    assert watch.status_code == 200
    text = watch.content.decode()
    assert f"Now discussing: item 1: {B_PUBLIC}" in text and "Zebra" not in text
    assert c.get(reverse("meeting_live", args=[m.pk])).status_code == 404
    assert c.get(reverse("meeting_present", args=[m.pk])).status_code == 404
    assert _b_live(c, m, "check_in").status_code == 404
    assert _b_live(c, m, "end").status_code == 404
    assert _b_count(MeetingCheckIn, meeting=m) == 4
    assert live_meeting.live_of(m).ended_at is None


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", ["sysadmin", "former_owner"])
def test_b_sysadmin_and_former_owner_get_403_watching_and_404_on_the_live_meeting(world, as_, who):
    from governance.models import MeetingCheckIn

    m = _b_started_live(world, as_)
    c = as_(who)
    assert c.get(reverse("meeting_live_status", args=[m.pk])).status_code == 403
    assert c.get(reverse("meeting_live", args=[m.pk])).status_code == 404
    assert _b_live(c, m, "check_in").status_code == 404
    assert _b_count(MeetingCheckIn, meeting=m) == 4


@pytest.mark.scenario("board.guided_meeting")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_reaches_the_live_meeting(world, as_, who):
    from governance import live_meeting

    m = _b_started_live(world, as_)
    assert _b_signed_out(as_(who).get(reverse("meeting_live_status", args=[m.pk])))
    assert _b_signed_out(_b_live(as_(who), m, "end"))
    assert live_meeting.live_of(m).ended_at is None


@pytest.mark.scenario("board.guided_meeting", persona="treasurer")
def test_b_treasurer_confirms_the_phone_vote_the_chair_recorded_and_nobody_else_can(world, as_):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance import live_meeting
    from governance.models import BoardVote, PhoneVoteAnswer

    m = _b_started_live(world, as_, present=("president", "secretary", "director"))
    item = _b_item(world, title=B_PUBLIC, meeting=m)
    president = as_("president")
    treasurer = world["treasurer"].person.pk
    _b_live(president, m, "phone_present", person=treasurer)
    _b_live(president, m, "item", item=item.pk)
    _b_live(president, m, "open_vote")
    decision = live_meeting.open_decision(m)
    _b_live(president, m, "cast", choice="approve", decision=decision.pk)
    _b_live(president, m, "phone_vote", person=treasurer, choice="approve", decision=decision.pk)
    _b_live(president, m, "close_vote")
    with system_access("persona: phone vote"):
        vote = BoardVote.objects.get(decision=decision, person_id=treasurer)
    assert (vote.how, vote.recorded_by_id, vote.choice) == (
        "recorded",
        world.user("president").pk,
        "approve",
    )
    # Another board member's answer for the treasurer records nothing.
    as_("secretary").post(reverse("phone_votes"), {"action": "confirm", "vote": vote.pk})
    assert _b_count(PhoneVoteAnswer, vote=vote) == 0
    page = as_("treasurer").get(reverse("phone_votes")).content.decode()
    assert "Confirm the votes the chair recorded for you" in page
    as_("treasurer").post(reverse("phone_votes"), {"action": "confirm", "vote": vote.pk})
    with system_access("persona: answer"):
        answer = PhoneVoteAnswer.objects.get(vote=vote)
        assert answer.confirmed
        with pytest.raises(AppendOnlyError):
            answer.save()


# Quorum: a majority of the serving members, counted from check-ins (code, not a setting:
# a local case, not a matrix variant) ----------------------------------------------------------


@pytest.mark.scenario("board.guided_meeting", persona="president")
@pytest.mark.parametrize(("present", "opens"), [(2, False), (3, True)])
def test_b_variant_the_chair_opens_a_vote_only_with_a_quorum_checked_in(world, as_, present, opens):
    from governance import live_meeting

    m = _b_started_live(world, as_, present=P.BOARD[:present])
    item = _b_item(world, title=B_PUBLIC, meeting=m)
    _b_live(as_("president"), m, "item", item=item.pk)
    _b_live(as_("president"), m, "open_vote")
    assert live_meeting.quorum(m)["met"] is opens
    assert (live_meeting.open_decision(m) is not None) is opens


# --- board.meeting_workspace (0.69.0; the notice approval of 0.83.0) ------------------------


def _b_draft_notice(as_, who, m):
    from governance import services as governance

    response = as_(who).post(reverse("meeting_action", args=[m.pk, "notice"]))
    comm = governance.notice_status(m)["communication"]
    assert response.status_code == 302
    assert response["Location"] == reverse("owner_communication", args=[comm.pk])
    return comm


def _b_approve(as_, who, comm):
    return as_(who).post(reverse("owner_communication_approve", args=[comm.pk]))


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_b_board_member_or_manager_opens_the_workspace_with_its_five_steps(world, as_, who):
    m = _b_meeting(world, days=20)
    response = as_(who).get(reverse("meeting_detail", args=[m.pk]))
    assert response.status_code == 200
    html = response.content.decode()
    assert 'data-testid="meeting-steps"' in html
    for key in ("notice", "agenda", "packet", "meeting", "minutes"):
        assert f'id="ws-{key}"' in html, key
    assert 'id="ws-notice" open' in html  # the first step not done is open


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_b_notice_drafted_in_the_workspace_goes_out_once_another_board_member_approves(
    world, as_, effects, who
):
    from comms import owner_comms

    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, who, m)
    m.refresh_from_db()
    assert m.notice_sent_at is None and effects.emails == [] and effects.mailings == []
    approver = "secretary" if who != "secretary" else "treasurer"
    assert _b_approve(as_, approver, comm).status_code == 302
    assert owner_comms.status(comm).state == owner_comms.SENT
    owner_comms.deliver_now(comm)  # the worker's email run, done here at once
    m.refresh_from_db()
    assert m.notice_sent_at is not None and "Clubhouse" in comm.body
    for key in P.EMAIL_OWNERS:
        mails = effects.emailed(key)
        assert len(mails) == 1, key
        assert mails[0].body.startswith(comm.body), key
    for key in P.PAPER_OWNERS:
        assert effects.emailed(key) == [], key
        assert effects.letters_for(key), f"{key} gets the notice by post"
    # Notices go to owners: never household contacts (with or without a login) or staff.
    for key in ("tenant", "authorized", "view_only", "household_no_login", "manager"):
        assert effects.emailed(key) == [] and effects.letters_for(key) == [], key
    assert effects.audit("meeting.noticed")


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_cannot_approve_the_notice_they_drafted(world, as_, effects, who):
    from comms import owner_comms

    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, who, m)
    effects.mark()
    assert _b_approve(as_, who, comm).status_code == 302  # back with the reason
    assert owner_comms.status(comm).state == owner_comms.WAITING
    m.refresh_from_db()
    assert m.notice_sent_at is None and effects.emails == [] and effects.mailings == []


@pytest.mark.scenario("board.meeting_workspace", persona="manager")
def test_b_manager_gets_403_approving_a_meeting_notice(world, as_, effects):
    from comms import owner_comms

    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "president", m)
    effects.mark()
    assert _b_approve(as_, "manager", comm).status_code == 403
    assert owner_comms.status(comm).state == owner_comms.WAITING
    assert effects.emails == [] and effects.mailings == [] and _b_audited(effects) == []


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*B_HOMEOWNERS, *B_HOUSEHOLD])
def test_b_owner_keeps_the_public_meeting_page_and_gets_403_on_every_step(world, as_, effects, who):
    from governance import agenda

    m = _b_meeting(world, days=20)
    _b_item(world, title="Pond repairs (persona)", meeting=m)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    c = as_(who)
    for query in ("", "?step=agenda", "?step=minutes"):
        response = c.get(reverse("meeting_detail", args=[m.pk]) + query)
        assert response.status_code == 200, query
        html = response.content.decode()
        assert 'data-testid="meeting-steps"' not in html
        assert "Pond repairs (persona)" in html and agenda.EXECUTIVE_LINE in html
        assert "Zebra" not in html and "Build packet" not in html
    effects.mark()
    assert c.post(reverse("meeting_action", args=[m.pk, "notice"])).status_code == 403
    assert c.post(reverse("meeting_action", args=[m.pk, "held"])).status_code == 403
    assert c.post(reverse("meeting_packet", args=[m.pk]), {"variant": "owner"}).status_code == 403
    assert c.get(reverse("meeting_agenda", args=[m.pk])).status_code == 404
    m.refresh_from_db()
    assert m.status != "held" and m.notice_sent_at is None
    assert _b_audited(effects) == [] and effects.emails == []


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", [*B_HOMEOWNERS, *B_HOUSEHOLD])
def test_b_owner_gets_404_on_an_executive_session(world, as_, who):
    m = _b_meeting(world, kind="executive", days=20)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    for query in ("", "?step=agenda"):
        response = as_(who).get(reverse("meeting_detail", args=[m.pk]) + query)
        assert response.status_code == 404
        assert "Zebra" not in response.content.decode()
    m.refresh_from_db()
    assert m.status == "scheduled" and m.notice_sent_at is None


@pytest.mark.scenario("board.meeting_workspace", persona="president")
def test_b_president_sees_that_an_executive_session_is_not_noticed(world, as_):
    m = _b_meeting(world, kind="executive", days=20)
    html = as_("president").get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert "Not for executive sessions" in html and 'data-testid="step-notice"' not in html


@pytest.mark.scenario("board.meeting_workspace", persona="auditor")
def test_b_auditor_reads_an_executive_session_and_gets_403_on_every_step(world, as_, effects):
    """The auditor reads board records (document.view_board) but runs no step."""
    m = _b_meeting(world, kind="executive", days=20)
    assert as_("auditor").get(reverse("meeting_detail", args=[m.pk])).status_code == 200
    effects.mark()
    for action in ("notice", "held", "minutes"):
        response = as_("auditor").post(reverse("meeting_action", args=[m.pk, action]))
        assert response.status_code == 403, action
    m.refresh_from_db()
    assert m.status != "held" and _b_audited(effects) == []


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", ["sysadmin", "former_owner"])
def test_b_sysadmin_and_former_owner_get_404_on_the_meeting_and_403_on_its_steps(
    world, as_, effects, who
):
    m = _b_meeting(world, days=20)
    assert as_(who).get(reverse("meeting_detail", args=[m.pk])).status_code == 404
    effects.mark()
    assert as_(who).post(reverse("meeting_action", args=[m.pk, "notice"])).status_code == 403
    m.refresh_from_db()
    assert m.notice_sent_at is None and effects.emails == [] and _b_audited(effects) == []


@pytest.mark.scenario("board.meeting_workspace", persona="secretary")
def test_b_secretary_sees_the_owners_page_on_request_with_a_way_back(world, as_):
    m = _b_meeting(world, days=20)
    _b_item(world, title=B_PRIVATE, meeting=m, private=True)
    html = as_("secretary").get(reverse("meeting_detail", args=[m.pk]) + "?view=owner")
    text = html.content.decode()
    assert 'data-testid="meeting-steps"' not in text and "Zebra" not in text
    assert 'data-testid="workspace-link"' in text


# --- governance.voting_page --------------------------------------------------------------------


def _b_annual(world):
    return _b_meeting(world, kind="annual", days=20, title="Annual owners' meeting (persona)")


def _b_vote_form(title, meeting):
    now = timezone.localtime()
    return {
        "title": title,
        "options": "Yes\nNo",
        "kind": "formal",
        "meeting": meeting.pk,
        "opens_at": now.strftime("%Y-%m-%dT%H:%M"),
        "closes_at": (now + datetime.timedelta(days=8)).strftime("%Y-%m-%dT%H:%M"),
    }


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_creates_a_formal_vote_for_the_owners_meeting_on_voting(
    world, as_, effects, who
):
    from core.scoping import system_access
    from governance.models import Vote

    annual = _b_annual(world)
    assert "New vote" in as_(who).get(reverse("voting_manage")).content.decode()
    response = as_(who).post(reverse("votes"), _b_vote_form(f"Repave the loop ({who})", annual))
    assert response.status_code == 302
    with system_access("persona: vote"):
        vote = Vote.objects.get(title=f"Repave the loop ({who})")
        labels = list(vote.options.order_by("position").values_list("label", flat=True))
    assert (vote.kind, vote.meeting_id, labels) == ("formal", annual.pk, ["Yes", "No"])
    assert vote.created_by_id == world.user(who).pk
    assert effects.audit("vote.created")[-1].actor_id == world.user(who).pk


B_VOTING_REFUSED = [*B_HOMEOWNERS, *B_HOUSEHOLD, "manager", "auditor", "sysadmin", "former_owner"]


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", B_VOTING_REFUSED)
def test_b_everyone_but_the_board_gets_403_creating_votes_elections_and_surveys(
    world, as_, effects, who
):
    from governance.models import Election, Survey, Vote

    annual = _b_annual(world)
    c = as_(who)
    effects.mark()
    assert c.get(reverse("voting_manage")).status_code == 403
    assert c.post(reverse("votes"), _b_vote_form("X (persona)", annual)).status_code == 403
    assert c.post(reverse("elections"), {"title": "X (persona)", "seats": 1}).status_code == 403
    assert c.post(reverse("surveys"), {"title": "X (persona)"}).status_code == 403
    assert _b_count(Vote, title="X (persona)") == 0
    assert _b_count(Election, title="X (persona)") == 0
    assert _b_count(Survey, title="X (persona)") == 0
    assert _b_audited(effects) == []
    # Former owners and the sysadmin (no owner data) do not read the Voting page either.
    expected = 403 if who in ("sysadmin", "former_owner") else 200
    assert c.get(reverse("voting")).status_code == expected


B_PROXY_GIVERS = [
    "president",
    "sole_owner",
    "joint_b",
    "mixed_joint",
    "two_lots",
    "paper_owner",
    "phone_only",
]


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", B_PROXY_GIVERS)
def test_b_owner_gives_a_proxy_from_voting_for_the_coming_owners_meeting(world, as_, who):
    from core.scoping import system_access
    from governance.models import Proxy

    annual = _b_annual(world)
    _b_meeting(world, title="Board meeting (persona)")
    html = as_(who).get(reverse("voting")).content.decode()
    assert f"{reverse('meeting_detail', args=[annual.pk])}#proxy" in html
    lot = world[who].lot
    response = as_(who).post(
        reverse("proxy_grant", args=[annual.pk]),
        {"lot": lot.pk, "holder": world["secretary"].person.pk},
    )
    assert response.status_code == 302
    with system_access("persona: proxy"):
        proxy = Proxy.objects.get(meeting=annual, lot=lot)
    assert (proxy.grantor_id, proxy.holder_id, proxy.revoked_at) == (
        world[who].person.pk,
        world["secretary"].person.pk,
        None,
    )
    assert "Change your proxy for Annual owners" in as_(who).get(reverse("voting")).content.decode()


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["tenant", "authorized", "view_only", "manager", "auditor"])
def test_b_people_without_a_home_vote_see_no_proxy_and_get_403_giving_one(world, as_, who):
    from governance.models import Proxy

    annual = _b_annual(world)
    lot = world["joint_a"].lot if who in ("authorized", "view_only") else world["sole_owner"].lot
    assert b"#proxy" not in as_(who).get(reverse("voting")).content
    response = as_(who).post(
        reverse("proxy_grant", args=[annual.pk]),
        {"lot": lot.pk, "holder": world["secretary"].person.pk},
    )
    assert response.status_code == 403
    assert _b_count(Proxy, meeting=annual) == 0


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", [*B_HOMEOWNERS, *B_HOUSEHOLD, "manager", "auditor"])
def test_b_written_consents_are_403_for_everyone_but_the_board(world, as_, who):
    from governance.models import AgendaItem

    c = as_(who)
    assert c.get(reverse("consents")).status_code == 403
    # The old form posted to it would put a resolution on the board agenda: refused.
    response = c.post(reverse("consents"), {"title": "Consent (persona)", "text": "Resolved."})
    assert response.status_code == 403
    assert _b_count(AgendaItem, title="Consent (persona)") == 0
    html = c.get(reverse("resolutions")).content.decode()
    assert "Written consents" not in html


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["secretary", "manager"])
def test_b_secretary_or_manager_uploads_the_minutes_from_the_meeting_page(world, as_, who):
    from core.scoping import system_access
    from documents.models import Document
    from documents.tests.helpers import pdf
    from governance import services as governance

    m = _b_meeting(world, title="Board meeting (persona)")
    governance.set_meeting_status(m, "held", actor=world.user("president"))  # scene
    url = reverse("meeting_action", args=[m.pk, "minutes"])
    assert as_(who).post(url, {"how": "upload", "file": pdf()}).status_code == 302
    m.refresh_from_db()
    with system_access("persona: minutes"):
        doc = Document.objects.get(pk=m.minutes_document_id)
    assert (doc.category, doc.visibility) == ("minutes", "owners")
    assert doc.title.startswith("Minutes: Board meeting")
    assert doc.title in as_("sole_owner").get(reverse("documents")).content.decode()
    again = as_(who).post(url, {"how": "upload", "file": pdf()})
    assert again.status_code == 200 and b"already attached" in again.content


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", ["sole_owner", "tenant", "arc_reviewer", "auditor"])
def test_b_others_get_403_uploading_minutes(world, as_, who):
    from documents.tests.helpers import pdf
    from governance import services as governance

    m = _b_meeting(world, title="Board meeting (persona)")
    governance.set_meeting_status(m, "held", actor=world.user("president"))  # scene
    url = reverse("meeting_action", args=[m.pk, "minutes"])
    assert as_(who).post(url, {"how": "upload", "file": pdf()}).status_code == 403
    m.refresh_from_db()
    assert m.minutes_document_id is None


# The vote rules' citation: not a value of the rule, so not a matrix variant (local cases) ----


@pytest.mark.scenario("governance.voting_page", persona="president")
@pytest.mark.parametrize("citation", ["Bylaws 2.6 (persona)", "DEMO - replace"])
def test_b_variant_a_vote_rule_citing_demo_data_warns_the_board_and_never_owners(
    world, as_, citation
):
    from governance import services as governance

    _b_rule("vote.quorum_percent", "20", citation)
    vote = governance.create_vote(  # scene: the board's draft (the page is walked above)
        title="Repave the loop (persona)",
        kind="formal",
        options=["Yes", "No"],
        actor=world.user("president"),
    )
    url = reverse("vote_detail", args=[vote.pk])
    board = as_("president").get(url).content.decode()
    warned = citation.startswith("DEMO")
    assert ('data-testid="open-rule-warning"' in board) is warned
    assert ("rule-vote.quorum_percent" in board) is warned


# --- board.actions (0.68.0) ---------------------------------------------------------------------


@pytest.fixture
def b_renewals(world):
    """An insurance policy and a contract overdue for renewal by 200 days (scene)."""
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


def _b_set_aside(as_, who, kind, object_id, deadline, action, **extra):
    data = {"kind": kind, "object_id": object_id, "deadline": deadline.isoformat()}
    data.update({"action": action, **extra})
    return as_(who).post(reverse("renewal_set_aside"), data)


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", [*P.BOARD, "manager"])
def test_b_board_member_or_manager_marks_a_stale_policy_handled_and_it_leaves_my_items(
    world, as_, effects, b_renewals, who
):
    from core.my_items import items_for
    from core.scoping import system_access
    from documents.renewal_models import RenewalSetAside

    policy, _contract = b_renewals
    url = reverse("renewal_policy", args=[policy.pk])
    assert any(i.url == url for i in items_for(world.user("president")))
    effects.mark()
    response = _b_set_aside(
        as_, who, "policy", policy.pk, policy.ends_on, "handled", note="Renewed by phone"
    )
    assert response.status_code == 302
    with system_access("persona: set aside"):
        row = RenewalSetAside.objects.get(kind="policy", object_id=policy.pk)
    assert (row.by_id, row.note, row.until, row.action) == (
        world.user(who).pk,
        "Renewed by phone",
        None,
        "handled",
    )
    assert not any(i.url == url for i in items_for(world.user("president")))
    [event] = effects.audit("renewals.set_aside")
    assert event.actor_id == world.user(who).pk
    assert (event.metadata["action"], event.metadata["kind"]) == ("handled", "policy")
    assert "phone" not in str(event.metadata)


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_snoozes_a_stale_policy_for_90_days(world, as_, b_renewals, who):
    from core.scoping import system_access
    from documents import renewals
    from documents.renewal_models import RenewalSetAside

    policy, _contract = b_renewals
    response = _b_set_aside(as_, who, "policy", policy.pk, policy.ends_on, "snooze", days="90")
    assert response.status_code == 302
    with system_access("persona: snooze"):
        row = RenewalSetAside.objects.get(kind="policy", object_id=policy.pk)
    assert row.until == timezone.localdate() + datetime.timedelta(days=90)
    assert all(r.kind != "policy" for r in renewals.due())
    later = timezone.localdate() + datetime.timedelta(days=91)
    assert any(r.kind == "policy" for r in renewals.due(later))


@pytest.mark.scenario("board.actions", persona="manager")
def test_b_manager_gets_403_setting_a_contract_term_aside(world, as_, effects, b_renewals):
    from documents import renewals
    from documents.renewal_models import RenewalSetAside

    _policy, contract = b_renewals
    term = renewals.current_contract_term(contract)
    effects.mark()
    for action, extra in (("handled", {"note": "Ended"}), ("snooze", {"days": "60"})):
        response = _b_set_aside(
            as_, "manager", "contract", contract.pk, term.deadline, action, **extra
        )
        assert response.status_code == 403, action
    assert _b_count(RenewalSetAside, kind="contract", object_id=contract.pk) == 0
    assert effects.audit("renewals.set_aside") == []


@pytest.mark.scenario("board.actions", persona="director")
def test_b_director_snoozes_a_contract_term_and_the_row_cannot_be_changed(world, as_, b_renewals):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from documents import renewals
    from documents.renewal_models import RenewalSetAside

    _policy, contract = b_renewals
    term = renewals.current_contract_term(contract)
    response = _b_set_aside(
        as_, "director", "contract", contract.pk, term.deadline, "snooze", days="60"
    )
    assert response.status_code == 302
    with system_access("persona: append-only"):
        row = RenewalSetAside.objects.get(kind="contract", object_id=contract.pk)
        assert row.until == timezone.localdate() + datetime.timedelta(days=60)
        with pytest.raises(AppendOnlyError):
            RenewalSetAside.objects.filter(pk=row.pk).update(note="changed")
        with pytest.raises(AppendOnlyError):
            row.delete()
    row.refresh_from_db()
    assert (row.note, row.action) == ("", "snooze")
    assert _b_count(RenewalSetAside, kind="contract", object_id=contract.pk) == 1


B_ACTIONS_REFUSED = [*B_HOMEOWNERS, *B_HOUSEHOLD, "auditor", "sysadmin", "former_owner"]


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", B_ACTIONS_REFUSED)
def test_b_everyone_else_gets_403_setting_a_renewal_aside_and_on_decisions_waiting(
    world, as_, effects, b_renewals, who
):
    from documents.renewal_models import RenewalSetAside

    policy, _contract = b_renewals
    effects.mark()
    response = _b_set_aside(as_, who, "policy", policy.pk, policy.ends_on, "snooze", days="30")
    assert response.status_code == 403
    assert as_(who).get(reverse("decisions")).status_code == 403
    assert _b_count(RenewalSetAside, kind="policy", object_id=policy.pk) == 0
    assert _b_audited(effects) == []


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", P.BOARD)
def test_b_board_member_finds_a_written_consent_on_decisions_waiting(world, as_, who):
    sender = "president" if who != "president" else "secretary"
    item = _b_item(world, title="Adopt a pool policy (persona)", who=sender)
    _b_send_for_consent(as_, sender, item)
    response = as_(who).get(reverse("agenda_decisions"))
    assert response.status_code == 302 and response["Location"] == reverse("decisions")
    response = as_(who).get(reverse("decisions"))
    assert response.status_code == 200
    assert "Adopt a pool policy (persona)" in response.content.decode()


@pytest.mark.scenario("board.actions", persona="manager")
def test_b_manager_gets_403_on_decisions_waiting(world, as_, b_consent):
    from governance.models import BoardVote

    response = as_("manager").get(reverse("decisions"))
    assert response.status_code == 403
    assert "Adopt a parking policy" not in response.content.decode()
    assert _b_count(BoardVote, decision__item=b_consent) == 0


def _b_arc_in_review(world):
    """An ARC request in review (scene: the owner files, the manager accepts)."""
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
def test_b_arc_reviewer_gets_one_decision_panel_with_the_votes_so_far(world, as_):
    req = _b_arc_in_review(world)
    page = as_("arc_reviewer").get(reverse("arc_detail", args=[req.pk])).content.decode()
    panel = page.split('data-testid="arc-decision-panel"')[1].split("</section>")[0]
    assert 'data-testid="votes-so-far"' in panel and "you have not voted" in panel
    assert reverse("arc_decide", args=[req.pk, "decision"]) in panel


@pytest.mark.scenario("board.actions", persona="sole_owner")
def test_b_applicant_sees_no_decision_panel_or_votes(world, as_):
    req = _b_arc_in_review(world)
    page = as_("sole_owner").get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-decision-panel"' not in page
    assert 'data-testid="vote-tally"' not in page
    req.refresh_from_db()
    assert req.state == "in_review" and not req.decisions.exists()


# --- Nobody signed in: the workspace, Voting and the board actions ------------------------------


@pytest.mark.scenario("board.meeting_workspace")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_reaches_the_meeting_workspace(world, as_, who):
    m = _b_meeting(world, days=20)
    assert _b_signed_out(as_(who).get(reverse("meeting_detail", args=[m.pk])))
    assert _b_signed_out(as_(who).post(reverse("meeting_action", args=[m.pk, "notice"])))
    m.refresh_from_db()
    assert m.notice_sent_at is None


@pytest.mark.scenario("governance.voting_page")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_reaches_voting_or_creates_a_vote(world, as_, who):
    from governance.models import Vote

    annual = _b_annual(world)
    assert _b_signed_out(as_(who).get(reverse("voting")))
    assert _b_signed_out(as_(who).post(reverse("votes"), _b_vote_form("X (persona)", annual)))
    assert _b_count(Vote, title="X (persona)") == 0


@pytest.mark.scenario("board.actions")
@pytest.mark.parametrize("who", B_NOT_SIGNED_IN)
def test_b_nobody_signed_in_sets_a_renewal_aside_or_sees_decisions(world, as_, b_renewals, who):
    from documents.renewal_models import RenewalSetAside

    policy, _contract = b_renewals
    response = _b_set_aside(as_, who, "policy", policy.pk, policy.ends_on, "snooze", days="30")
    assert _b_signed_out(response)
    assert _b_signed_out(as_(who).get(reverse("decisions")))
    assert _b_count(RenewalSetAside, kind="policy", object_id=policy.pk) == 0


# --- board.agenda: one confirmation for several decisions (core/batch_decisions.py) ------------
# Since D168 (owner, 2026-12-01) the batch asks for no fresh check: it records whether one was
# there on each vote. The catalogue's "one fresh check ... the window expiring and asking again"
# predates D168; the scenarios walk today's rule (see the notes).


@pytest.fixture
def b_three_consents(world, as_):
    """Three policies the president sent for written consent through their pages."""
    from governance import agenda

    out = []
    for n in range(3):
        item = _b_item(world, title=f"Adopt policy {n} (persona)")
        assert _b_send_for_consent(as_, "president", item).status_code == 302
        out.append(agenda._open_consent(item))
    return out


def _b_batch_choices(decisions):
    return {
        f"choice_{decisions[0].pk}": "approve",
        f"choice_{decisions[1].pk}": "object",
        f"note_{decisions[1].pk}": "Too costly (persona)",
        f"choice_{decisions[2].pk}": "skip",
    }


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", ["treasurer", "secretary", "director"])
def test_b_board_member_approves_one_objects_to_one_and_skips_one_in_one_confirmation(
    world, as_, effects, b_three_consents, who
):
    from core.scoping import system_access
    from governance import agenda
    from governance.models import BoardVote

    d = b_three_consents
    c = as_(who)
    page = c.get(reverse("decisions")).content.decode()
    assert page.count('value="skip" checked') == 3  # nothing chosen by default
    response = c.post(reverse("decisions"), {"action": "review", **_b_batch_choices(d)})
    assert response.status_code == 302
    summary = c.get(response["Location"]).content.decode()
    assert "You are approving 1 and objecting to 1." in summary
    assert _b_count(BoardVote, person=world[who].person) == 0  # nothing until confirmed
    effects.mark()
    assert c.post(reverse("decisions"), {"action": "confirm"}).status_code == 302
    with system_access("persona: votes"):
        votes = {v.decision_id: v for v in BoardVote.objects.filter(person=world[who].person)}
    assert set(votes) == {d[0].pk, d[1].pk}
    assert (votes[d[0].pk].choice, votes[d[1].pk].choice) == ("approve", "object")
    assert votes[d[1].pk].note == "Too costly (persona)"
    signed = effects.audit("agenda.vote_signed")
    assert len(signed) == 2 and {e.actor_id for e in signed} == {world.user(who).pk}
    assert len(effects.audit("decisions.batch_submitted")) == 1
    assert "Too costly" not in str([e.metadata for e in effects.audit()])
    assert [x.pk for x in agenda.awaiting_signature(world.user(who))] == [d[2].pk]


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_secretary_submitting_no_choice_records_nothing(world, as_, effects, b_three_consents):
    from governance.models import BoardVote

    c = as_("secretary")
    effects.mark()
    assert c.post(reverse("decisions"), {"action": "review"}).status_code == 200
    all_skip = {f"choice_{x.pk}": "skip" for x in b_three_consents}
    response = c.post(reverse("decisions"), {"action": "review", **all_skip})
    assert "nothing is approved by default" in response.content.decode()
    assert _b_count(BoardVote, person=world["secretary"].person) == 0
    assert effects.audit("agenda.vote_signed") == []


@pytest.mark.scenario("board.agenda")
@pytest.mark.parametrize("who", ["manager", "auditor", "sole_owner", "committee_chair"])
def test_b_others_get_403_submitting_decisions(world, as_, effects, b_three_consents, who):
    from governance.models import BoardVote

    c = as_(who)
    effects.mark()
    choices = {f"choice_{x.pk}": "approve" for x in b_three_consents}
    assert c.post(reverse("decisions"), {"action": "review", **choices}).status_code == 403
    assert c.post(reverse("decisions"), {"action": "confirm"}).status_code == 403
    assert _b_count(BoardVote, decision__in=b_three_consents) == 0
    assert _b_audited(effects) == []


# The fresh check's age is a session state, not a setting: a local case.
@pytest.mark.scenario("board.agenda", persona="director")
@pytest.mark.parametrize("fresh", [True, False])
def test_b_variant_a_batch_records_whether_a_fresh_check_was_there(
    world, as_, b_three_consents, fresh
):
    from core import fresh_mfa
    from core.scoping import system_access
    from governance.models import BoardVote

    c = as_("director")
    if not fresh:
        session = c.session
        session[fresh_mfa.SESSION_KEY] = []  # the sign-in's check is long past
        session.save()
    choices = {f"choice_{x.pk}": "approve" for x in b_three_consents}
    c.post(reverse("decisions"), {"action": "review", **choices})
    response = c.post(reverse("decisions"), {"action": "confirm"})
    assert "reauthenticate" not in response["Location"]  # D168: never asked again
    with system_access("persona: votes"):
        flags = set(
            BoardVote.objects.filter(person=world["director"].person).values_list(
                "fresh_check", flat=True
            )
        )
    assert _b_count(BoardVote, person=world["director"].person) == 3
    assert flags == {fresh}


# --- board.agenda: the budget and the reserve plan through Send for board approval ---------------

B_FY = 2031  # a fiscal year no other scene uses


def _b_budget(world):
    """A balanced budget the treasurer prepared (scene: the finance area walks the budget pages)."""
    from ledger import budget_versions
    from ledger import services as ledger

    treasurer = world.user("treasurer")
    budget = ledger.create_budget(fiscal_year=B_FY, actor=treasurer)
    ledger.add_line(
        budget,
        kind="income",
        name="Assessments",
        annual_cents=1_000_000,
        income_source="assessments",
        actor=treasurer,
    )
    budget_versions.ensure_balanced(budget, actor=treasurer)
    return budget


def _b_source_item(source_key):
    """The item an area put on the board agenda (it appears when the board opens the agenda)."""
    from core.scoping import system_access
    from governance import agenda
    from governance.models import AgendaItem

    agenda.sync_sources()
    with system_access("persona: source item"):
        return AgendaItem.objects.get(source_key=source_key, state="proposed")


def _b_sign_with_the_worker(as_, effects, item, members=P.BOARD):
    """Each member signs on the page; what the adoption queues for the worker runs as the
    worker would once the request commits (as the unit suite's background_worker)."""
    from unittest import mock

    from core import background

    with mock.patch("core.background._defer", side_effect=background.execute):
        for k in members:
            _b_sign(as_, k, item)
        effects.flush()


@pytest.mark.scenario("board.agenda", persona="secretary")
def test_b_secretary_records_the_budget_adopted_at_the_meeting_with_one_objection(world, as_):
    from governance import agenda

    budget = _b_budget(world)
    meeting = _b_meeting(world, started=True)
    item = _b_source_item("budget")
    response = as_("secretary").post(
        reverse("agenda_item", args=[item.pk]),
        {"action": "send", "path": "meeting", "meeting": meeting.pk},
    )
    assert response.status_code == 302
    eligible, _excluded = agenda.voters(item)
    data = {"action": "record_votes", "people": [p.pk for p in eligible]}
    data.update({f"vote_{p.pk}": "approve" for p in eligible})
    data[f"vote_{world['director'].person.pk}"] = "object"
    as_("secretary").post(reverse("agenda_item", args=[item.pk]), data)
    item.refresh_from_db()
    budget.refresh_from_db()
    assert item.state == "recorded" and budget.status == "adopted"
    assert (item.resolution.votes_for, item.resolution.votes_against) == (3, 1)
    assert item.resolution.meeting_id == meeting.pk
    row = next(r for r in agenda.minutes_draft(meeting)["public"] if r["item"].pk == item.pk)
    assert row["decision"]["resolution"]["number"] == item.resolution.number


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_board_applies_the_reserve_plan_by_written_consent(world, as_, effects):
    from core import features
    from core.policy import SYSTEM
    from ledger import reserve_plan

    features.set_feature("reserves", True, actor=SYSTEM)
    reserve_plan.save_component(  # scene: the treasurer's reserve study
        name="Pond liner (persona)",
        category="stormwater",
        replacement_cost_cents=4_500_000,
        useful_life_years=20,
        remaining_life_years=3,
        actor=world.user("treasurer"),
    )
    before = reserve_plan.latest_snapshot()
    item = _b_source_item("reserve_plan")
    _b_send_for_consent(as_, "president", item)
    _b_sign_with_the_worker(as_, effects, item)
    item.refresh_from_db()
    assert item.state == "recorded" and item.resolution is not None
    after = reserve_plan.latest_snapshot()
    assert after is not None and after != before
    from core.scoping import system_access
    from governance import agenda
    from governance.models import AgendaItem

    agenda.sync_sources()
    with system_access("persona: no new item"):
        assert not AgendaItem.objects.filter(source_key="reserve_plan", state="proposed").exists()


# --- board.agenda: the governance calendar and the consent reminder (dates passed in) -----------

B_TODAY = datetime.date(2026, 11, 29)  # FY2027 starts Jan 1: adoption due Dec 2


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_governance_calendar_adds_the_budget_adoption_once_per_cycle(world, as_):
    from core.append_only import AppendOnlyError
    from core.scoping import system_access
    from governance import govcal
    from governance.models import AgendaItem, GovernanceTopicCycle

    assert govcal.sync(B_TODAY) >= 1  # the daily job, run for a given day
    with system_access("persona: govcal"):
        item = AgendaItem.objects.get(source_key="govcal:budget_adoption")
    assert item.due_on == datetime.date(2026, 12, 2) and "FY2027" in item.title
    assert "5302" in item.description  # the statute the topic cites
    assert govcal.sync(B_TODAY) == 0
    assert _b_count(GovernanceTopicCycle, topic="budget_adoption") == 1
    with (
        system_access("persona: append-only"),
        pytest.raises((AppendOnlyError, PermissionError)),
    ):
        GovernanceTopicCycle.objects.first().delete()
    page = as_("president").get(reverse("agenda_item", args=[item.pk])).content.decode()
    assert "FY2027" in page
    assert as_("sole_owner").get(reverse("agenda_item", args=[item.pk])).status_code == 404


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_members_who_have_not_signed_are_reminded_two_days_before_the_deadline_once(
    world, as_, effects
):
    from core.my_items import items_for
    from governance import agenda

    item = _b_item(world, title="Adopt a sign-in policy (persona)")
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    _b_sign(as_, "president", item)
    effects.mark()
    assert agenda.send_reminders(decision.closes_at - datetime.timedelta(days=6)) == 0
    assert agenda.send_reminders(decision.closes_at - datetime.timedelta(days=1)) == 1
    reminded = sorted(a for m in effects.emails for a in m.to)
    assert reminded == sorted(world[k].email for k in ("treasurer", "secretary", "director"))
    for m in effects.emails:
        assert "Adopt a sign-in policy (persona)" in m.subject
        assert "1 approved and 0 objected" in m.body
        assert f"/board/agenda/{item.pk}/" in m.body
    assert agenda.send_reminders(decision.closes_at - datetime.timedelta(hours=12)) == 0
    titles = lambda k: [(i.area, i.title) for i in items_for(world.user(k))]  # noqa: E731
    assert ("Board agenda", "Adopt a sign-in policy (persona)") in titles("secretary")
    assert ("Board agenda", "Adopt a sign-in policy (persona)") not in titles("president")


# --- board.agenda: setup-mode written consents on a test system (D112 addendum) ----------------


@pytest.fixture
def b_seat_without_login(world):
    """A fifth board member seated today with no portal login (the owner without a login:
    an invited member who has not signed up). Scene, as the board's own page records it."""
    from community import services as community
    from community.models import SeatType
    from core.policy import SYSTEM

    community.record_board_seat(
        person=world["sole_no_login"].person,
        seat_type=SeatType.OWNER_ELECTED,
        term_start=timezone.localdate(),
        actor=SYSTEM,
    )
    return world["sole_no_login"].person


# --- Settings variants (matrix.VARIANTS, set by the `variant` fixture as the president) ---------
# Local cases elsewhere in this file walk what the mechanism cannot express, each with a comment:
# quorum by check-ins, the age of the fresh check, a vote rule's citation, the deployment stage.


@pytest.mark.scenario("board.agenda", persona="director")
@variants.cases("board.agenda", group=0)
def test_b_variant_one_objection_lapses_a_unanimous_consent_and_passes_a_majority_one(
    world, as_, effects, variant
):
    from core.scoping import system_access
    from governance.models import BoardDecisionResult

    majority = variant["rule:board.action_without_meeting"] == "majority"
    _b_meeting(world)  # where a lapsed consent goes
    item = _b_item(world)
    _b_send_for_consent(as_, "president", item)
    _b_sign(as_, "director", item, "object")
    for k in ("president", "treasurer", "secretary"):
        _b_sign(as_, k, item)
    item.refresh_from_db()
    with system_access("persona: result"):
        result = BoardDecisionResult.objects.get(decision__item=item)
    if majority:
        assert (result.outcome, result.approvals, result.objections) == ("adopted", 3, 1)
        assert item.state == "recorded" and "Majority written consent" in item.resolution.citation
    else:
        assert result.outcome == "lapsed"
        assert item.state == "sent" and item.resolution_id is None


@pytest.mark.scenario("board.agenda", persona="president")
@variants.cases("board.agenda", group=1)
def test_b_variant_a_written_consent_stays_open_for_the_consent_days_rule(world, as_, variant):
    from governance import agenda

    days = int(variant["rule:board.consent_days"])
    item = _b_item(world)
    before = timezone.now()
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    open_for = decision.closes_at - before
    low, high = datetime.timedelta(days=days - 1), datetime.timedelta(days=days + 1)
    assert low < open_for <= high


@pytest.mark.scenario("board.agenda", persona="president")
@variants.cases("board.agenda", group=2)
def test_b_variant_open_meeting_items_are_never_sent_for_written_consent(
    world, as_, effects, variant
):
    from governance.models import BoardDecision

    kinds = set(variant["rule:board.open_meeting_items"].split(","))
    policy = _b_item(world)
    _b_budget(world)
    budget = _b_source_item("budget")
    page = as_("president").get(reverse("agenda_item", args=[budget.pk])).content.decode()
    assert ('data-testid="open-meeting-only"' in page) is ("budget" in kinds)
    for item, kind in ((policy, "policy"), (budget, "budget")):
        _b_send_for_consent(as_, "president", item)
        sent = _b_count(BoardDecision, item=item, path="consent")
        assert sent == (0 if kind in kinds else 1), kind
    if "policy" in kinds:  # refused: a meeting is still offered
        meeting = _b_meeting(world)
        as_("president").post(
            reverse("agenda_item", args=[policy.pk]),
            {"action": "send", "path": "meeting", "meeting": meeting.pk},
        )
        policy.refresh_from_db()
        assert policy.meeting_id == meeting.pk


@pytest.mark.scenario("board.agenda", persona="treasurer")
@variants.cases("board.agenda", group=2, where={"rule:board.open_meeting_items": ("none",)})
def test_b_board_adopts_the_budget_by_written_consent_and_the_owners_notice_waits_for_approval(
    world, as_, effects, variant
):
    from comms import owner_comms
    from ledger import services as ledger

    budget = _b_budget(world)
    item = _b_source_item("budget")
    assert f"Adopt the FY{B_FY} budget" in item.title and "income $10,000.00" in item.motion_text
    _b_send_for_consent(as_, "treasurer", item)
    effects.mark()
    _b_sign_with_the_worker(as_, effects, item)
    item.refresh_from_db()
    budget.refresh_from_db()
    assert item.state == "recorded" and budget.status == "adopted"
    assert item.resolution.votes_for == 4
    assert "Unanimous written consent" in item.resolution.citation
    # 0.83.0: the adopted-budget notice is drafted; nothing reaches owners until approved.
    status = ledger.budget_notice_status(budget, "adopted")
    assert status["state"] == "waiting"
    assert [m for k in P.EMAIL_OWNERS if k not in P.BOARD for m in effects.emailed(k)] == []
    comm = status["communication"]
    # The manager reads the notice but never approves it.
    assert _b_approve(as_, "manager", comm).status_code == 403
    assert owner_comms.status(comm).state == owner_comms.WAITING
    approver = next(k for k in ("secretary", "treasurer") if world.user(k).pk != comm.drafted_by_id)
    assert _b_approve(as_, approver, comm).status_code == 302
    assert owner_comms.status(comm).state == owner_comms.SENT
    owner_comms.deliver_now(comm)
    for key in P.EMAIL_OWNERS:
        [mail] = [m for m in effects.emailed(key) if m.body.startswith(comm.body)]
        assert str(B_FY) in mail.subject, key
    for key in P.PAPER_OWNERS:
        assert effects.letters_for(key), key


@pytest.mark.scenario("board.agenda", persona="president")
@variants.cases("board.agenda", group=3)
def test_b_variant_a_lead_time_of_0_switches_a_governance_topic_off(world, variant):
    from governance import govcal
    from governance.models import AgendaItem

    on = variant["rule:govcal.budget_adoption_days"] != "0"
    govcal.sync(B_TODAY)  # the daily job, run for a given day
    assert _b_count(AgendaItem, source_key="govcal:budget_adoption") == (1 if on else 0)


@pytest.mark.scenario("board.agenda", persona="president")
@variants.cases("board.agenda", group=4)
def test_b_variant_setup_mode_consent_is_signed_by_the_members_with_a_login(
    world, as_, effects, settings, b_seat_without_login, variant
):
    from governance import agenda

    on = variant["setup_mode"] == "on"
    settings.SEED_DEMO_ALLOWED = True  # a test system (local stage)
    settings.DEPLOYMENT_STAGE = "local"
    item = _b_item(world, title="Adopt a pond policy (persona)")
    effects.mark()
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    [sent] = effects.audit("agenda.sent")
    if on:
        assert decision.setup_seated == 5 and len(decision.eligible) == 4
        assert b_seat_without_login.pk not in decision.eligible
        assert sent.metadata["setup_mode"] is True and sent.metadata["seated"] == 5
    else:
        assert decision.setup_seated == 0 and b_seat_without_login.pk in decision.eligible
    for k in P.BOARD:
        _b_sign(as_, k, item)
    item.refresh_from_db()
    if on:
        assert item.state == "recorded"
        assert "in initial setup mode on a test system" in item.resolution.citation
        assert "(4 of 5 seated)" in item.resolution.citation
    else:  # every seated member signs: the one without a login has not
        assert item.state == "voting" and item.resolution_id is None


@pytest.mark.scenario("board.agenda", persona="president")
def test_b_production_setup_mode_still_needs_every_seated_member(
    world, as_, settings, b_seat_without_login
):
    """The deployment stage is not a matrix setting (local case): on production, setup mode
    changes nothing for written consents."""
    from core import setup_mode
    from governance import agenda

    for k in P.BOARD:
        as_(k)  # signed in before the stage changes
    settings.SEED_DEMO_ALLOWED = False
    settings.DEPLOYMENT_STAGE = "production"
    setup_mode.start(reason="fresh install (persona)")
    item = _b_item(world, title="Adopt a pond policy (persona)")
    _b_send_for_consent(as_, "president", item)
    decision = agenda._open_consent(item)
    assert decision.setup_seated == 0 and b_seat_without_login.pk in decision.eligible
    for k in P.BOARD:
        _b_sign(as_, k, item)
    item.refresh_from_db()
    assert item.state == "voting" and item.resolution_id is None


@pytest.mark.scenario("board.meeting_workspace", persona="secretary")
@variants.cases("board.meeting_workspace", group=0)
def test_b_variant_the_security_level_sets_how_many_board_members_approve_a_notice(
    world, as_, effects, variant
):
    from comms import owner_comms

    approvals = 2 if variant["security_level"] == "high" else 1
    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "manager", m)
    effects.mark()
    _b_approve(as_, "secretary", comm)
    st = owner_comms.status(comm)
    assert st.need == approvals
    if approvals == 2:
        assert st.state == owner_comms.WAITING and effects.mailings == []
        _b_approve(as_, "secretary", comm)  # the same member twice counts once
        assert owner_comms.status(comm).state == owner_comms.WAITING
        _b_approve(as_, "director", comm)
    assert owner_comms.status(comm).state == owner_comms.SENT
    complete = [e.metadata["complete"] for e in effects.audit("owner_comm.approved")]
    assert complete == [False] * (approvals - 1) + [True]


@pytest.mark.scenario("board.meeting_workspace", persona="president")
@variants.cases("board.meeting_workspace", group=1)
def test_b_variant_the_notice_step_shows_the_notice_days_rule_and_its_citation(world, as_, variant):
    days = variant["rule:meeting.owner_notice_days"]
    m = _b_meeting(world, days=30)
    html = as_("president").get(reverse("meeting_detail", args=[m.pk])).content.decode()
    assert f"Owners must get notice at least {days} days before the meeting" in html
    assert "Persona suite variant (fictional)" in html  # the rule's citation


@pytest.mark.scenario("board.meeting_workspace", persona="sole_owner")
@variants.cases("board.meeting_workspace", group=2, target="sole_owner")
def test_b_variant_the_notice_follows_the_owners_email_or_paper_choice(
    world, as_, effects, variant
):
    from comms import owner_comms

    by_email = variant["delivery"] == "email"
    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "president", m)
    _b_approve(as_, "secretary", comm)
    owner_comms.deliver_now(comm)
    assert len(effects.emailed("sole_owner")) == (1 if by_email else 0)
    assert bool(effects.letters_for("sole_owner")) is not by_email


@pytest.mark.scenario("board.meeting_workspace", persona="secretary")
@variants.cases("board.meeting_workspace", group=3)
def test_b_variant_the_pre_launch_mail_hold_keeps_the_notice_from_owners(
    world, as_, effects, variant
):
    from comms import owner_comms
    from comms.models import HeldMessage

    held = variant["mail_hold"] == "held"
    m = _b_meeting(world, days=20)
    comm = _b_draft_notice(as_, "president", m)
    _b_approve(as_, "secretary", comm)
    held_before = _b_count(HeldMessage)
    owner_comms.deliver_now(comm)  # the worker's run, where the hold applies
    owners = [k for k in P.EMAIL_OWNERS if k not in P.BOARD]
    owner_mail = [m for k in owners for m in effects.emailed(k)]
    for k in P.BOARD:  # board members are never held
        assert len(effects.emailed(k)) == 1, k
    if held:
        assert owner_mail == [] and _b_count(HeldMessage) > held_before
    else:
        assert len(owner_mail) == len(owners) and _b_count(HeldMessage) == held_before


@pytest.mark.scenario("governance.voting_page", persona="president")
@variants.cases("governance.voting_page")
def test_b_variant_a_switched_off_voting_feature_takes_its_address_away(
    world, as_, effects, variant
):
    from governance.models import AgendaItem, Election, Survey, Vote

    [(name, value)] = variant.state.items()
    feature, on = name.split(":", 1)[1], value == "on"
    annual = _b_annual(world)
    today = timezone.localdate()
    c = as_("president")
    effects.mark()
    if feature == "consents":
        data = {"title": "Consent (persona)", "text": "Resolved, a fence policy."}
        response = c.post(reverse("consents"), data)
        assert response.status_code == (302 if on else 404)
        assert _b_count(AgendaItem, title="Consent (persona)") == (1 if on else 0)
        return
    data, model = {
        "votes": (_b_vote_form("Feature (persona)", annual), Vote),
        "elections": (
            {
                "title": "Feature (persona)",
                "seats": 2,
                "term_years": 2,
                "meeting": annual.pk,
                "nominations_close_at": (
                    timezone.localtime() + datetime.timedelta(days=3)
                ).strftime("%Y-%m-%dT%H:%M"),
            },
            Election,
        ),
        "surveys": (
            {
                "title": "Feature (persona)",
                "audience": "owners",
                "opens_on": today.isoformat(),
                "closes_on": (today + datetime.timedelta(days=14)).isoformat(),
            },
            Survey,
        ),
    }[feature]
    response = c.post(reverse(feature), data)
    assert response.status_code == (302 if on else 404)
    assert _b_count(model, title="Feature (persona)") == (1 if on else 0)
    if not on:
        assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("board.actions", persona="president")
@variants.cases("board.actions")
def test_b_variant_renewals_switched_off_take_the_set_aside_address_away(
    world, as_, b_renewals, variant
):
    from documents.renewal_models import RenewalSetAside

    on = variant.on("feature:renewals")
    policy, _contract = b_renewals
    response = _b_set_aside(
        as_, "president", "policy", policy.pk, policy.ends_on, "snooze", days="30"
    )
    assert response.status_code == (302 if on else 404)
    assert _b_count(RenewalSetAside, kind="policy", object_id=policy.pk) == (1 if on else 0)
