"""Amendment ballots (owner 2026-12-18): sections of the Declaration and the
Bylaws, the kinds of change, one formal vote per question at a noticed
owners' meeting, the independent teller, one email per owner, the cover
letter for homes no email reaches, and results by each document's majority."""

import datetime

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Person, Role
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from governance import amendments, redline
from governance import services as gov
from governance.models import (
    Amendment,
    AmendmentBallot,
    Ballot,
    Meeting,
    Vote,
    VoteStatus,
)

pytestmark = pytest.mark.django_db

DAY = datetime.timedelta(days=1)
TODAY_TEXT = "The Board shall consist of three directors elected by the Owners."
NEW_TEXT = "The Board shall consist of five directors elected by the Owners."


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _events(name):
    return AuditEvent.objects.filter(action=name).count()


@pytest.fixture
def w():
    board = make_member(board=True, lots=[LotFactory()])
    owners = [make_member(lots=[LotFactory()]) for _ in range(4)]
    manager = make_member(roles=[Role.MANAGER])
    for key, value in (("vote.quorum_percent", "20"), ("vote.pass_percent", "51")):
        community.set_rule(key=key, value=value, citation="Bylaws § 3.1 (test)", actor=board)
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Community room",
        starts_at=timezone.now() + 30 * DAY,
        actor=board,
    )
    return {"board": board, "owners": owners, "manager": manager, "meeting": meeting}


def _noticed(meeting, days_before=20):
    Meeting.objects.filter(pk=meeting.pk).update(
        notice_sent_at=meeting.starts_at - days_before * DAY
    )
    meeting.refresh_from_db()


def _change(**over):
    data = {
        "document": "bylaws",
        "kind": "change",
        "section": "3.2",
        "heading": "Number of directors",
        "current_text": TODAY_TEXT,
        "proposed_text": NEW_TEXT,
        "reason": "More owners to share the work.",
        "impact": "Two more seats at the next election.",
        "special_matter": "no",
    }
    data.update(over)
    return data


def _ballot(w, *changes, teller=True):
    ballot = amendments.create_ballot(
        title="2027 amendments",
        purpose="Bring the documents up to date with how we run the community.",
        meeting=w["meeting"],
        actor=w["board"],
    )
    for data in changes or (_change(),):
        amendments.save_amendment(ballot, data, actor=w["board"])
    if teller:
        amendments.name_teller(ballot, person=_person(w["owners"][3]), actor=w["board"])
    return ballot


def _open(w, ballot):
    _noticed(w["meeting"])
    ballot, _sent = amendments.open_ballot(ballot, actor=w["board"])
    return ballot


# --- Drafting ------------------------------------------------------------------------------


def test_only_the_board_drafts_a_ballot(w):
    with pytest.raises(PermissionDenied):
        amendments.create_ballot(title="X", purpose="Y", meeting=w["meeting"], actor=w["owners"][0])
    with pytest.raises(PermissionDenied):
        amendments.create_ballot(title="X", purpose="Y", meeting=w["meeting"], actor=w["manager"])
    ballot = _ballot(w)
    with pytest.raises(PermissionDenied):
        amendments.save_amendment(ballot, _change(), actor=w["owners"][0])
    assert _events("amendment.ballot_created") == 1
    assert _events("amendment.added") == 1


def test_a_ballot_needs_a_purpose_and_a_coming_owners_meeting(w):
    with pytest.raises(amendments.AmendmentError, match="what the amendments are for"):
        amendments.create_ballot(title="X", purpose=" ", meeting=w["meeting"], actor=w["board"])
    board_meeting = gov.create_meeting(
        title="Board",
        kind="board",
        location="Community room",
        starts_at=timezone.now() + 3 * DAY,
        actor=w["board"],
    )
    with pytest.raises(amendments.AmendmentError, match="owners' meeting"):
        amendments.create_ballot(title="X", purpose="Y", meeting=board_meeting, actor=w["board"])


