"""Governance area scenarios (B084, part D), walked as the personas each
concerns through the real pages, signed in with password and authenticator
code (fresh checks from that real session):

* ``election.nominations`` (nominations_060): nominating, the nominee's email
  and My item, accepting and declining, nobody answering for someone else, a
  board member who stands recused (D65/D87), the nominations close date.
* ``vote.paper_notices`` (nominations_060): the Paper mail batch for homes no
  ballot email reaches, its printed letter, who is asked to send it, and the
  co-owner told an election ballot was cast.
* ``resolution.reads`` and ``resolution.daily_summary`` (resolutions_read_060).
* ``contact.staff_change`` and ``transfer.sellers_notice`` (followups_059).
* ``reimbursement.claim`` (claims_044).

Variants (owner 2026-12-08: settings that change behavior) are declared in
matrix.VARIANTS and walked with ``@variants.cases`` (the ``variant`` fixture
sets each state through the real service as the president and reads it back):
security level High/Medium/Low; the features elections, reimbursements and
summary_paper on/off; the governing rule reimbursement.second_approval_cents;
the paper owner's notice delivery; the pre-launch mail hold; setup mode. Two
states the fixture cannot express stay local, each with a comment: a
nominations close date set or not (a field of the election, not a setting),
and the weekly-digest reader (a person's own preference, not a setting).

The clock is frozen for each test (``d_clock``), so dates and "once a day"
never straddle a midnight or a minute while the test runs. Services are called
directly only for set-up or where no page exists; each such place says so.
Email assertions check facts (recipients, names, titles, links, dates), not
tone wording (a wording pass is due in 0.85.0)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P
from regression.scenarios import variants

pytestmark = pytest.mark.django_db

# Probed per persona on 0.83.0 (notes_d.md has the decision table).
D_NOT_OWNERS_403 = ["manager", "auditor", "sysadmin", "former_owner", "tenant", "authorized"]
D_NOT_BOARD_403 = [
    "manager",
    "auditor",
    "sysadmin",
    "arc_reviewer",
    "committee_chair",
    "two_lots",
    "joint_a",
    "paper_owner",
    "phone_only",
    "buyer",
    "former_owner",
    "tenant",
    "authorized",
    "view_only",
]
D_CLAIMANTS = ["committee_chair", "committee_member", "other_committee", *P.BOARD]
D_NOT_CLAIMANTS_403 = [
    "manager",
    "auditor",
    "sysadmin",
    "arc_reviewer",
    "sole_owner",
    "joint_a",
    "two_lots",
    "phone_only",
    "paper_owner",
    "buyer",
    "joint_b",
    "mixed_sole",
    "mixed_joint",
    "autopay_owner",
    "credit_owner",
    "arrears_owner",
    "former_owner",
    "tenant",
    "authorized",
    "view_only",
]


# --- Shared helpers and fixtures ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def d_clock(world):
    """Freeze the clock at the moment the test starts (after the world is
    built): what the test reads as now and today cannot move under it."""
    import time_machine

    with time_machine.travel(timezone.now(), tick=False) as traveller:
        yield traveller


def _d_sys(reason="persona area d"):
    from core.scoping import system_access

    return system_access(reason)


def _d_to_sign_in(response) -> bool:
    return response.status_code == 302 and response["Location"].startswith(reverse("account_login"))


def _d_titles(world, who):
    from core import my_items

    return [i.title for i in my_items.items_for(world.user(who))]


def _d_feature(key, on):
    from core import features
    from core.policy import SYSTEM

    features.set_feature(key, on, actor=SYSTEM)


def _d_when(dt):
    return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M")


def _d_held():
    from comms.models import HeldMessage

    with _d_sys():
        return HeldMessage.objects.count()


# --- 1. Board nominations (nominations_060) ----------------------------------------------------


@pytest.fixture
def d_election(world, d_clock):
    """Set-up (the Voting page's New election is governance_streamline's):
    an election at the annual meeting, nominations closing in five days."""
    from governance import elections
    from governance import services as gov

    president = world.user("president")
    meeting = gov.create_meeting(
        title="Annual meeting (persona)",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=president,
    )
    return elections.create_election(
        title="2027 board election (persona)",
        seats=2,
        meeting=meeting,
        nominations_close_at=timezone.now() + datetime.timedelta(days=5),
        actor=president,
    )


def _d_candidates(election):
    from governance.models import Candidate

    with _d_sys():
        return list(Candidate.objects.filter(election=election).order_by("id"))


def _d_candidate(election, world, who):
    from governance.models import Candidate

    with _d_sys():
        return Candidate.objects.get(election=election, person=world[who].person)


def _d_nominated(world, election, nominee, by):
    """Set-up: a nomination already made (the page is walked in its own test)."""
    from governance import elections

    return elections.nominate(election, person=world[nominee].person, actor=world.user(by))


def _d_post(as_, who, election, action, data=None):
    return as_(who).post(reverse("election_action", args=[election.pk, action]), data or {})


D_NOMINATORS = [k for k in P.OWNER_LOGINS if k != "credit_owner"]


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", D_NOMINATORS)
def test_d_an_owner_nominates_another_owner_who_is_emailed_and_asked_on_my_items(
    world, as_, effects, d_election, who
):
    from governance import elections

    response = _d_post(
        as_,
        who,
        d_election,
        "nominate",
        {"person": world["credit_owner"].person.pk, "statement": "Knows the budget"},
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("election_detail", args=[d_election.pk])
    [cand] = _d_candidates(d_election)
    assert cand.person_id == world["credit_owner"].person.pk
    assert cand.nominated_by_id == world.user(who).pk
    assert (cand.accepted, cand.withdrawn, cand.statement) == (False, False, "Knows the budget")
    # One email, to the nominee only, with the facts of the nomination.
    [msg] = effects.emails
    assert msg.to == [world["credit_owner"].email]
    assert "nominat" in msg.subject.lower()
    for fact in (
        world[who].person.display_name,
        "2027 board election (persona)",
        "Annual meeting (persona)",
        "Knows the budget",
        elections._when(d_election.nominations_close_at),
        reverse("election_detail", args=[d_election.pk]),
    ):
        assert fact in msg.body, fact
    [event] = effects.audit("election.nominated")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {
        "person_id": world["credit_owner"].person.pk,
        "candidate_id": cand.pk,
        "emailed": True,
    }
    # The nominee is asked on My items, due when nominations close.
    from core import my_items

    [item] = [
        i
        for i in my_items.items_for(world.user("credit_owner"))
        if i.url.startswith(reverse("election_detail", args=[d_election.pk]))
    ]
    assert item.due == timezone.localdate(d_election.nominations_close_at)
    assert item.title not in _d_titles(world, who)


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["sole_owner", "arc_reviewer", "buyer", "director"])
def test_d_an_owner_who_nominates_themselves_is_accepted_and_nobody_is_emailed(
    world, as_, effects, d_election, who
):
    assert _d_post(as_, who, d_election, "nominate").status_code == 302
    [cand] = _d_candidates(d_election)
    assert cand.person_id == world[who].person.pk and cand.accepted is True
    assert effects.emails == []
    [event] = effects.audit("election.nominated")
    assert event.metadata["emailed"] is False


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", [*D_NOT_OWNERS_403, "view_only"])
def test_d_staff_tenants_contacts_and_former_owners_cannot_nominate_403(
    world, as_, effects, d_election, who
):
    response = _d_post(as_, who, d_election, "nominate", {"person": world["sole_owner"].person.pk})
    assert response.status_code == 403
    assert _d_candidates(d_election) == []
    assert effects.emails == [] and effects.audit("election.nominated") == []


@pytest.mark.scenario("election.nominations", persona="anonymous")
def test_d_a_visitor_who_is_not_signed_in_is_sent_to_sign_in_and_nominates_nobody(
    world, as_, d_election
):
    response = _d_post(
        as_, "anonymous", d_election, "nominate", {"person": world["sole_owner"].person.pk}
    )
    assert _d_to_sign_in(response)
    assert _d_candidates(d_election) == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_b", "mixed_sole", "paper_owner", "phone_only", "credit_owner"]
)
def test_d_the_nominee_accepts_and_the_nominator_is_emailed(world, as_, effects, d_election, who):
    cand = _d_nominated(world, d_election, who, "two_lots")
    effects.mark()
    response = _d_post(as_, who, d_election, "accept", {"candidate": cand.pk})
    assert response.status_code == 302
    cand.refresh_from_db()
    assert (cand.accepted, cand.withdrawn) == (True, False)
    [msg] = effects.emails
    assert msg.to == [world["two_lots"].email]
    assert "accept" in msg.subject.lower()
    assert world[who].person.display_name in msg.body + msg.subject
    [event] = effects.audit("election.candidate_accepted")
    assert event.actor_id == world.user(who).pk and event.metadata == {"candidate_id": cand.pk}
    assert not [t for t in _d_titles(world, who) if "nomination" in t.lower()]


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["joint_b", "mixed_joint", "paper_owner"])
def test_d_the_nominee_declines_leaves_the_ballot_and_the_nominator_is_emailed(
    world, as_, effects, d_election, who
):
    from governance import elections

    cand = _d_nominated(world, d_election, who, "two_lots")
    effects.mark()
    assert _d_post(as_, who, d_election, "withdraw", {"candidate": cand.pk}).status_code == 302
    cand.refresh_from_db()
    assert (cand.accepted, cand.withdrawn) == (False, True)
    assert not elections.ballot_candidates(d_election).filter(pk=cand.pk).exists()
    [msg] = effects.emails
    assert msg.to == [world["two_lots"].email] and "declin" in msg.subject.lower()
    [event] = effects.audit("election.candidate_declined")
    assert event.actor_id == world.user(who).pk and event.metadata["candidate_id"] == cand.pk


D_ANSWER_ACTIONS = ("accept", "withdraw", "remind")


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", D_NOT_BOARD_403)
@pytest.mark.parametrize("action", D_ANSWER_ACTIONS)
def test_d_nobody_but_the_nominee_or_the_board_answers_or_reminds_403(
    world, as_, effects, d_election, who, action
):
    """The nominator (two_lots), other owners, household contacts, a former
    owner and staff: 403, the nomination unchanged, nobody emailed."""
    cand = _d_nominated(world, d_election, "sole_owner", "two_lots")
    as_(who)  # signed in before the mark: only the step's own effects count
    effects.mark()
    response = _d_post(as_, who, d_election, action, {"candidate": cand.pk})
    assert response.status_code == 403
    cand.refresh_from_db()
    assert (cand.accepted, cand.withdrawn, cand.reminded_at) == (False, False, None)
    assert effects.emails == []
    # Nothing recorded about the election (a sysadmin's request is audited as such).
    assert [e.action for e in effects.audit() if e.action.startswith("election.")] == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_a_board_member_records_a_nominees_written_acceptance(
    world, as_, effects, d_election, who
):
    cand = _d_nominated(world, d_election, "sole_owner", "two_lots")
    effects.mark()
    assert _d_post(as_, who, d_election, "accept", {"candidate": cand.pk}).status_code == 302
    cand.refresh_from_db()
    assert cand.accepted is True
    [msg] = effects.emails
    assert msg.to == [world["two_lots"].email]
    [event] = effects.audit("election.candidate_accepted")
    assert event.actor_id == world.user(who).pk


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize(
    ("who", "other"),
    [
        ("president", "treasurer"),
        ("treasurer", "secretary"),
        ("secretary", "director"),
        ("director", "president"),
    ],
)
def test_d_another_board_member_reminds_a_nominee_once_a_day(
    world, as_, effects, d_election, d_clock, who, other
):
    cand = _d_nominated(world, d_election, "sole_owner", "two_lots")
    effects.mark()
    assert _d_post(as_, who, d_election, "remind", {"candidate": cand.pk}).status_code == 302
    cand.refresh_from_db()
    assert cand.reminded_at == timezone.now()
    [msg] = effects.emails
    assert msg.to == [world["sole_owner"].email]
    assert "2027 board election (persona)" in msg.body
    [event] = effects.audit("election.nominee_reminded")
    assert event.actor_id == world.user(who).pk and event.metadata == {"candidate_id": cand.pk}
    # Within the day: refused, nobody emailed again (another board member too).
    d_clock.shift(datetime.timedelta(hours=23))
    effects.mark()
    _d_post(as_, other, d_election, "remind", {"candidate": cand.pk})
    assert effects.emails == [] and effects.audit("election.nominee_reminded") == []
    # A day later: allowed again.
    d_clock.shift(datetime.timedelta(hours=2))
    _d_post(as_, other, d_election, "remind", {"candidate": cand.pk})
    assert [m.to for m in effects.emails] == [[world["sole_owner"].email]]


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", P.BOARD)
@pytest.mark.parametrize("action", D_ANSWER_ACTIONS)
def test_d_a_board_member_who_stands_takes_no_step_for_another_nominee_and_is_audited(
    world, as_, effects, d_election, who, action
):
    """D65/D87: a live nomination keeps a board member from acting for the
    other nominees; the refusal is audited and nothing changes."""
    from core import conflicts

    _d_nominated(world, d_election, who, who)
    cand = _d_nominated(world, d_election, "sole_owner", "two_lots")
    effects.mark()
    response = _d_post(as_, who, d_election, action, {"candidate": cand.pk})
    assert response.status_code == 302  # back to the page with the reason
    cand.refresh_from_db()
    assert (cand.accepted, cand.withdrawn, cand.reminded_at) == (False, False, None)
    assert effects.emails == []
    [refusal] = effects.audit(conflicts.AUDIT_ACTION)
    assert refusal.actor_id == world.user(who).pk
    assert refusal.metadata["area"] == "election" and refusal.metadata["action"] == action


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["president", "director"])
def test_d_a_board_member_who_stands_cannot_open_voting_and_another_can(world, as_, effects, who):
    """Local variant (a field of the election, not a setting the variant fixture
    sets): no nominations close date, so voting may open at once."""
    from core import conflicts
    from governance import elections
    from governance.models import Election

    e = elections.create_election(  # set-up
        title="Special election (persona)", seats=1, actor=world.user("president")
    )
    _d_nominated(world, e, who, who)
    window = {
        "opens_at": _d_when(timezone.now() + datetime.timedelta(minutes=1)),
        "closes_at": _d_when(timezone.now() + datetime.timedelta(days=8)),
    }
    effects.mark()
    response = _d_post(as_, who, e, "open", window)
    assert response.status_code == 200  # the form again, with the reason
    with _d_sys():
        assert Election.objects.get(pk=e.pk).state == "nominations"
    [refusal] = effects.audit(conflicts.AUDIT_ACTION)
    assert refusal.metadata["action"] == "open" and refusal.actor_id == world.user(who).pk
    other = "treasurer"
    assert _d_post(as_, other, e, "open", window).status_code == 302
    with _d_sys():
        assert Election.objects.get(pk=e.pk).state == "voting"


@pytest.mark.scenario("election.nominations", persona="treasurer")
def test_d_voting_cannot_open_before_the_nominations_close_date(world, as_, effects, d_election):
    """Local variant (a field of the election, not a setting): a nominations
    close date set five days ahead."""
    from governance.models import Election

    _d_nominated(world, d_election, "sole_owner", "sole_owner")
    response = _d_post(
        as_,
        "treasurer",
        d_election,
        "open",
        {
            "opens_at": _d_when(timezone.now() + datetime.timedelta(minutes=1)),
            "closes_at": _d_when(timezone.now() + datetime.timedelta(days=8)),
        },
    )
    assert response.status_code == 200
    with _d_sys():
        assert Election.objects.get(pk=d_election.pk).state == "nominations"
    assert effects.audit("election.voting_opened") == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_a_board_member_moves_the_nominations_close_later_and_live_nominees_are_emailed(
    world, as_, effects, d_election, who
):
    from governance.models import Election

    _d_nominated(world, d_election, "joint_a", "two_lots")
    declined = _d_nominated(world, d_election, "credit_owner", "two_lots")
    from governance import elections

    elections.withdraw_candidate(declined, actor=world.user("credit_owner"))  # set-up
    effects.mark()
    later = timezone.now() + datetime.timedelta(days=9)
    response = _d_post(
        as_, who, d_election, "nominations", {"nominations_close_at": _d_when(later)}
    )
    assert response.status_code == 302
    with _d_sys():
        e = Election.objects.get(pk=d_election.pk)
    assert _d_when(e.nominations_close_at) == _d_when(later)
    assert e.nominations_extended_at == timezone.now()
    assert [m.to for m in effects.emails] == [[world["joint_a"].email]]
    assert elections._when(e.nominations_close_at) in effects.emails[0].body
    [event] = effects.audit("election.nominations_extended")
    assert event.actor_id == world.user(who).pk and event.metadata == {"nominees_told": 1}


@pytest.mark.scenario("election.nominations", persona="secretary")
def test_d_the_nominations_close_is_never_moved_earlier(world, as_, effects, d_election):
    from governance.models import Election

    before = d_election.nominations_close_at
    earlier = timezone.now() + datetime.timedelta(days=2)
    response = _d_post(
        as_, "secretary", d_election, "nominations", {"nominations_close_at": _d_when(earlier)}
    )
    assert response.status_code == 200
    with _d_sys():
        e = Election.objects.get(pk=d_election.pk)
    assert e.nominations_close_at == before and e.nominations_extended_at is None
    assert effects.emails == [] and effects.audit("election.nominations_extended") == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", D_NOT_BOARD_403)
def test_d_nobody_but_the_board_moves_the_nominations_close_403(
    world, as_, effects, d_election, who
):
    from governance.models import Election

    later = timezone.now() + datetime.timedelta(days=9)
    response = _d_post(
        as_, who, d_election, "nominations", {"nominations_close_at": _d_when(later)}
    )
    assert response.status_code == 403
    with _d_sys():
        assert Election.objects.get(pk=d_election.pk).nominations_extended_at is None
    assert effects.emails == []


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["president", "sole_owner"])
@variants.cases("election.nominations", group=0)
def test_d_the_election_pages_answer_only_while_elections_are_switched_on(
    world, as_, effects, d_election, who, variant
):
    """Variant: feature elections on (the nomination is recorded and the
    nominee emailed) and off (every election page is 404, nothing recorded)."""
    on = variant.on("feature:elections")
    client = as_(who)
    effects.mark()
    page = client.get(reverse("election_detail", args=[d_election.pk]))
    assert page.status_code == (200 if on else 404)
    response = _d_post(as_, who, d_election, "nominate", {"person": world["joint_a"].person.pk})
    assert response.status_code == (302 if on else 404)
    persons = [c.person_id for c in _d_candidates(d_election)]
    assert persons == ([world["joint_a"].person.pk] if on else [])
    assert [m.to for m in effects.emails] == ([[world["joint_a"].email]] if on else [])


@pytest.mark.scenario("election.nominations", persona="two_lots")
@pytest.mark.parametrize("nominee", ["sole_owner", "director"])
@variants.cases("election.nominations", group=1)
def test_d_a_nominee_email_is_held_during_the_mail_hold_unless_the_nominee_is_on_the_board(
    world, as_, effects, d_election, nominee, variant
):
    """Variant: the pre-launch mail hold (D173). The nomination is recorded in
    every state; while the hold is on (production stage) an owner's email is
    held and counted and a board member's goes out; off production, or once
    the board opens mail, both go out."""
    delivered = variant["mail_hold"] != "held" or nominee in P.BOARD
    before = _d_held()
    response = _d_post(
        as_, "two_lots", d_election, "nominate", {"person": world[nominee].person.pk}
    )
    assert response.status_code == 302
    assert [c.person_id for c in _d_candidates(d_election)] == [world[nominee].person.pk]
    assert bool(effects.emailed(nominee)) is delivered
    assert _d_held() == before + (0 if delivered else 1)


# --- 2. Paper voting notices (nominations_060) -------------------------------------------------


def _d_voting_batches():
    from comms.models import Mailing, MailingKind

    with _d_sys():
        return list(Mailing.objects.filter(kind=MailingKind.VOTING).order_by("id"))


def _d_window():
    return {
        "opens_at": _d_when(timezone.now() + datetime.timedelta(minutes=1)),
        "closes_at": _d_when(timezone.now() + datetime.timedelta(days=8)),
    }


@pytest.fixture
def d_vote(world):
    """Set-up: a formal vote drafted by the president (opening is walked)."""
    from governance import services as gov
    from governance.models import VoteKind

    return gov.create_vote(
        title="Repave the pond path (persona)",
        kind=VoteKind.FORMAL,
        options=["Yes", "No"],
        actor=world.user("president"),
    )


@pytest.fixture
def d_open_election(world, d_clock):
    """Set-up: an election with one accepted candidate, voting open."""
    from governance import elections

    president = world.user("president")
    e = elections.create_election(title="Special election (persona)", seats=1, actor=president)
    elections.nominate(e, person=world["credit_owner"].person, actor=world.user("credit_owner"))
    return elections.open_voting(
        e,
        opens_at=timezone.now(),
        closes_at=timezone.now() + datetime.timedelta(days=8),
        actor=president,
    )


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_opening_a_formal_vote_prepares_one_letter_for_each_home_no_ballot_email_reaches(
    world, as_, effects, d_vote, who
):
    """The home of the long-time owner without a login is reached through the
    board member on its deed, so only the paper owner without a login gets a
    letter."""
    response = as_(who).post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    assert response.status_code == 302
    [mailing] = _d_voting_batches()
    assert mailing.shared_values == {"vote_id": d_vote.pk}
    assert [g["lot"] for g in mailing.groups] == [world.lots["paper_no_login"].pk]
    assert [g["people"] for g in mailing.groups] == [[world["paper_no_login"].person.pk]]
    assert (mailing.homes_count, mailing.letters_count) == (1, 1)
    assert "Repave the pond path (persona)" in mailing.body
    [event] = effects.audit("vote.paper_notices_prepared")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {"kind": "vote", "homes": 1}


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", [*P.OWNERS, "household_no_login"])
def test_d_only_a_home_without_an_owner_login_gets_a_voting_notice_letter(world, as_, d_vote, who):
    """Per persona: the letter goes to a home no ballot email reaches (no
    current owner with a login and an email); every other home, and anyone
    not on a deed, gets none."""
    as_("president").post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    [mailing] = _d_voting_batches()
    people = {pid for g in mailing.groups for pid in g["people"]}
    assert (world[who].person.pk in people) is (who == "paper_no_login")


@pytest.mark.scenario("vote.paper_notices", persona="paper_owner")
@variants.cases("vote.paper_notices", target="paper_owner")
def test_d_the_paper_owners_notice_choice_does_not_give_them_a_voting_letter(
    world, as_, d_vote, variant
):
    """Variant: the paper owner's own notice choice, email or paper. A voting
    letter goes only to a home no ballot email reaches; the paper owner has a
    login, so their home gets the ballot email and no letter either way."""
    response = as_("president").post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    assert response.status_code == 302
    [mailing] = _d_voting_batches()
    assert world.lots["paper_owner"].pk not in [g["lot"] for g in mailing.groups]
    assert [g["lot"] for g in mailing.groups] == [world.lots["paper_no_login"].pk]


@pytest.mark.scenario("vote.paper_notices", persona="president")
def test_d_the_printed_voting_notice_names_the_owner_the_home_and_the_vote(world, as_, d_vote):
    from core.tests.pdftext import pdf_text

    as_("president").post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    [mailing] = _d_voting_batches()
    response = as_("president").get(reverse("paper_mail_letters", args=[mailing.pk]))
    assert response.status_code == 200 and response["Content-Type"] == "application/pdf"
    data = b"".join(response.streaming_content) if response.streaming else response.content
    text = pdf_text(data)
    assert world["paper_no_login"].person.display_name in text
    assert world.lots["paper_no_login"].street_address in text
    assert "Repave the pond path (persona)" in text


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", D_NOT_BOARD_403)
def test_d_nobody_but_the_board_opens_a_vote_and_no_batch_is_made_403(
    world, as_, effects, d_vote, who
):
    from governance.models import Vote

    response = as_(who).post(reverse("vote_action", args=[d_vote.pk, "open"]), _d_window())
    assert response.status_code == 403
    with _d_sys():
        assert Vote.objects.get(pk=d_vote.pk).status == "draft"
    assert _d_voting_batches() == [] and effects.audit("vote.paper_notices_prepared") == []


@pytest.mark.scenario("vote.paper_notices", persona="secretary")
def test_d_opening_an_election_prepares_its_own_batch(world, as_, effects):
    from governance import elections
    from governance.models import Election

    e = elections.create_election(  # set-up
        title="Special election (persona)", seats=1, actor=world.user("president")
    )
    elections.nominate(e, person=world["credit_owner"].person, actor=world.user("credit_owner"))
    assert (
        as_("secretary")
        .post(reverse("election_action", args=[e.pk, "open"]), _d_window())
        .status_code
        == 302
    )
    with _d_sys():
        assert Election.objects.get(pk=e.pk).state == "voting"
    [mailing] = _d_voting_batches()
    assert mailing.shared_values == {"election_id": e.pk}
    assert [g["lot"] for g in mailing.groups] == [world.lots["paper_no_login"].pk]
    assert "Special election (persona)" in mailing.body
    assert effects.audit("vote.paper_notices_prepared")[0].metadata == {
        "kind": "election",
        "homes": 1,
    }


D_SEND_ITEM = "Send the paper voting notices (1 home)"


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize(
    ("who", "asked"),
    [
        *((k, True) for k in P.BOARD),
        ("manager", True),  # the manager prints and mails Paper mail
        ("auditor", False),
        ("arc_reviewer", False),
        ("sysadmin", False),
        ("sole_owner", False),
        ("paper_owner", False),
        ("tenant", False),
    ],
)
def test_d_the_board_and_the_manager_are_asked_on_my_items_to_send_the_voting_notices(
    world, d_open_election, who, asked
):
    assert (D_SEND_ITEM in _d_titles(world, who)) is asked


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", ["president", "manager"])
def test_d_marking_the_voting_notices_mailed_records_it_and_clears_my_items(
    world, as_, effects, d_open_election, who
):
    from comms.models import MailingEvent

    [mailing] = _d_voting_batches()
    response = as_(who).post(
        reverse("paper_mail_mark", args=[mailing.pk]),
        {"mailed_on": timezone.localdate().isoformat()},
    )
    assert response.status_code == 302
    with _d_sys():
        [event] = MailingEvent.objects.filter(mailing=mailing)
    assert event.recorded_by_id == world.user(who).pk
    assert event.mailed_on == timezone.localdate()
    for key in ("president", "manager"):
        assert D_SEND_ITEM not in _d_titles(world, key)


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", ["auditor", "arc_reviewer", "sole_owner", "tenant"])
def test_d_people_who_do_not_send_paper_mail_cannot_mark_it_mailed_403(
    world, as_, d_open_election, who
):
    from comms.models import MailingEvent

    [mailing] = _d_voting_batches()
    response = as_(who).post(
        reverse("paper_mail_mark", args=[mailing.pk]),
        {"mailed_on": timezone.localdate().isoformat()},
    )
    assert response.status_code == 403
    with _d_sys():
        assert not MailingEvent.objects.filter(mailing=mailing).exists()
    assert D_SEND_ITEM in _d_titles(world, "president")


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize(("who", "other"), [("joint_a", "joint_b"), ("mixed_joint", "mixed_sole")])
def test_d_a_co_owners_election_ballot_emails_the_other_owner_without_the_choice(
    world, as_, effects, d_open_election, who, other
):
    cand = _d_candidate(d_open_election, world, "credit_owner")
    page = as_(who).get(reverse("election_detail", args=[d_open_election.pk])).content.decode()
    assert "data-confirm-extra=" in page  # the shared-home warning on the ballot
    effects.mark()
    response = _d_post(
        as_, who, d_open_election, "ballot", {"lot": world[who].lot.pk, "candidates": [cand.pk]}
    )
    assert response.status_code == 302
    assert effects.audit("election.ballot_cast")
    [msg] = effects.emails
    assert msg.to == [world[other].email]
    assert world[who].person.display_name in msg.body
    assert world["credit_owner"].person.display_name not in msg.body + msg.subject


@pytest.mark.scenario("vote.paper_notices", persona="sole_owner")
def test_d_a_sole_owners_election_ballot_emails_nobody(world, as_, effects, d_open_election):
    cand = _d_candidate(d_open_election, world, "credit_owner")
    effects.mark()
    _d_post(
        as_,
        "sole_owner",
        d_open_election,
        "ballot",
        {"lot": world["sole_owner"].lot.pk, "candidates": [cand.pk]},
    )
    assert effects.audit("election.ballot_cast")
    assert effects.emails == []


# --- 3. Unread resolutions (resolutions_read_060) ----------------------------------------------


@pytest.fixture
def d_resolution(world):
    """Set-up: a policy the secretary recorded today."""
    from governance import services as gov

    return gov.record_resolution(
        kind="policy",
        title="Quiet hours (persona)",
        text="Quiet hours (persona) text.",
        adopted_on=timezone.localdate(),
        actor=world.user("secretary"),
    )


def _d_reads(resolution):
    from governance.models import ResolutionRead

    with _d_sys():
        return sorted(
            ResolutionRead.objects.filter(resolution=resolution).values_list("user_id", flat=True)
        )


# Each login and the login whose badge must stay (a co-owner, a household
# member of the same account, a fellow board member or staff member).
D_READ_PARTNER = {
    "joint_a": "joint_b",
    "joint_b": "joint_a",
    "mixed_sole": "mixed_joint",
    "mixed_joint": "mixed_sole",
    "sole_owner": "tenant",
    "tenant": "sole_owner",
    "authorized": "view_only",
    "view_only": "authorized",
    "president": "treasurer",
    "treasurer": "president",
    "secretary": "director",
    "director": "secretary",
    "manager": "auditor",
    "auditor": "manager",
    "arc_reviewer": "sole_owner",
    "committee_chair": "committee_member",
    "committee_member": "committee_chair",
    "other_committee": "committee_chair",
    "two_lots": "sole_owner",
    "phone_only": "buyer",
    "buyer": "phone_only",
    "paper_owner": "sole_owner",
    "autopay_owner": "sole_owner",
    "credit_owner": "sole_owner",
    "arrears_owner": "sole_owner",
}


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize("who", sorted(D_READ_PARTNER))
def test_d_a_login_clears_its_own_new_badge_and_never_anyone_elses(world, as_, d_resolution, who):
    partner = D_READ_PARTNER[who]
    url = reverse("resolution_read", args=[d_resolution.pk])
    page = as_(who).get(reverse("resolutions")).content.decode()
    assert f'action="{url}"' in page and 'data-testid="resolution-unread"' in page
    response = as_(who).post(url, {"user": world.user(partner).pk})
    assert response["Location"] == f"{reverse('resolutions')}#res-{d_resolution.pk}"
    assert _d_reads(d_resolution) == [world.user(who).pk]
    assert f'action="{url}"' not in as_(who).get(reverse("resolutions")).content.decode()
    assert f'action="{url}"' in as_(partner).get(reverse("resolutions")).content.decode()


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize("who", ["sole_owner", "authorized"])
def test_d_clear_all_marks_every_new_resolution_for_that_login_only(world, as_, d_resolution, who):
    from governance import services as gov

    second = gov.record_resolution(  # set-up
        kind="policy",
        title="Fence height (persona)",
        text="Fence height (persona) text.",
        adopted_on=timezone.localdate(),
        actor=world.user("secretary"),
    )
    response = as_(who).post(reverse("resolutions_read_all"), {"all": "1"})
    assert response.status_code == 302
    assert _d_reads(d_resolution) == [world.user(who).pk] == _d_reads(second)


@pytest.mark.scenario("resolution.reads", persona="sole_owner")
def test_d_a_read_mark_is_never_changed_or_deleted(world, as_, d_resolution):
    """Append-only (model and trigger); no page edits a mark, so the model
    is tried directly."""
    from core.append_only import AppendOnlyError
    from governance.models import ResolutionRead

    as_("sole_owner").post(reverse("resolution_read", args=[d_resolution.pk]))
    with _d_sys():
        mark = ResolutionRead.objects.get(resolution=d_resolution)
    with pytest.raises(AppendOnlyError):
        mark.delete()
    with pytest.raises(AppendOnlyError):
        mark.save()
    assert _d_reads(d_resolution) == [world.user("sole_owner").pk]


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize("who", ["sysadmin", "former_owner"])
def test_d_a_login_without_community_pages_marks_nothing_404(world, as_, d_resolution, who):
    response = as_(who).post(reverse("resolution_read", args=[d_resolution.pk]))
    assert response.status_code == 404
    assert as_(who).get(reverse("resolutions")).status_code == 403
    assert _d_reads(d_resolution) == []


@pytest.mark.scenario("resolution.reads", persona="anonymous")
def test_d_a_visitor_not_signed_in_is_sent_to_sign_in_and_marks_nothing(as_, d_resolution):
    assert _d_to_sign_in(as_("anonymous").post(reverse("resolution_read", args=[d_resolution.pk])))
    assert _d_reads(d_resolution) == []


# --- 4. The owners' daily summary (resolutions_read_060) ---------------------------------------
# The summary is the worker's daily job (governance.tasks.resolution_summary): no page sends
# it, so the scenarios run ``resolution_summary.send_summaries`` as the worker does.


@pytest.fixture
def d_summary(world, d_clock):
    """The recorded start a day back, and two resolutions recorded today."""
    from governance import services as gov
    from governance.models import DailySummaryRun

    DailySummaryRun.objects.create(start=True, ran_at=timezone.now() - datetime.timedelta(days=1))
    return [
        gov.record_resolution(
            kind="resolution",
            title=title,
            text=f"{title} text.",
            adopted_on=timezone.localdate(),
            actor=world.user("secretary"),
        )
        for title in ("Pool hours (persona)", "Holiday lights (persona)")
    ]


def _d_run_summary():
    from governance import resolution_summary as summary

    return summary.send_summaries()


# Logins with an owner or account-contact role who may open Resolutions.
D_SUMMARY_EMAILED = [
    *(k for k in P.OWNER_LOGINS),
    "authorized",
    "view_only",
]
# A tenant is a household contact, not an account viewer: no summary (the
# notice of decisions goes to the owners and their account contacts).
D_SUMMARY_NOT = ["tenant", "manager", "auditor", "sysadmin", "former_owner", "unenrolled"]


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", D_SUMMARY_EMAILED)
def test_d_each_homeowner_login_gets_one_email_with_every_resolutions_link(
    world, effects, d_summary, who
):
    _d_run_summary()
    [msg] = effects.emailed(who)
    assert msg.to == [world[who].email]
    day = timezone.localdate()
    assert f"{day:%b} {day.day}, {day.year}" in msg.subject
    for r in d_summary:
        assert r.number in msg.body and r.title in msg.body
        assert reverse("resolution_open", args=[r.pk]) in msg.body
    assert "text." not in msg.body  # links only, never the resolution's text


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", D_SUMMARY_NOT)
def test_d_staff_former_owners_and_logins_without_a_second_factor_get_no_summary(
    world, effects, d_summary, who
):
    _d_run_summary()
    assert effects.emailed(who) == []


@pytest.mark.scenario("resolution.daily_summary", persona="sole_owner")
def test_d_a_second_run_the_same_day_emails_nobody_again(world, effects, d_summary):
    first = _d_run_summary()
    assert first["email"] == len(D_SUMMARY_EMAILED)
    effects.mark()
    assert _d_run_summary()["email"] == 0
    assert effects.emails == []


@pytest.mark.scenario("resolution.daily_summary", persona="paper_no_login")
@variants.cases("resolution.daily_summary", group=0)
def test_d_owners_without_email_get_the_days_resolutions_on_paper_only_with_summary_paper_on(
    world, effects, d_summary, variant
):
    """Variant: feature summary_paper on (the default) and off. The emails
    are the same either way."""
    from comms.models import Mailing
    from governance.models import DailySummaryPaper

    on = variant.on("feature:summary_paper")
    out = _d_run_summary()
    assert out["email"] == len(D_SUMMARY_EMAILED)
    with _d_sys():
        papers = list(DailySummaryPaper.objects.filter(object_id__in=[r.pk for r in d_summary]))
        mailings = list(Mailing.objects.filter(pk__in={p.mailing_id for p in papers}))
    if not on:
        assert out["paper"] == 0 and papers == [] and mailings == []
        return
    [mailing] = mailings
    people = sorted(pid for g in mailing.groups for pid in g["people"])
    assert people == sorted(world[k].person.pk for k in ("sole_no_login", "paper_no_login"))
    for r in d_summary:
        assert r.number in mailing.body
    assert out["paper"] == mailing.letters_count
    assert _d_run_summary()["paper"] == 0  # once per item


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize(
    ("who", "letter"),
    [
        ("sole_no_login", True),
        ("paper_no_login", True),
        ("household_no_login", False),
        ("paper_owner", False),
        ("sole_owner", False),
    ],
)
def test_d_only_owners_the_summary_email_cannot_reach_are_in_the_paper_batch(
    world, d_summary, who, letter
):
    """Per persona: owners without a login get the day's items on paper; the
    paper owner with a login was emailed the summary (the summary is not an
    official notice), so no letter; a household member is not an owner."""
    from comms.models import Mailing
    from governance.models import DailySummaryPaper

    _d_run_summary()
    with _d_sys():
        paper = DailySummaryPaper.objects.get(object_id=d_summary[0].pk)
        mailing = Mailing.objects.get(pk=paper.mailing_id)
    people = {pid for g in mailing.groups for pid in g["people"]}
    assert (world[who].person.pk in people) is letter


@pytest.mark.scenario("resolution.daily_summary", persona="sole_owner")
def test_d_a_weekly_digest_reader_gets_the_resolutions_in_the_digest_not_an_email(
    world, effects, d_summary
):
    """Local variant (a person's own preference, not a setting the variant
    fixture sets): the owner reads routine updates in the weekly digest."""
    from comms.models import DigestItem
    from community.models import ContactProfile

    with _d_sys():
        ContactProfile.objects.update_or_create(
            person=world["sole_owner"].person, defaults={"weekly_digest": True}
        )
    out = _d_run_summary()
    assert out["digest"] == 1
    assert effects.emailed("sole_owner") == []
    with _d_sys():
        links = sorted(
            DigestItem.objects.filter(user=world.user("sole_owner")).values_list("link", flat=True)
        )
    assert all(any(reverse("resolution_open", args=[r.pk]) in x for x in links) for r in d_summary)
    assert len(effects.emailed("joint_a")) == 1  # others still by email


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", ["president", "sole_owner"])
@variants.cases("resolution.daily_summary", group=1)
def test_d_the_summary_is_held_for_owners_only_while_the_mail_hold_is_on(
    world, effects, d_summary, who, variant
):
    """Variant: the pre-launch mail hold (D173): held, board members still
    get the summary and every owner's is held and counted; off production or
    opened, everyone gets it."""
    held = variant["mail_hold"] == "held"
    before = _d_held()
    _d_run_summary()
    delivered = not held or who in P.BOARD
    assert len(effects.emailed(who)) == (1 if delivered else 0)
    assert (_d_held() > before) is held


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize(
    ("who", "sees"),
    [*((k, True) for k in P.BOARD), ("sole_owner", False), ("tenant", False)],
)
def test_d_only_the_board_sees_when_owners_were_told(world, as_, d_summary, who, sees):
    from comms.models import Mailing  # noqa: F401 - the told line counts paper too

    _d_run_summary()
    page = as_(who).get(reverse("resolutions")).content.decode()
    assert d_summary[0].title in page
    assert ('data-testid="owners-told"' in page) is sees
    if sees:
        assert f"summary email to {len(D_SUMMARY_EMAILED)} logins" in page


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize(("who", "status"), [("sole_owner", 302), ("sysadmin", 404)])
def test_d_the_summary_link_marks_the_resolution_read_for_that_login_only(
    world, as_, d_summary, who, status
):
    r = d_summary[0]
    response = as_(who).get(reverse("resolution_open", args=[r.pk]))
    assert response.status_code == status
    if status == 302:
        assert response["Location"] == f"{reverse('resolutions')}#res-{r.pk}"
        assert _d_reads(r) == [world.user(who).pk]
    else:
        assert _d_reads(r) == []


# --- 5. Staff changes to someone else's contact details (followups_059) ------------------------

D_EXTRA = "extra.address@persona.example.com"


@pytest.fixture
def d_extra_email(world):
    """Set-up: an extra email on the sole owner's record (as the register
    import adds one)."""
    from community import services
    from core.policy import SYSTEM

    return services.add_contact_method(
        world["sole_owner"].person, kind="email", value=D_EXTRA, actor=SYSTEM
    )


def _d_methods(world, who):
    from community.models import ContactMethod

    with _d_sys():
        return sorted(
            ContactMethod.objects.filter(person=world[who].person).values_list("value", flat=True)
        )


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_a_board_member_just_signed_in_removes_an_owners_email_and_both_addresses_are_told(
    world, as_, effects, d_extra_email, who
):
    response = as_(who).post(reverse("contact_method_remove", args=[d_extra_email.pk]))
    assert response.status_code == 302
    assert response["Location"] == reverse("person_detail", args=[world["sole_owner"].person.pk])
    assert _d_methods(world, "sole_owner") == []
    assert sorted(m.to[0] for m in effects.emails) == sorted([world["sole_owner"].email, D_EXTRA])
    assert all(len(m.to) == 1 for m in effects.emails)
    assert all(D_EXTRA not in m.body for m in effects.emailed("sole_owner"))
    [notice] = effects.audit("contact.staff_change_notice")
    assert notice.actor_id == world.user(who).pk
    assert notice.metadata == {
        "person_id": world["sole_owner"].person.pk,
        "kind": "email",
        "change": "removed",
        "emails": 2,
        "texts": 0,
    }
    [removed] = effects.audit("contact.method_removed")
    assert "persona.example" not in str(removed.metadata) + str(notice.metadata)


@pytest.mark.scenario("contact.staff_change", persona="secretary")
@variants.cases("contact.staff_change")
def test_d_a_board_members_ten_minute_old_check_is_fresh_enough_only_below_high(
    world, as_, effects, d_clock, d_extra_email, variant
):
    """Variant: the security level. The check lasts 5 minutes at High and 15
    at Medium and Low (D111, D168); a stale check is refused and audited,
    the board member is sent to confirm it's them, nothing changes."""
    fresh = variant["security_level"] != "high"
    client = as_("secretary")
    d_clock.shift(datetime.timedelta(minutes=10))
    effects.mark()
    response = client.post(reverse("contact_method_remove", args=[d_extra_email.pk]))
    assert response.status_code == 302
    if fresh:
        assert _d_methods(world, "sole_owner") == []
        assert effects.audit("contact.staff_change_refused") == []
        return
    assert response["Location"].startswith(reverse("mfa_reauthenticate"))
    assert _d_methods(world, "sole_owner") == [D_EXTRA]
    assert effects.emails == []
    [refusal] = effects.audit("contact.staff_change_refused")
    assert refusal.actor_id == world.user("secretary").pk and refusal.outcome == "denied"
    assert refusal.metadata == {"person_id": world["sole_owner"].person.pk, "reason": "not_fresh"}


