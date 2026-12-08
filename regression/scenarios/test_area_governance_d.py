"""Governance area scenarios (B084, part D): board nominations and paper
voting notices (nominations_060), unread resolutions and the owners' daily
summary (resolutions_read_060), staff changes to someone else's contact
details and the seller's official notice (followups_059), and expense claims
by board and committee members (claims_044), each walked as every persona it
concerns, with the refusals and side effects (emails, Paper mail, My items,
audit)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

D_NOMINATION_ITEM = "Accept or decline your board nomination"


def _d_refused(response) -> bool:
    return response.status_code in (403, 404)


def _d_sys(reason="persona area d"):
    from core.scoping import system_access

    return system_access(reason)


def _d_fresh_request(as_, world, who):
    """A request carrying the session the persona signed in with (password,
    then the authenticator code): what ``core.fresh_mfa`` reads. Never a
    shortcut around the check."""
    from importlib import import_module

    from django.conf import settings
    from django.test import RequestFactory

    client = as_(who)
    request = RequestFactory().post("/")
    request.session = import_module(settings.SESSION_ENGINE).SessionStore(
        client.session.session_key
    )
    request.user = world.user(who)
    return request


def _d_titles(world, who):
    from core import my_items

    return [i.title for i in my_items.items_for(world.user(who))]


# --- 1. Board nominations (nominations_060) -------------------------------------------------


@pytest.fixture
def d_election(world):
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


def _d_candidate(election, world, who):
    from governance.models import Candidate

    with _d_sys():
        return Candidate.objects.get(election=election, person=world[who].person)


def _d_nominate(world, election, nominee, by):
    from governance import elections

    return elections.nominate(election, person=world[nominee].person, actor=world.user(by))


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "two_lots", "phone_only", "president"])
def test_d_an_owner_nominates_another_who_is_emailed_and_asked_on_my_items(
    world, as_, effects, d_election, who
):
    response = as_(who).post(
        reverse("election_action", args=[d_election.pk, "nominate"]),
        {"person": world["credit_owner"].person.pk, "statement": "Knows the budget"},
    )
    assert response.status_code == 302
    cand = _d_candidate(d_election, world, "credit_owner")
    assert not cand.accepted
    [msg] = effects.emailed("credit_owner")
    assert "nominated for the board" in msg.subject
    assert world[who].person.display_name in msg.body
    assert "2027 board election (persona)" in msg.body and "Seats: 2" in msg.body
    assert "Annual meeting (persona)" in msg.body and "Nominations close:" in msg.body
    assert reverse("election_detail", args=[d_election.pk]) in msg.body
    assert not effects.emailed(who)  # the nominator is not told of their own step
    [event] = effects.audit("election.nominated")
    assert event.metadata["emailed"] is True and world["credit_owner"].email not in str(
        event.metadata
    )
    assert D_NOMINATION_ITEM in _d_titles(world, "credit_owner")
    assert D_NOMINATION_ITEM not in _d_titles(world, who)


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["sole_owner", "arc_reviewer"])
def test_d_a_self_nomination_is_accepted_and_sends_nothing(world, as_, effects, d_election, who):
    as_(who).post(reverse("election_action", args=[d_election.pk, "nominate"]), {})
    assert _d_candidate(d_election, world, who).accepted
    assert effects.emails == []
    assert D_NOMINATION_ITEM not in _d_titles(world, who)


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize(
    ("who", "action"),
    [
        ("sole_owner", "accept"),
        ("joint_b", "withdraw"),
        ("mixed_sole", "accept"),
        ("paper_owner", "withdraw"),
    ],
)
def test_d_the_nominee_accepts_or_declines_and_the_nominator_is_told(
    world, as_, effects, d_election, who, action
):
    _d_nominate(world, d_election, who, "two_lots")
    effects.mark()
    cand = _d_candidate(d_election, world, who)
    page = as_(who).get(reverse("election_detail", args=[d_election.pk])).content.decode()
    assert ">Decline</button>" in page
    response = as_(who).post(
        reverse("election_action", args=[d_election.pk, action]), {"candidate": cand.pk}
    )
    assert response.status_code == 302
    cand.refresh_from_db()
    [told] = effects.emailed("two_lots")
    if action == "accept":
        assert cand.accepted and not cand.withdrawn
        assert "accepted your nomination" in told.subject
        assert effects.audit("election.candidate_accepted")
    else:
        assert cand.withdrawn
        assert "declined your nomination" in told.subject
        assert effects.audit("election.candidate_declined")
    assert not effects.emailed(who)
    assert D_NOMINATION_ITEM not in _d_titles(world, who)


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize(
    "who",
    [
        "two_lots",
        "joint_a",
        "tenant",
        "authorized",
        "former_owner",
        "manager",
        "auditor",
        "sysadmin",
    ],
)
def test_d_nobody_else_answers_or_reminds_for_a_nominee(world, as_, effects, d_election, who):
    """The nominator, another owner, a household contact, a former owner and
    staff: 403/404, nothing changed, nobody emailed."""
    _d_nominate(world, d_election, "sole_owner", "two_lots")
    effects.mark()
    cand = _d_candidate(d_election, world, "sole_owner")
    for action in ("accept", "withdraw", "remind"):
        response = as_(who).post(
            reverse("election_action", args=[d_election.pk, action]), {"candidate": cand.pk}
        )
        assert _d_refused(response), f"{who} {action}: {response.status_code}"
    cand.refresh_from_db()
    assert not cand.accepted and not cand.withdrawn and cand.reminded_at is None
    assert effects.emails == []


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
def test_d_a_board_member_who_stands_takes_no_step_for_other_nominees(
    world, effects, d_election, who, other
):
    """D65/D87: a live nomination recuses the board member from the other
    nominees' steps and from running the election; another board member acts."""
    from core import conflicts
    from governance import elections

    _d_nominate(world, d_election, who, who)  # stands: self-nomination accepts
    _d_nominate(world, d_election, "sole_owner", "two_lots")
    effects.mark()
    cand = _d_candidate(d_election, world, "sole_owner")
    for step in (elections.accept_nomination, elections.remind_nominee):
        with pytest.raises(elections.ElectionError, match="another board member"):
            step(cand, actor=world.user(who))
    with pytest.raises(elections.ElectionError, match="nominations deadline"):
        elections.extend_nominations(
            d_election,
            closes_at=timezone.now() + datetime.timedelta(days=9),
            actor=world.user(who),
        )
    refused = [e.metadata.get("action") for e in effects.audit(conflicts.AUDIT_ACTION)]
    assert {"accept", "remind"} <= set(refused)
    assert effects.emails == []
    # Another board member reminds the nominee: emailed once, audited by ids.
    elections.remind_nominee(cand, actor=world.user(other))
    [msg] = effects.emailed("sole_owner")
    assert "Reminder" in msg.subject
    assert effects.audit("election.nominee_reminded")[-1].metadata == {"candidate_id": cand.pk}
    with pytest.raises(elections.ElectionError, match="tomorrow"):
        elections.remind_nominee(cand, actor=world.user(other))  # once a day


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["president", "director"])
def test_d_a_standing_board_member_cannot_open_voting_and_nobody_votes_before_the_close(
    world, d_election, who
):
    from governance import elections

    _d_nominate(world, d_election, who, who)
    window = {
        "opens_at": timezone.now(),
        "closes_at": timezone.now() + datetime.timedelta(days=8),
    }
    with pytest.raises(elections.ElectionError, match="candidate"):
        elections.open_voting(d_election, actor=world.user(who), **window)
    other = "treasurer"
    with pytest.raises(elections.ElectionError, match="Nominations are open until"):
        elections.open_voting(d_election, actor=world.user(other), **window)