@pytest.mark.parametrize(
    "over,message",
    [
        ({"reason": ""}, "reason"),
        ({"impact": ""}, "impact"),
        ({"section": ""}, "section number"),
        ({"proposed_text": TODAY_TEXT}, "same as today"),
        ({"kind": "rewrite", "proposed_text": ""}, "proposed text"),
        ({"kind": "strike", "applies_instead": ""}, "what applies"),
        ({"kind": "add", "proposed_text": ""}, "new section"),
        ({"kind": "move", "moves_to_document": "bylaws"}, "other document"),
        ({"kind": "move", "moves_to_document": "declaration"}, "section number it takes"),
        ({"document": "rules"}, "Declaration or the Bylaws"),
        ({"special_matter": ""}, "5219"),
        ({"special_matter": "maybe"}, "5219"),
    ],
)
def test_each_kind_of_change_says_what_it_needs(w, over, message):
    ballot = _ballot(w, teller=False)
    with pytest.raises(amendments.AmendmentError, match=message):
        amendments.save_amendment(ballot, _change(**over), actor=w["board"])


def test_kinds_of_change_keep_only_what_they_use(w):
    ballot = _ballot(w, teller=False)
    struck = amendments.save_amendment(
        ballot,
        _change(
            section="3.6",
            kind="strike",
            applies_instead="The Act applies.",
            proposed_text="ignored",
        ),
        actor=w["board"],
    )
    assert struck.proposed_text == ""
    added = amendments.save_amendment(
        ballot,
        _change(kind="add", section="3.9", current_text="ignored", applies_instead="x"),
        actor=w["board"],
    )
    assert added.current_text == "" and added.applies_instead == ""
    moved = amendments.save_amendment(
        ballot,
        _change(
            section="3.4",
            kind="move",
            moves_to_document="declaration",
            moves_to_section="7.9",
            proposed_text="",
        ),
        actor=w["board"],
    )
    assert moved.proposed_text == TODAY_TEXT
    assert [a.position for a in amendments.amendments(ballot)] == [1, 2, 3, 4]
    amendments.remove_amendment(struck, actor=w["board"])
    assert [a.position for a in amendments.amendments(ballot)] == [1, 2, 3]


def test_sections_come_from_the_library(w):
    from community.models_assistant import AssistantPassage

    for i, (section, text) in enumerate(
        [
            ("13.1", "Amendment. This Declaration may be amended"),
            ("13.1(a)", "by three"),
            ("7.5", "Voting. One vote per Lot."),
            ("Article V", "Use restrictions"),
        ]
    ):
        AssistantPassage.objects.create(
            source="document",
            kind="declaration",
            title="Declaration",
            label=section,
            url="/documents/1/",
            text=text,
            position=i,
            section=section,
        )
    found = amendments.library_sections("declaration")
    assert [s["section"] for s in found] == ["13.1", "7.5"]
    assert "by three" in found[0]["text"]
    ballot = _ballot(w, teller=False)
    made = amendments.add_sections(
        ballot, document="declaration", sections=["7.5", "99.9"], actor=w["board"]
    )
    assert len(made) == 1 and made[0].current_text.startswith("Voting.")
    with pytest.raises(amendments.AmendmentError, match="at least one"):
        amendments.add_sections(ballot, document="declaration", sections=["99"], actor=w["board"])


def test_the_redline_marks_without_color():
    html = str(redline.html(TODAY_TEXT, NEW_TEXT))
    assert '<del class="rl-del">[three]</del>' in html
    assert '<ins class="rl-ins">five</ins>' in html
    assert redline.plain(TODAY_TEXT, NEW_TEXT).count("[three]") == 1
    assert "{five}" in redline.plain(TODAY_TEXT, NEW_TEXT)
    escaped = str(redline.html("a <b>", "a <i>"))
    assert "<b>" not in escaped and "&lt;i&gt;" in escaped


# --- Opening ------------------------------------------------------------------------------