D_CONTACT_404 = [
    "sysadmin",
    "arc_reviewer",
    "committee_chair",
    "committee_member",
    "other_committee",
    "joint_a",
    "joint_b",
    "mixed_sole",
    "mixed_joint",
    "two_lots",
    "phone_only",
    "paper_owner",
    "autopay_owner",
    "credit_owner",
    "arrears_owner",
    "buyer",
    "former_owner",
    "tenant",
    "authorized",
    "view_only",
]


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize(
    ("who", "status"), [("manager", 403), ("auditor", 403), *((k, 404) for k in D_CONTACT_404)]
)
def test_d_nobody_but_the_board_removes_someone_elses_email(
    world, as_, effects, d_extra_email, who, status
):
    """Staff who read people's records are refused (403); everyone else
    cannot see the record (404). Their sessions are fresh: it changes
    nothing."""
    response = as_(who).post(reverse("contact_method_remove", args=[d_extra_email.pk]))
    assert response.status_code == status
    assert _d_methods(world, "sole_owner") == [D_EXTRA]
    assert effects.emails == [] and effects.audit("contact.staff_change_notice") == []


@pytest.mark.scenario("contact.staff_change", persona="anonymous")
def test_d_a_visitor_not_signed_in_is_sent_to_sign_in_and_removes_nothing(
    world, as_, d_extra_email
):
    response = as_("anonymous").post(reverse("contact_method_remove", args=[d_extra_email.pk]))
    assert _d_to_sign_in(response)
    assert _d_methods(world, "sole_owner") == [D_EXTRA]