@pytest.mark.scenario("election.nominations")
@pytest.mark.parametrize("who", ["secretary", "sole_owner", "manager"])
def test_d_only_the_board_moves_the_nominations_close_later_and_live_nominees_are_told(
    world, as_, effects, d_election, who
):
    from governance.models import Election

    _d_nominate(world, d_election, "joint_a", "two_lots")
    effects.mark()
    later = timezone.localtime(timezone.now() + datetime.timedelta(days=9))
    response = as_(who).post(
        reverse("election_action", args=[d_election.pk, "nominations"]),
        {"nominations_close_at": later.strftime("%Y-%m-%dT%H:%M")},
    )
    with _d_sys():
        e = Election.objects.get(pk=d_election.pk)
    if who in P.BOARD:
        assert e.nominations_extended_at is not None
        [msg] = effects.emailed("joint_a")
        assert "Nominations now close" in msg.subject
        assert effects.audit("election.nominations_extended")[-1].metadata == {"nominees_told": 1}
    else:
        assert _d_refused(response), f"{who}: {response.status_code}"
        assert e.nominations_extended_at is None and effects.emails == []


# --- 2. Paper voting notices (nominations_060) ----------------------------------------------


def _d_voting_batches():
    from comms.models import Mailing, MailingKind

    return list(Mailing.objects.unscoped("persona").filter(kind=MailingKind.VOTING))


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize("who", ["president", "secretary"])
def test_d_opening_a_formal_vote_prepares_letters_for_homes_no_ballot_email_reaches(
    world, effects, who
):
    from governance import services as gov
    from governance.models import VoteKind

    vote = gov.create_vote(
        title="Repave the pond path (persona)",
        kind=VoteKind.FORMAL,
        options=["Yes", "No"],
        actor=world.user(who),
    )
    gov.open_vote(
        vote,
        opens_at=timezone.now(),
        closes_at=timezone.now() + datetime.timedelta(days=8),
        actor=world.user(who),
    )
    [mailing] = _d_voting_batches()
    assert mailing.shared_values == {"vote_id": vote.pk}
    lots = {g["lot"] for g in mailing.groups}
    # The paper owner without a login is reached only on paper; the paper
    # owner with a login gets the ballot email; the long-time sole owner
    # without a login shares a home with a board member who has one.
    assert world.lots["paper_no_login"].pk in lots
    assert world.lots["paper_owner"].pk not in lots
    assert world.lots["demo_join"].pk not in lots
    assert "Repave the pond path (persona)" in mailing.body
    assert effects.audit("vote.paper_notices_prepared")[-1].metadata["kind"] == "vote"


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize(
    ("who", "asked"),
    [
        ("president", True),
        ("director", True),
        ("sole_owner", False),
        ("paper_owner", False),
        ("manager", True),  # Paper mail is the manager's to send too
        ("auditor", False),
    ],
)
def test_d_my_items_asks_the_board_to_send_the_voting_notices_until_mailed(world, who, asked):
    from comms import papermail
    from governance import elections

    president = world.user("president")
    e = elections.create_election(title="Special election (persona)", seats=1, actor=president)
    elections.nominate(e, person=world["sole_owner"].person, actor=world.user("sole_owner"))
    elections.open_voting(
        e,
        opens_at=timezone.now(),
        closes_at=timezone.now() + datetime.timedelta(days=8),
        actor=president,
    )
    [mailing] = _d_voting_batches()
    assert mailing.shared_values == {"election_id": e.pk} and "board election" in mailing.body
    item = [t for t in _d_titles(world, who) if t.startswith("Send the paper voting notices")]
    assert bool(item) is asked, f"{who}: {item}"
    if asked:
        papermail.record_mailed(mailing, actor=president, mailed_on=timezone.localdate())
        assert not [
            t for t in _d_titles(world, who) if t.startswith("Send the paper voting notices")
        ]