def test_opening_needs_notice_teller_and_closing_by_the_meeting(w):
    ballot = _ballot(w, teller=False)
    with pytest.raises(amendments.AmendmentError, match="14 days"):
        amendments.open_ballot(ballot, actor=w["board"])
    _noticed(w["meeting"], 13)
    with pytest.raises(amendments.AmendmentError, match="14 days"):
        amendments.open_ballot(ballot, actor=w["board"])
    _noticed(w["meeting"], 14)
    with pytest.raises(amendments.AmendmentError, match="start of the meeting"):
        amendments.open_ballot(ballot, closes_at=w["meeting"].starts_at + DAY, actor=w["board"])
    with pytest.raises(amendments.AmendmentError, match="teller"):
        amendments.open_ballot(ballot, actor=w["board"])
    with pytest.raises(PermissionDenied):
        amendments.open_ballot(ballot, actor=w["owners"][0])
    assert Vote.objects.count() == 0  # nothing half-opened


def test_the_teller_is_independent(w):
    ballot = _ballot(w, teller=False)
    with pytest.raises(amendments.AmendmentError, match="board member"):
        amendments.name_teller(ballot, person=_person(w["board"]), actor=w["board"])
    with pytest.raises(amendments.AmendmentError, match="manager"):
        amendments.name_teller(ballot, person=_person(w["manager"]), actor=w["board"])
    with pytest.raises(PermissionDenied):
        amendments.name_teller(ballot, person=_person(w["owners"][1]), actor=w["owners"][0])


def test_a_5219d_matter_never_opens(w):
    ballot = _ballot(w, _change(special_matter="yes"))
    _noticed(w["meeting"])
    with pytest.raises(amendments.AmendmentError, match="5219"):
        amendments.open_ballot(ballot, actor=w["board"])