@pytest.mark.scenario("contact.staff_change", persona="president")
def test_d_a_board_member_adding_an_email_to_someones_record_tells_both_addresses(
    world, as_, effects
):
    """No page adds an email to someone else's record (the board's register
    import and person merge do it through this service), so the service is
    called with the board member's real signed-in request."""
    from importlib import import_module

    from django.conf import settings
    from django.test import RequestFactory

    from community import services

    client = as_("president")
    request = RequestFactory().post("/")
    request.session = import_module(settings.SESSION_ENGINE).SessionStore(
        client.session.session_key
    )
    request.user = world.user("president")
    services.add_contact_method(
        world["joint_a"].person,
        kind="email",
        value="new.joint@persona.example.com",
        actor=world.user("president"),
        request=request,
    )
    assert _d_methods(world, "joint_a") == ["new.joint@persona.example.com"]
    assert sorted(m.to[0] for m in effects.emails) == sorted(
        [world["joint_a"].email, "new.joint@persona.example.com"]
    )
    [notice] = effects.audit("contact.staff_change_notice")
    assert notice.metadata["change"] == "added" and notice.metadata["emails"] == 2


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a"])
def test_d_an_owner_adds_their_own_email_on_my_profile_without_a_staff_notice(
    world, as_, effects, who
):
    response = as_(who).post(
        reverse("my_profile"),
        {"section": "email_add", "email": "mine@persona.example.com", "label": "Work"},
    )
    assert response.status_code == 302
    assert _d_methods(world, who) == ["mine@persona.example.com"]
    [added] = effects.audit("contact.method_added")
    assert added.actor_id == world.user(who).pk and added.metadata == {"kind": "email"}
    assert effects.audit("contact.staff_change_notice") == []
    assert effects.emailed(world[who].email) == []