@pytest.mark.scenario("vote.paper_notices")
@pytest.mark.parametrize(("who", "other"), [("joint_a", "joint_b"), ("mixed_joint", "mixed_sole")])
def test_d_a_co_owners_election_ballot_tells_the_other_owner_never_the_choice(
    world, as_, effects, who, other
):
    from governance import elections

    president = world.user("president")
    e = elections.create_election(title="Special election (persona)", seats=1, actor=president)
    elections.nominate(e, person=world["sole_owner"].person, actor=world.user("sole_owner"))
    elections.open_voting(
        e,
        opens_at=timezone.now(),
        closes_at=timezone.now() + datetime.timedelta(days=8),
        actor=president,
    )
    page = as_(who).get(reverse("election_detail", args=[e.pk])).content.decode()
    assert "Your ballot counts for the whole home" in page
    effects.mark()
    cand = _d_candidate(e, world, "sole_owner")
    elections.cast_election_ballot(
        e, lot_id=world[who].lot.pk, candidate_ids=[cand.pk], actor=world.user(who)
    )
    told = effects.emailed(other)
    assert told and "has voted" in told[-1].subject
    assert world["sole_owner"].person.display_name not in told[-1].body
    assert not effects.emailed("sole_owner")


# --- 3. Unread resolutions (resolutions_read_060) --------------------------------------------