def test_opening_makes_one_formal_vote_per_question_with_its_documents_majority(
    w, django_capture_on_commit_callbacks
):
    ballot = _ballot(
        w,
        _change(),
        _change(
            document="declaration",
            section="13.1",
            current_text="Three-fourths",
            proposed_text="Two-thirds",
        ),
        _change(
            section="3.5", kind="move", moves_to_document="declaration", moves_to_section="7.9"
        ),
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        ballot = _open(w, ballot)
    rows = amendments.amendments(ballot)
    assert [a.vote.vote_type for a in rows] == [
        "bylaws_amendment",
        "declaration_amendment",
        "bylaws_amendment",
    ]
    for a in rows:
        assert a.vote.status == VoteStatus.OPEN
        assert a.vote.meeting_id == w["meeting"].pk
        assert a.vote.closes_at == w["meeting"].starts_at
        assert [o.label for o in a.vote.options.all()] == ["For", "Against"]
        assert a.vote.threshold_basis == "all"
    assert rows[1].vote.pass_percent == 75
    assert rows[2].also_vote_type == "declaration_amendment"
    assert rows[2].also_pass_percent == 75
    # One email per owner with a login for the whole ballot, never one per question.
    ballot_mail = [m for m in mail.outbox if "proposed amendments" in m.subject.lower()]
    assert len(ballot_mail) == 5  # the board member and the four owners: the homes' owners
    assert not [m for m in mail.outbox if "Voting is open" in m.subject]
    assert _events("amendment.ballot_opened") == 1


def test_an_open_ballot_is_fixed(w):
    ballot = _open(w, _ballot(w))
    a = amendments.amendments(ballot)[0]
    with pytest.raises(amendments.AmendmentError, match="open"):
        amendments.save_amendment(ballot, _change(), amendment=a, actor=w["board"])
    with pytest.raises(amendments.AmendmentError, match="open"):
        amendments.remove_amendment(a, actor=w["board"])
    # The database refuses too.
    with pytest.raises(DatabaseError), transaction.atomic():
        Amendment.objects.filter(pk=a.pk).update(reason="changed")
    with pytest.raises(DatabaseError), transaction.atomic():
        AmendmentBallot.objects.filter(pk=ballot.pk).update(purpose="changed")
    with pytest.raises(DatabaseError), transaction.atomic():
        AmendmentBallot.objects.filter(pk=ballot.pk).update(status="draft")


# --- Voting, teller and results -------------------------------------------------------------


def _home(user):
    from core import policy

    return next(iter(policy.roles_for(user).owned_lot_ids))


def test_owners_vote_on_each_amendment_separately(w):
    ballot = _open(
        w,
        _ballot(
            w,
            _change(),
            _change(document="declaration", section="13.1", current_text="A", proposed_text="B"),
        ),
    )
    first, second = amendments.amendments(ballot)
    owner = w["owners"][0]
    assert amendments.ballot_page(ballot, owner)["can_vote"]
    with pytest.raises(amendments.AmendmentError, match="at least one"):
        amendments.cast(ballot, lot_id=_home(owner), choices={}, actor=owner)
    amendments.cast(ballot, lot_id=_home(owner), choices={first.pk: "for"}, actor=owner)
    page = amendments.ballot_page(ballot, owner)
    assert page["can_vote"]  # the second is still open for this home
    amendments.cast(ballot, lot_id=_home(owner), choices={second.pk: "against"}, actor=owner)
    assert not amendments.ballot_page(ballot, owner)["can_vote"]
    assert (
        Ballot.objects.unscoped("test: the home's ballots").filter(lot_id=_home(owner)).count() == 2
    )
    # Never for someone else's home.
    other = w["owners"][1]
    with pytest.raises(amendments.AmendmentError):
        amendments.cast(ballot, lot_id=_home(owner), choices={first.pk: "for"}, actor=other)
    # The manager owns no home.
    with pytest.raises((amendments.AmendmentError, PermissionDenied)):
        amendments.cast(ballot, lot_id=_home(owner), choices={first.pk: "for"}, actor=w["manager"])


def _after_close(w):
    """Travel past the meeting's start, where absentee voting closed; the meeting was held."""
    Meeting.objects.filter(pk=w["meeting"].pk).update(status="held")
    return time_machine.travel(w["meeting"].starts_at + DAY, tick=False)


def test_results_wait_for_the_teller_and_use_each_documents_majority(w, client):
    ballot = _open(
        w,
        _ballot(
            w,
            _change(),
            _change(document="declaration", section="13.1", current_text="A", proposed_text="B"),
        ),
    )
    first, second = amendments.amendments(ballot)
    voters = [w["board"], *w["owners"][:3]]  # 4 of 5 homes
    for user in voters:
        amendments.cast(
            ballot,
            lot_id=_home(user),
            choices={first.pk: "for", second.pk: "for" if user != voters[-1] else "against"},
            actor=user,
        )
    assert amendments.state(ballot) == "open"
    with pytest.raises(amendments.AmendmentError, match="after voting closes"):
        amendments.certify(ballot, actor=w["owners"][3])
    with _after_close(w):
        assert amendments.state(ballot) == "counting"
        url = reverse("amendment_ballot", args=[ballot.pk])
        client.force_login(w["owners"][0])
        assert 'data-testid="result"' not in client.get(url).content.decode()
        client.force_login(w["board"])
        page = client.get(url).content.decode()
        assert 'data-testid="result"' not in page and 'data-testid="counting"' in page
        with pytest.raises(amendments.AmendmentError):
            amendments.certify(ballot, actor=w["board"])  # the teller has a login
        with pytest.raises(PermissionDenied):
            amendments.certify(ballot, actor=w["owners"][0])  # not the teller
        client.force_login(w["owners"][3])  # the teller sees the count to check it
        assert client.get(url).content.decode().count('data-testid="result"') == 2
        amendments.certify(ballot, actor=w["owners"][3])
        assert amendments.state(ballot) == "certified"
        out = {r["amendment"].pk: r for r in amendments.results(ballot)}
        # Bylaws: 51% of 5 homes = 3 For needed; 4 For: passed.
        assert out[first.pk]["needed"] == 3 and out[first.pk]["passed"]
        # Declaration: 75% of 5 homes = 4 For needed; 3 For: not passed.
        assert out[second.pk]["needed"] == 4 and not out[second.pk]["passed"]
        client.force_login(w["owners"][0])
        assert client.get(url).content.decode().count('data-testid="result"') == 2
    assert _events("amendment.ballot_certified") == 1


def test_a_move_needs_both_majorities(w):
    ballot = _open(
        w,
        _ballot(w, _change(kind="move", moves_to_document="declaration", moves_to_section="7.9")),
    )
    (move,) = amendments.amendments(ballot)
    for user in [w["board"], *w["owners"][:2]]:  # 3 of 5: Bylaws yes, Declaration no
        amendments.cast(ballot, lot_id=_home(user), choices={move.pk: "for"}, actor=user)
    with _after_close(w):
        amendments.certify(ballot, actor=w["owners"][3])
    (row,) = amendments.results(ballot)
    assert row["needed"] == 3 and row["also_needed"] == 4
    assert not row["passed"]


# --- Pages ------------------------------------------------------------------------------------


def test_drafts_are_the_boards_alone(w, client):
    ballot = _ballot(w)
    url = reverse("amendment_ballot", args=[ballot.pk])
    client.force_login(w["owners"][0])
    assert client.get(url).status_code == 404
    assert client.get(reverse("amendment_add", args=[ballot.pk])).status_code == 404
    assert client.post(reverse("amendment_open", args=[ballot.pk])).status_code == 404
    assert client.get(reverse("amendment_new")).status_code == 403
    client.force_login(w["board"])
    page = client.get(url).content.decode()
    assert "Open the ballot" in page and "Number of directors" in page


def test_the_owners_page_shows_each_amendment_and_casts(w, client):
    ballot = _open(w, _ballot(w))
    (a,) = amendments.amendments(ballot)
    owner = w["owners"][0]
    client.force_login(owner)
    page = client.get(reverse("amendment_ballot", args=[ballot.pk])).content.decode()
    assert 'data-testid="redline"' in page and "[three]" in page
    assert "More owners to share the work." in page and "Two more seats" in page
    assert 'data-testid="legend"' in page
    response = client.post(
        reverse("amendment_cast", args=[ballot.pk]), {"lot": _home(owner), f"q{a.pk}": "for"}
    )
    assert response.status_code == 302
    assert (
        Ballot.objects.unscoped("test: the home's ballot")
        .filter(vote=a.vote, lot_id=_home(owner))
        .exists()
    )
    # Each question's own vote page and actions go to the ballot.
    r = client.get(reverse("vote_detail", args=[a.vote.pk]))
    assert r.status_code == 302 and r.url.startswith(reverse("amendment_ballot", args=[ballot.pk]))
    client.force_login(w["board"])
    client.post(reverse("vote_action", args=[a.vote.pk, "close"]), {"reason": "x"})
    a.vote.refresh_from_db()
    assert a.vote.status == VoteStatus.OPEN


def test_the_voting_list_shows_the_ballot_once(w, client):
    ballot = _open(w, _ballot(w, _change(), _change(section="3.3")))
    client.force_login(w["owners"][0])
    page = client.get(reverse("voting")).content.decode()
    url = reverse("amendment_ballot", args=[ballot.pk])
    assert page.count(f'class="title row-main" href="{url}"') == 1  # one row in the list
    assert page.count(f'<a href="{url}">Vote: {ballot.title}') == 1  # one line waiting
    assert "Amendment 1:" not in page and "Amendment 2:" not in page


def test_homes_no_email_reaches_get_the_cover_letter(w):
    from comms.models import Mailing
    from core.policy import SYSTEM

    paper_lot = LotFactory(street_address="4 Paper Way")
    person = community.record_person(display_name="Paper Owner (demo)", email="", actor=SYSTEM)
    community.record_ownership(
        person=person, lot=paper_lot, start_date=datetime.date(2026, 1, 1), actor=SYSTEM
    )
    ballot = _open(w, _ballot(w, _change(), _change(section="3.3")))
    mailings = list(
        Mailing.objects.unscoped("test").filter(shared_values__amendment_ballot_id=ballot.pk)
    )
    assert len(mailings) == 1  # one batch for the whole ballot
    body = mailings[0].body
    assert "What the amendments are for" in body
    assert "Bring the documents up to date" in body
    assert "1. Bylaws § 3.2 (Number of directors): Change the wording" in body
    assert mailings[0].homes_count == 1
    # A second preparation adds nothing.
    from governance import paper_voting

    assert paper_voting.prepare(ballot, actor=w["board"]) == 0


def test_a_question_is_never_certified_on_its_own(w, client):
    ballot = _open(w, _ballot(w))
    (a,) = amendments.amendments(ballot)
    with _after_close(w):
        client.force_login(w["owners"][3])  # the teller
        r = client.post(reverse("vote_certify", args=[a.vote.pk]), {"absentee_ballots": "9"})
    assert r.status_code == 404
    assert _events("vote.absentee_certified") == 0


def test_a_picked_section_opens_only_once_the_5219d_question_is_answered(w):
    from community.models_assistant import AssistantPassage

    AssistantPassage.objects.create(
        source="document",
        kind="bylaws",
        title="Bylaws",
        label="3.2",
        url="/documents/1/",
        text=TODAY_TEXT,
        position=0,
        section="3.2",
    )
    ballot = _ballot(w, _change(section="3.3"))
    (picked,) = amendments.add_sections(
        ballot, document="bylaws", sections=["3.2"], actor=w["board"]
    )
    assert picked.special_matter == ""
    _noticed(w["meeting"])
    with pytest.raises(amendments.AmendmentError, match="5219"):
        amendments.open_ballot(ballot, actor=w["board"])
    amendments.save_amendment(ballot, _change(), amendment=picked, actor=w["board"])
    amendments.open_ballot(ballot, actor=w["board"])


def test_who_voted_is_never_exported_for_a_question(w, client):
    ballot = _open(w, _ballot(w))
    (a,) = amendments.amendments(ballot)
    client.force_login(w["board"])
    assert client.get(reverse("vote_who_voted_csv", args=[a.vote.pk])).status_code == 404


def test_a_new_section_never_reuses_a_number(w):
    from community.models_assistant import AssistantPassage

    AssistantPassage.objects.create(
        source="document",
        kind="bylaws",
        title="Bylaws",
        label="3.2",
        url="/documents/1/",
        text=TODAY_TEXT,
        position=0,
        section="3.2",
    )
    AssistantPassage.objects.create(
        source="document",
        kind="declaration",
        title="Declaration",
        label="7.5",
        url="/documents/2/",
        text="One vote per Lot.",
        position=0,
        section="7.5",
    )
    ballot = _ballot(w, teller=False)
    with pytest.raises(amendments.AmendmentError, match="already exists"):
        amendments.save_amendment(ballot, _change(kind="add"), actor=w["board"])
    with pytest.raises(amendments.AmendmentError, match="already exists"):
        amendments.save_amendment(
            ballot,
            _change(kind="move", moves_to_document="declaration", moves_to_section="7.5"),
            actor=w["board"],
        )
    added = amendments.save_amendment(ballot, _change(kind="add", section="3.9"), actor=w["board"])
    with pytest.raises(amendments.AmendmentError, match="already names"):
        amendments.save_amendment(ballot, _change(kind="add", section="3.9"), actor=w["board"])
    # A typed section the library can't read, changed by one amendment, is
    # never added by another; and the other way round.
    amendments.save_amendment(ballot, _change(section="4.4"), actor=w["board"])
    with pytest.raises(amendments.AmendmentError, match="already names"):
        amendments.save_amendment(ballot, _change(kind="add", section="4.4"), actor=w["board"])
    with pytest.raises(amendments.AmendmentError, match="already names"):
        amendments.save_amendment(ballot, _change(section="3.9"), actor=w["board"])
    # Never two treatments of one section (a move and a strike of 4.4).
    with pytest.raises(amendments.AmendmentError, match="one amendment per section"):
        amendments.save_amendment(
            ballot,
            _change(
                section="4.4", kind="move", moves_to_document="declaration", moves_to_section="7.9"
            ),
            actor=w["board"],
        )
    # Saving the same amendment again is fine.
    amendments.save_amendment(
        ballot, _change(kind="add", section="3.9"), amendment=added, actor=w["board"]
    )