@pytest.mark.scenario("transfer.sellers_notice", persona="sole_owner")
def test_d_the_sellers_transfer_notice_goes_as_an_official_notice_one_address_per_message(
    world, as_, effects, settings
):
    """The board's Transfer to new owner pages (sale, owners, review and
    Confirm) as the treasurer; the leaving owner is told by email at both
    notice addresses."""
    from comms import bounces
    from community import services
    from core.policy import SYSTEM

    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    _d_feature(bounces.FEATURE, True)
    services.add_contact_method(  # set-up: a second notice address
        world["sole_owner"].person, kind="email", value=D_EXTRA, notices=True, actor=SYSTEM
    )
    lot = world.lots["sole_owner"]
    client = as_("treasurer")
    sale = {
        "transfer_date": timezone.localdate().isoformat(),
        "kind": "sale",
        "contribution_method": "exempt",
        "exemption": "other",
        "exemption_reason": "Persona",
    }
    assert client.post(reverse("lot_transfer_sale", args=[lot.pk]), sale).status_code == 302
    client.post(
        reverse("lot_transfer_owners", args=[lot.pk]),
        {"action": "add_new", "display_name": "Fictional Buyer", "email": "fb@example.org"},
    )
    review = client.get(reverse("lot_transfer_review", args=[lot.pk]))
    assert review.status_code == 200
    from community import transfer_flow

    token = client.session[transfer_flow.SESSION_PREFIX + str(lot.pk)]["token"]
    pid = world["sole_owner"].person.pk
    effects.mark()
    response = client.post(
        reverse("lot_transfer_review", args=[lot.pk]),
        {"action": "confirm", "confirm_token": token, "tell": "1", f"email_{pid}": "1"},
    )
    assert response.status_code == 302
    assert response["Location"] == reverse("lot_transfer_done", args=[lot.pk])
    notices = [
        m
        for m in effects.emails
        if bounces.read_ref(m.extra_headers["X-Portal-Ref"]).kind == "notice"
    ]
    assert sorted(m.to[0] for m in notices) == sorted([world["sole_owner"].email, D_EXTRA])
    assert all(len(m.to) == 1 and lot.street_address in m.body for m in notices)
    assert effects.audit("transfer_flow.sellers_told")