def _d_resolution(world, title="Quiet hours (persona)", **kw):
    from governance import services as gov

    return gov.record_resolution(
        kind="policy",
        title=title,
        text=f"{title} text.",
        adopted_on=timezone.localdate(),
        actor=world.user("secretary"),
        **kw,
    )


def _d_unread(world, who):
    from governance import services as gov

    return set(gov.unread_resolutions(world.user(who)).values_list("pk", flat=True))


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize(
    ("who", "partner"),
    [
        ("joint_a", "joint_b"),
        ("mixed_sole", "mixed_joint"),
        ("sole_owner", "tenant"),
        ("president", "treasurer"),
        ("committee_chair", "committee_member"),
        ("phone_only", "sole_owner"),
    ],
)
def test_d_each_login_marks_its_own_resolutions_read(world, as_, who, partner):
    r = _d_resolution(world)
    assert r.pk in _d_unread(world, who) and r.pk in _d_unread(world, partner)
    page = as_(who).get(reverse("resolutions")).content.decode()
    assert f'action="{reverse("resolution_read", args=[r.pk])}"' in page
    assert 'data-testid="resolution-unread"' in page and 'data-testid="resolution-read"' in page
    # Marking for someone else is not possible: the mark is the login's own.
    response = as_(who).post(
        reverse("resolution_read", args=[r.pk]), {"user": world.user(partner).pk}
    )
    assert response.status_code == 302
    assert r.pk not in _d_unread(world, who)
    assert r.pk in _d_unread(world, partner)
    page = as_(who).get(reverse("resolutions")).content.decode()
    assert f'action="{reverse("resolution_read", args=[r.pk])}"' not in page


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize("who", ["sole_owner", "authorized"])
def test_d_mark_all_as_read_and_the_marks_are_append_only(world, as_, who):
    from core.append_only import AppendOnlyError
    from governance.models import ResolutionRead

    first = _d_resolution(world, "Trash cans (persona)")
    second = _d_resolution(world, "Fence height (persona)")
    assert {first.pk, second.pk} <= _d_unread(world, who)
    as_(who).post(reverse("resolutions_read_all"), {"all": "1"})
    assert not ({first.pk, second.pk} & _d_unread(world, who))
    with _d_sys():
        mark = ResolutionRead.objects.filter(user=world.user(who)).first()
    with pytest.raises(AppendOnlyError):
        mark.delete()


@pytest.mark.scenario("resolution.reads")
@pytest.mark.parametrize("who", ["sysadmin", "anonymous"])
def test_d_a_login_that_cannot_see_resolutions_marks_nothing(world, as_, who):
    from governance.models import ResolutionRead

    r = _d_resolution(world)
    response = as_(who).post(reverse("resolution_read", args=[r.pk]))
    if who == "anonymous":
        assert response.status_code == 302 and "login" in response["Location"]
    else:
        assert response.status_code == 404
    with _d_sys():
        assert not ResolutionRead.objects.filter(resolution=r).exists()


# --- 4. The owners' daily summary (resolutions_read_060) -------------------------------------


@pytest.fixture
def d_summary_start(world):
    from governance.models import DailySummaryRun

    DailySummaryRun.objects.create(start=True, ran_at=timezone.now() - datetime.timedelta(days=1))


D_SUMMARY_GETS = ["sole_owner", "joint_a", "joint_b", "paper_owner", "phone_only", "president"]
D_SUMMARY_NONE = ["manager", "auditor", "sysadmin", "former_owner"]


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", D_SUMMARY_GETS + D_SUMMARY_NONE)
def test_d_one_daily_email_per_homeowner_login_with_every_link(
    world, effects, d_summary_start, who
):
    from governance import resolution_summary as summary

    first = _d_resolution(world, "Pool hours (persona)")
    second = _d_resolution(world, "Holiday lights (persona)")
    effects.mark()
    summary.send_summaries()
    mine = [m for m in effects.emailed(who) if "Resolutions passed on" in m.subject]
    if who in D_SUMMARY_GETS:
        [msg] = mine
        for r in (first, second):
            assert r.number in msg.body and r.title in msg.body
            assert reverse("resolution_open", args=[r.pk]) in msg.body
        assert "text." not in msg.body  # links only, never the text
        assert msg.to == [world[who].email]
    else:
        assert mine == [], f"{who} was sent the owners' summary"
    # A re-run never tells anyone twice.
    effects.mark()
    summary.send_summaries()
    assert not [m for m in effects.emailed(who) if "Resolutions passed" in m.subject]