# --- 6. Expense claims (claims_044) ------------------------------------------------------------


@pytest.fixture
def d_category(world):
    from operations.models import ExpenseCategory

    with _d_sys():
        return ExpenseCategory.objects.create(code="5410", name="Supplies (persona)")


def _d_claim_form(category, dollars="12.00"):
    from documents.tests.helpers import pdf

    return {
        "amount_cents": dollars,
        "spent_on": (timezone.localdate() - datetime.timedelta(days=1)).isoformat(),
        "payee": "Garden center (persona)",
        "category": category.pk,
        "description": "Mulch for the entrance beds",
        "receipts": pdf("receipt.pdf"),
    }


def _d_claims():
    from operations.models import ReimbursementClaim

    with _d_sys():
        return list(ReimbursementClaim.objects.order_by("id"))


def _d_decisions(claim):
    from operations.models import ReimbursementDecision

    with _d_sys():
        return list(
            ReimbursementDecision.objects.filter(claim=claim).values_list("decision", "by_id")
        )


def _d_claimed(world, who, category, cents=4250):
    """Set-up: a claim already submitted (the page is walked in its own test)."""
    from documents.tests.helpers import pdf
    from operations import reimbursements as rb

    return rb.submit(
        amount_cents=cents,
        spent_on=timezone.localdate() - datetime.timedelta(days=3),
        payee="Hardware store (persona)",
        category=category,
        description="Paint for the pavilion",
        files=[pdf("receipt.pdf")],
        actor=world.user(who),
    )