@pytest.mark.scenario("resolution.daily_summary", persona="paper_no_login")
def test_d_owners_without_email_get_the_days_items_on_paper_once(world, effects, d_summary_start):
    from comms.models import Mailing
    from governance import resolution_summary as summary
    from governance.models import DailySummaryPaper

    r = _d_resolution(world, "Pool hours (persona)")
    out = summary.send_summaries()
    assert out["paper"] >= 1
    with _d_sys():
        paper = DailySummaryPaper.objects.get(object_id=r.pk)
        mailing = Mailing.objects.get(pk=paper.mailing_id)
    assert r.number in mailing.body
    people = {pid for g in mailing.groups for pid in g["people"]}
    assert world["paper_no_login"].person.pk in people
    assert world["sole_owner"].person.pk not in people  # emailed already
    assert summary.send_summaries()["paper"] == 0


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", ["secretary", "sole_owner"])
def test_d_the_board_sees_when_owners_were_told(world, as_, d_summary_start, who):
    from governance import resolution_summary as summary

    r = _d_resolution(world, "Pool hours (persona)")
    summary.send_summaries()
    page = as_(who).get(reverse("resolutions")).content.decode()
    assert r.title in page
    if who in P.BOARD:
        assert "Owners told:" in page
    else:
        assert 'data-testid="owners-told"' not in page


@pytest.mark.scenario("resolution.daily_summary")
@pytest.mark.parametrize("who", ["sole_owner", "sysadmin"])
def test_d_the_summary_link_marks_it_read_for_that_login_only(world, as_, who):
    from governance.models import ResolutionRead

    r = _d_resolution(world)
    response = as_(who).get(reverse("resolution_open", args=[r.pk]))
    with _d_sys():
        marked = list(ResolutionRead.objects.filter(resolution=r).values_list("user_id", flat=True))
    if who == "sysadmin":
        assert response.status_code == 404 and marked == []
    else:
        assert response["Location"] == f"{reverse('resolutions')}#res-{r.pk}"
        assert marked == [world.user(who).pk]


# --- 5. Staff changes to someone else's contact details (followups_059) ----------------------


def _d_methods(world, who):
    from community.models import ContactMethod

    with _d_sys():
        return list(ContactMethod.objects.filter(person=world[who].person))


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize("who", ["president", "secretary", "director"])
def test_d_a_board_member_with_a_fresh_check_adds_an_email_and_the_owner_is_told(
    world, as_, effects, who
):
    from community import services

    services.add_contact_method(
        world["sole_owner"].person,
        kind="email",
        value="second.address@persona.example.com",
        actor=world.user(who),
        request=_d_fresh_request(as_, world, who),
    )
    told = sorted(m.to[0] for m in effects.emails if "contact details were changed" in m.subject)
    assert world["sole_owner"].email in told
    assert "second.address@persona.example.com" in told
    body = next(m.body for m in effects.emailed("sole_owner"))
    assert "an email address was added to your record" in body
    assert "second.address@persona.example.com" not in body
    [notice] = effects.audit("contact.staff_change_notice")
    assert notice.actor_id == world.user(who).pk
    assert notice.metadata["change"] == "added" and "persona.example" not in str(notice.metadata)


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize("who", ["treasurer", "director"])
def test_d_without_a_fresh_check_the_board_is_refused_and_audited(world, effects, who):
    from community import services

    with pytest.raises(services.StaffFreshCheckNeeded):
        services.add_contact_method(
            world["joint_a"].person,
            kind="email",
            value="x@persona.example.com",
            actor=world.user(who),
            request=None,
        )
    assert _d_methods(world, "joint_a") == []
    [event] = effects.audit("contact.staff_change_refused")
    assert event.outcome == "denied" and event.metadata["reason"] == "not_fresh"
    assert effects.emails == []