def _d_act(as_, who, claim, action, data=None):
    return as_(who).post(reverse("reimbursement_action", args=[claim.pk, action]), data or {})


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", D_CLAIMANTS)
def test_d_a_board_or_committee_member_claims_an_expense_with_the_receipt(
    world, as_, effects, d_category, who
):
    response = as_(who).post(reverse("reimbursement_new"), _d_claim_form(d_category))
    [claim] = _d_claims()
    assert response.status_code == 302
    assert response["Location"] == reverse("reimbursement_detail", args=[claim.pk])
    assert claim.amount_cents == 1200
    assert claim.claimant_id == world[who].person.pk and claim.submitted_by_id == world.user(who).pk
    assert (claim.payee, claim.category_id) == ("Garden center (persona)", d_category.pk)
    assert claim.required_approvals == 1  # $12 is under the Medium preset of $1,000
    [event] = effects.audit("reimbursement.submitted")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {"claim_id": claim.pk, "amount_cents": 1200, "need": 1}
    listing = as_(who).get(reverse("reimbursements")).content.decode()
    assert "Garden center (persona)" in listing


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", D_NOT_CLAIMANTS_403)
def test_d_people_on_no_committee_and_not_on_the_board_cannot_claim_403(
    world, as_, effects, d_category, who
):
    from operations import reimbursements as rb

    client = as_(who)
    assert client.get(reverse("reimbursement_new")).status_code == 403
    assert client.post(reverse("reimbursement_new"), _d_claim_form(d_category)).status_code == 403
    assert _d_claims() == [] and effects.audit("reimbursement.submitted") == []
    assert rb.claimant_items(world.user(who)) == []