@pytest.mark.scenario("contact.staff_change")
@pytest.mark.parametrize(
    "who", ["joint_a", "tenant", "former_owner", "committee_chair", "manager", "sysadmin"]
)
def test_d_nobody_else_changes_someone_elses_contact_details_even_when_fresh(
    world, as_, effects, who
):
    from community import services
    from core.policy import SYSTEM

    with pytest.raises(services.PermissionDenied):
        services.add_contact_method(
            world["sole_owner"].person,
            kind="email",
            value="x@persona.example.com",
            actor=world.user(who),
            request=_d_fresh_request(as_, world, who),
        )
    method = services.add_contact_method(
        world["sole_owner"].person, kind="email", value="kept@persona.example.com", actor=SYSTEM
    )
    effects.mark()
    response = as_(who).post(reverse("contact_method_remove", args=[method.pk]))
    assert _d_refused(response), f"{who}: {response.status_code}"
    assert len(_d_methods(world, "sole_owner")) == 1
    assert effects.emails == []


@pytest.mark.scenario("contact.staff_change", persona="sole_owner")
def test_d_the_persons_own_change_needs_no_board_check(world, effects):
    from community import services

    services.add_contact_method(
        world["sole_owner"].person,
        kind="email",
        value="mine@persona.example.com",
        actor=world.user("sole_owner"),
    )
    assert effects.audit("contact.method_added")[-1].metadata == {"kind": "email"}
    assert not effects.audit("contact.staff_change_notice")
    assert not [m for m in effects.emails if "contact details were changed" in m.subject]


@pytest.mark.scenario("transfer.sellers_notice", persona="sole_owner")
def test_d_the_sellers_notice_is_an_official_notice_one_address_per_message(
    world, as_, effects, settings
):
    """followups_059: Transfer to new owner tells the previous owners as an
    official notice (mail_kind NOTICE), one message per address."""
    from comms import bounces
    from community import services, transfer_flow
    from core import features
    from core.policy import SYSTEM

    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    features.set_feature(bounces.FEATURE, True, actor=SYSTEM)
    services.add_contact_method(
        world["sole_owner"].person,
        kind="email",
        value="sole.extra@persona.example.com",
        notices=True,
        actor=SYSTEM,
    )
    lot = world.lots["sole_owner"]
    client = as_("treasurer")
    r = client.post(
        reverse("lot_transfer_sale", args=[lot.pk]),
        {
            "transfer_date": timezone.localdate().isoformat(),
            "kind": "sale",
            "contribution_method": "exempt",
            "exemption": "other",
            "exemption_reason": "Persona",
        },
    )
    assert r.status_code == 302
    client.post(
        reverse("lot_transfer_owners", args=[lot.pk]),
        {"action": "add_new", "display_name": "Fictional Buyer", "email": "fb@example.org"},
    )
    client.get(reverse("lot_transfer_review", args=[lot.pk]))
    data = client.session[transfer_flow.SESSION_PREFIX + str(lot.pk)]
    pid = world["sole_owner"].person.pk
    effects.mark()
    transfer_flow.complete(
        lot,
        dict(data),
        invite=False,
        tell=True,
        actor=world.user("treasurer"),
        token=data["token"],
        choices={pid: {"email": True, "post": False, "skip": False, "address": ""}},
    )
    notices = [m for m in effects.emails if "your home's transfer is recorded" in m.subject]
    assert sorted(m.to[0] for m in notices) == sorted(
        [world["sole_owner"].email, "sole.extra@persona.example.com"]
    )
    for message in notices:
        assert len(message.to) == 1
        assert bounces.read_ref(message.extra_headers["X-Portal-Ref"]).kind == "notice"


# --- 6. Expense claims (claims_044) ----------------------------------------------------------


@pytest.fixture
def d_category(world):
    from operations.models import ExpenseCategory

    with _d_sys():
        return ExpenseCategory.objects.create(code="5410", name="Supplies (persona)")


def _d_claim(world, who, category, amount=4250):
    from documents.tests.helpers import pdf
    from operations import reimbursements as rb

    return rb.submit(
        amount_cents=amount,
        spent_on=timezone.localdate() - datetime.timedelta(days=3),
        payee="Hardware store (persona)",
        category=category,
        description="Paint for the pavilion",
        files=[pdf("receipt.pdf")],
        actor=world.user(who),
    )