@pytest.mark.scenario("reimbursement.claim", persona="anonymous")
def test_d_a_visitor_not_signed_in_is_sent_to_sign_in_and_claims_nothing(as_, d_category):
    response = as_("anonymous").post(reverse("reimbursement_new"), _d_claim_form(d_category))
    assert _d_to_sign_in(response) and _d_claims() == []


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", P.BOARD)
def test_d_a_board_member_cannot_approve_their_own_claim_and_the_refusal_is_audited(
    world, as_, effects, d_category, who
):
    claim = _d_claimed(world, who, d_category)
    effects.mark()
    response = _d_act(as_, who, claim, "approve")
    assert response.status_code == 302  # back to the claim with the reason
    assert _d_decisions(claim) == []
    [refusal] = effects.audit("policy.own_matter_refused")
    assert refusal.actor_id == world.user(who).pk
    assert effects.audit("reimbursement.approval_given") == []


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "claimant"),
    [
        ("president", "committee_member"),
        ("treasurer", "director"),
        ("secretary", "committee_chair"),
        ("director", "president"),
    ],
)
def test_d_another_board_member_approves_a_claim_and_it_becomes_an_approved_invoice(
    world, as_, effects, d_category, who, claimant
):
    from operations import reimbursements as rb

    claim = _d_claimed(world, claimant, d_category)
    effects.mark()
    assert _d_act(as_, who, claim, "approve").status_code == 302
    assert _d_decisions(claim) == [("approve", world.user(who).pk)]
    invoice = rb.state(claim)["invoice"]
    assert (invoice.number, invoice.amount_cents, invoice.state) == (
        f"R-{claim.pk}",
        4250,
        "approved",
    )
    assert invoice.category_id == d_category.pk
    [event] = effects.audit("reimbursement.approved")
    assert event.actor_id == world.user(who).pk
    assert event.metadata == {"claim_id": claim.pk, "invoice_id": invoice.pk}


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "status"),
    [("manager", 403), ("auditor", 403), ("committee_member", 403), ("committee_chair", 404)],
)
def test_d_nobody_but_another_board_member_approves_a_claim(
    world, as_, effects, d_category, who, status
):
    """The manager and auditor read claims but never approve (403); the
    claimant may not approve their own (403); another committee's member
    cannot see it (404)."""
    claim = _d_claimed(world, "committee_member", d_category)
    effects.mark()
    assert _d_act(as_, who, claim, "approve").status_code == status
    assert _d_decisions(claim) == []
    assert effects.audit("reimbursement.approval_given") == []


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "status"),
    [
        ("committee_member", 200),
        *((k, 200) for k in (*P.BOARD, "manager", "auditor")),
        *(
            (k, 404)
            for k in (
                "committee_chair",
                "other_committee",
                "arc_reviewer",
                "joint_a",
                "former_owner",
                "tenant",
                "sysadmin",
            )
        ),
    ],
)
def test_d_a_claim_opens_for_its_claimant_the_board_the_manager_and_the_auditor_only(
    world, as_, d_category, who, status
):
    from operations import reimbursements as rb

    claim = _d_claimed(world, "committee_member", d_category)
    response = as_(who).get(reverse("reimbursement_detail", args=[claim.pk]))
    assert response.status_code == status
    assert rb.state(claim)["status"] == "awaiting" and _d_decisions(claim) == []
    if status == 200:
        page = response.content.decode()
        approve = reverse("reimbursement_action", args=[claim.pk, "approve"])
        assert (approve in page) is (who in P.BOARD)


@pytest.mark.scenario("reimbursement.claim", persona="manager")
def test_d_the_manager_pays_a_committee_members_claim_but_never_a_board_members(
    world, as_, effects, d_category
):
    """D66: a payment that benefits a board member is made by another board
    member, never the manager or the claimant."""
    from operations import reimbursements as rb

    member_claim = _d_claimed(world, "committee_member", d_category)
    board_claim = _d_claimed(world, "president", d_category)
    rb.approve(member_claim, actor=world.user("treasurer"))  # set-up: approved
    rb.approve(board_claim, actor=world.user("treasurer"))
    pay = {"paid_on": timezone.localdate().isoformat(), "reference": "TRF-1"}
    effects.mark()
    _d_act(as_, "manager", board_claim, "transfer", pay)
    _d_act(as_, "president", board_claim, "transfer", pay)
    assert rb.state(board_claim)["status"] == "approved"
    assert effects.audit("reimbursement.paid_by_transfer") == []
    _d_act(as_, "manager", member_claim, "transfer", pay)
    assert rb.state(member_claim)["status"] == "paid"
    _d_act(as_, "treasurer", board_claim, "transfer", pay)
    assert rb.state(board_claim)["status"] == "paid"
    paid = effects.audit("reimbursement.paid_by_transfer")
    assert [e.actor_id for e in paid] == [world.user("manager").pk, world.user("treasurer").pk]


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "sees_others"),
    [
        *((k, True) for k in (*P.BOARD, "manager", "auditor")),
        ("committee_chair", False),
        ("other_committee", False),
    ],
)
def test_d_the_claims_list_shows_every_claim_to_the_board_and_staff_and_only_their_own_to_members(
    world, as_, d_category, who, sees_others
):
    """reimbursement.view_all: the board, the manager and the auditor list
    every claim; a committee member lists only their own."""
    from operations import reimbursements as rb

    other = _d_claimed(world, "committee_member", d_category)
    response = as_(who).get(reverse("reimbursements"))
    assert response.status_code == 200
    page = response.content.decode()
    assert (reverse("reimbursement_detail", args=[other.pk]) in page) is sees_others
    assert rb.state(other)["status"] == "awaiting"


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", ["arc_reviewer", "sole_owner", "tenant", "sysadmin"])
def test_d_people_who_neither_claim_nor_oversee_claims_cannot_list_them_403(
    world, as_, d_category, who
):
    from operations import reimbursements as rb

    claim = _d_claimed(world, "committee_member", d_category)
    response = as_(who).get(reverse("reimbursements"))
    assert response.status_code == 403
    assert "Hardware store (persona)" not in response.content.decode()
    assert rb.state(claim)["status"] == "awaiting"


@pytest.mark.scenario("reimbursement.claim", persona="auditor")
def test_d_the_auditor_reads_an_approved_claim_but_cannot_record_it_paid_403(
    world, as_, effects, d_category
):
    from operations import reimbursements as rb

    claim = _d_claimed(world, "committee_member", d_category)
    rb.approve(claim, actor=world.user("treasurer"))  # set-up: approved
    as_("auditor")
    effects.mark()
    pay = {"paid_on": timezone.localdate().isoformat(), "reference": "TRF-2"}
    assert _d_act(as_, "auditor", claim, "transfer", pay).status_code == 403
    assert rb.state(claim)["status"] == "approved"
    assert effects.audit("reimbursement.paid_by_transfer") == []


D_PRESET_CENTS = {"high": 50_000, "medium": 100_000, "low": 250_000}


@pytest.mark.scenario("reimbursement.claim", persona="committee_member")
@pytest.mark.parametrize("cents", [80_000, 200_000])
@variants.cases("reimbursement.claim", group=0)
def test_d_the_security_level_sets_how_many_board_members_approve_a_claim(
    world, as_, effects, d_category, cents, variant
):
    """Variant: the security level's preset for reimbursement.second_approval_cents
    ($500 High, $1,000 Medium, $2,500 Low), at $800 and $2,000."""
    from operations import reimbursements as rb

    need = 2 if cents >= D_PRESET_CENTS[variant["security_level"]] else 1
    response = as_("committee_member").post(
        reverse("reimbursement_new"), _d_claim_form(d_category, f"{cents / 100:.2f}")
    )
    assert response.status_code == 302
    [claim] = _d_claims()
    assert (claim.amount_cents, claim.required_approvals) == (cents, need)
    _d_act(as_, "president", claim, "approve")
    assert rb.state(claim)["status"] == ("approved" if need == 1 else "awaiting")
    if need == 2:
        _d_act(as_, "treasurer", claim, "approve")
        assert rb.state(claim)["status"] == "approved"
        assert _d_decisions(claim) == [
            ("approve", world.user("president").pk),
            ("approve", world.user("treasurer").pk),
        ]


@pytest.mark.scenario("reimbursement.claim", persona="committee_chair")
@variants.cases("reimbursement.claim", group=1)
def test_d_the_boards_recorded_threshold_overrides_the_security_levels_preset(
    world, as_, effects, d_category, variant
):
    """Variant: the governing rule reimbursement.second_approval_cents recorded
    by the board below the Medium preset of $1,000: at $50 a $60 claim needs
    two approvals, at $500 it needs one; a $600 claim needs two either way
    (under the preset alone it would need one). Raising the threshold above
    the preset is a waiting proposal (its own two-person flow), not walked here."""
    threshold = int(variant["rule:reimbursement.second_approval_cents"])
    client = as_("committee_chair")
    for dollars in ("60.00", "600.00"):
        assert (
            client.post(
                reverse("reimbursement_new"), _d_claim_form(d_category, dollars)
            ).status_code
            == 302
        )
    small, large = _d_claims()
    assert (small.amount_cents, small.required_approvals) == (6_000, 2 if threshold <= 6_000 else 1)
    assert (large.amount_cents, large.required_approvals) == (60_000, 2)
    needs = [e.metadata["need"] for e in effects.audit("reimbursement.submitted")]
    assert needs == [small.required_approvals, 2]


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", ["committee_member", "president"])
@variants.cases("reimbursement.claim", group=2)
def test_d_the_claim_pages_answer_only_while_reimbursements_are_switched_on(
    world, as_, effects, d_category, who, variant
):
    """Variant: feature reimbursements on (the claim is recorded) and off
    (every claim page is 404, nothing recorded)."""
    on = variant.on("feature:reimbursements")
    client = as_(who)
    assert client.get(reverse("reimbursements")).status_code == (200 if on else 404)
    response = client.post(reverse("reimbursement_new"), _d_claim_form(d_category))
    assert response.status_code == (302 if on else 404)
    assert [c.claimant_id for c in _d_claims()] == ([world[who].person.pk] if on else [])
    assert len(effects.audit("reimbursement.submitted")) == (1 if on else 0)


@pytest.mark.scenario("reimbursement.claim", persona="president")
@variants.cases("reimbursement.claim", group=3)
def test_d_in_setup_mode_one_board_member_completes_a_two_approval_claim_alone(
    world, as_, effects, d_category, variant
):
    """Variant: initial setup mode (D112). A $2,000 claim needs two approvals
    at Medium; with setup mode on one board member with a fresh check
    completes it alone, recorded as approved alone; off, it waits."""
    from operations import reimbursements as rb

    claim = _d_claimed(world, "committee_member", d_category, cents=200_000)
    assert claim.required_approvals == 2
    as_("president")
    effects.mark()
    assert _d_act(as_, "president", claim, "approve").status_code == 302
    assert _d_decisions(claim) == [("approve", world.user("president").pk)]
    alone = variant.on("setup_mode")
    assert rb.state(claim)["status"] == ("approved" if alone else "awaiting")
    assert bool(effects.audit("reimbursement.approved")) is alone