D_CLAIMANTS = ["committee_chair", "committee_member", "other_committee", "president", "director"]


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize("who", D_CLAIMANTS)
def test_d_board_and_committee_members_claim_and_never_approve_their_own(
    world, as_, effects, d_category, who
):
    from documents.tests.helpers import pdf
    from operations import reimbursements as rb
    from operations.models import ReimbursementClaim

    client = as_(who)
    assert client.get(reverse("reimbursement_new")).status_code == 200
    response = client.post(
        reverse("reimbursement_new"),
        {
            "amount_cents": "12.00",
            "spent_on": (timezone.localdate() - datetime.timedelta(days=1)).isoformat(),
            "payee": "Garden center (persona)",
            "category": d_category.pk,
            "description": "Mulch",
            "receipts": pdf("r.pdf"),
        },
    )
    assert response.status_code == 302
    [event] = effects.audit("reimbursement.submitted")
    assert set(event.metadata) <= {"claim_id", "amount_cents", "need"}
    with _d_sys():
        claim = ReimbursementClaim.objects.get(pk=event.metadata["claim_id"])
    assert b"Garden center (persona)" in client.get(reverse("reimbursements")).content
    if who in P.BOARD:
        with pytest.raises(rb.ReimbursementError, match="own claim"):
            rb.approve(claim, actor=world.user(who))
        assert effects.audit("policy.own_matter_refused")
    approver = "treasurer"
    rb.approve(claim, actor=world.user(approver))
    assert rb.state(claim)["status"] == "approved"


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    "who",
    ["sole_owner", "joint_a", "arc_reviewer", "tenant", "former_owner", "manager", "sysadmin"],
)
def test_d_people_on_no_committee_and_not_on_the_board_do_not_claim(world, as_, d_category, who):
    from django.core.exceptions import PermissionDenied

    from operations import reimbursements as rb

    with pytest.raises(PermissionDenied):
        _d_claim(world, who, d_category)
    client = as_(who)
    assert _d_refused(client.get(reverse("reimbursement_new"))), who
    claim = _d_claim(world, "committee_member", d_category)
    detail = client.get(reverse("reimbursement_detail", args=[claim.pk]))
    if who == "manager":  # reads every claim (reimbursement.view_all), never approves
        assert detail.status_code == 200
        assert reverse("reimbursement_action", args=[claim.pk, "approve"]) not in (
            detail.content.decode()
        )
    else:
        assert _d_refused(detail), who
    assert not rb.claimant_items(world.user(who))


@pytest.mark.scenario("reimbursement.claim")
@pytest.mark.parametrize(
    ("who", "sees"),
    [
        ("other_committee", False),
        ("committee_chair", False),
        ("auditor", True),
        ("secretary", True),
    ],
)
def test_d_a_claim_is_seen_by_its_claimant_and_the_board_only(world, as_, d_category, who, sees):
    claim = _d_claim(world, "committee_member", d_category)
    response = as_(who).get(reverse("reimbursement_detail", args=[claim.pk]))
    if sees:
        assert response.status_code == 200
    else:
        assert response.status_code == 404
    assert (
        as_("committee_member").get(reverse("reimbursement_detail", args=[claim.pk])).status_code
        == 200
    )


@pytest.mark.scenario("reimbursement.claim", persona="manager")
def test_d_a_board_members_claim_is_paid_by_another_board_member_never_the_manager(
    world, d_category
):
    from operations import reimbursements as rb

    claim = _d_claim(world, "president", d_category)
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied: the manager never approves
        rb.approve(claim, actor=world.user("manager"))
    rb.approve(claim, actor=world.user("treasurer"))
    today = timezone.localdate()
    with pytest.raises(rb.ReimbursementError, match="board member"):
        rb.pay_by_transfer(claim, paid_on=today, reference="P1", actor=world.user("manager"))
    with pytest.raises(rb.ReimbursementError, match="own claim"):
        rb.pay_by_transfer(claim, paid_on=today, reference="P1", actor=world.user("president"))
    rb.pay_by_transfer(claim, paid_on=today, reference="P1", actor=world.user("treasurer"))
    assert rb.state(claim)["status"] == "paid"
