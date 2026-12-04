"""Paper voting notices for homes no ballot email reaches, the shared-home
warning on the ballot, and co-owners told their home has voted (0.60.0).
Fictional data only."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import papermail
from comms.models import Mailing, MailingKind
from community import services as community
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core import my_items, policy
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from governance import elections, paper_voting
from governance import services as gov
from governance.models import VoteKind
from governance.tests.helpers import legacy_poll, window_kw

pytestmark = pytest.mark.django_db
SHARED = "Your ballot counts for the whole home"


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _add_owner(lot, user=None, name="Co Owner (demo)"):
    person = (
        _person(user)
        if user is not None
        else community.record_person(display_name=name, email="", actor=SYSTEM)
    )
    community.record_ownership(
        person=person, lot=lot, start_date=datetime.date(2026, 1, 1), actor=SYSTEM
    )
    return person


@pytest.fixture
def w():
    board = make_member(board=True, lots=[LotFactory(street_address="1 Board Lane")])
    shared_lot = LotFactory(street_address="2 Shared Way")
    a = make_member(lots=[shared_lot])  # two owners with logins on one home
    b = make_member()
    _add_owner(shared_lot, b)
    other = make_member(lots=[LotFactory(street_address="3 Other Way")])
    paper_lot = LotFactory(street_address="4 Paper Way")
    _add_owner(paper_lot, name="Paper Owner (demo)")
    _add_owner(paper_lot, name="Paper Spouse (demo)")
    community.set_rule(key="vote.quorum_percent", value="50", citation="Bylaws §2.6", actor=board)
    community.set_rule(key="vote.pass_percent", value="51", citation="Bylaws §2.7", actor=board)
    return {
        "board": board,
        "a": a,
        "b": b,
        "other": other,
        "shared_lot": shared_lot,
        "paper_lot": paper_lot,
    }


def _mailings():
    return Mailing.objects.unscoped("test")


def _formal(w, title="Repave the pond path?"):
    vote = gov.create_vote(
        title=title, kind=VoteKind.FORMAL, options=["Yes", "No"], actor=w["board"]
    )
    return gov.open_vote(vote, actor=w["board"], **window_kw())


def _election(w):
    e = elections.create_election(title="2027 election", seats=1, actor=w["board"])
    elections.nominate(e, person=_person(w["other"]), actor=w["other"])
    return elections.open_voting(e, actor=w["board"], **window_kw())


# --- Paper voting notices -------------------------------------------------------------------


def test_opening_a_formal_vote_prepares_one_letter_per_unreached_home(w):
    vote = _formal(w)
    [mailing] = _mailings().filter(kind=MailingKind.VOTING)
    assert mailing.shared_values == {"vote_id": vote.pk}
    assert mailing.homes_count == mailing.letters_count == 1  # both paper owners, one letter
    [group] = mailing.groups
    assert group["lot"] == w["paper_lot"].pk and len(group["people"]) == 2
    assert "Repave the pond path?" in mailing.body and "invitation code" in mailing.body
    # The code is on the invitation's own page, mailed with the welcome letter
    # (owner 2026-12-04, "Enclosures by letter"): not "in" the welcome letter.
    assert "code mailed with your welcome letter" in mailing.body
    event = AuditEvent.objects.get(action="vote.paper_notices_prepared")
    assert event.metadata == {"kind": "vote", "homes": 1}
    # The board is asked to send it.
    titles = [i.title for i in my_items.items_for(w["board"])]
    assert "Send the paper voting notices (1 home)" in titles
    assert "Send the paper voting notices (1 home)" not in [
        i.title for i in my_items.items_for(w["a"])
    ]
    papermail.record_mailed(mailing, actor=w["board"], mailed_on=timezone.localdate())
    assert papermail.closing_event(mailing) is not None
    assert "Send the paper voting notices (1 home)" not in [
        i.title for i in my_items.items_for(w["board"])
    ]


def test_an_election_gets_its_own_batch_once(w):
    election = _election(w)
    [mailing] = _mailings().filter(kind=MailingKind.VOTING)
    assert mailing.shared_values == {"election_id": election.pk}
    assert "board election" in mailing.body
    assert paper_voting.prepare(election, actor=w["board"]) == 0  # one batch per opening
    assert _mailings().filter(kind=MailingKind.VOTING).count() == 1


def test_no_letter_when_every_home_is_reached(w):
    from community.tests.factories import UserFactory

    # Give one of the paper owners a login: the home is reached by email now.
    with system_access("t"):
        person = Person.objects.get(display_name="Paper Owner (demo)")
        Person.objects.filter(pk=person.pk).update(user=UserFactory())
    assert w["paper_lot"].pk not in paper_voting.unreached_lot_ids()
    _formal(w)
    assert not _mailings().filter(kind=MailingKind.VOTING).exists()
    assert not AuditEvent.objects.filter(action="vote.paper_notices_prepared").exists()


def test_the_voting_notice_prints_in_the_house_style(w):
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    profile.legal_name = "Oak Creek Farms Homeowners Association"
    profile.letter_contact = "the management office (demo)"
    profile.save()
    _formal(w)
    mailing = _mailings().get(kind=MailingKind.VOTING)
    data, pages = papermail.letters_pdf(mailing, duplex=False)
    text = pdf_text(data)
    assert pages >= 1
    assert "Oak Creek Farms Homeowners Association" in text  # letterhead, {association}
    assert "Paper Owner (demo)" in text and "4 Paper Way" in text  # the window address
    assert "the management office (demo)" in text  # {contact} filled
    assert "{contact}" not in text and "{association}" not in text


# --- The shared-home warning ----------------------------------------------------------------


def test_ballot_page_warns_a_co_owner_and_not_a_sole_owner(client, w):
    vote = _formal(w)
    client.force_login(w["a"])
    page = client.get(reverse("vote_detail", args=[vote.pk])).content.decode()
    assert SHARED in page and "(2 Shared Way" in page
    assert 'data-confirm-extra="Your ballot counts for the whole home' in page
    client.force_login(w["other"])
    page = client.get(reverse("vote_detail", args=[vote.pk])).content.decode()
    assert SHARED not in page


def test_election_ballot_warns_a_co_owner(client, w):
    election = _election(w)
    client.force_login(w["b"])
    page = client.get(reverse("election_detail", args=[election.pk])).content.decode()
    assert SHARED in page and "data-confirm-extra=" in page


# --- Co-owners told -------------------------------------------------------------------------


def test_co_owner_emailed_when_the_home_votes_never_the_choice(
    w, django_capture_on_commit_callbacks
):
    vote = _formal(w)
    mail.outbox.clear()
    yes = vote.options.get(label="Yes")
    with django_capture_on_commit_callbacks(execute=True):
        gov.cast_ballot(vote, option_id=yes.pk, lot_id=w["shared_lot"].pk, actor=w["a"])
    [msg] = mail.outbox
    assert msg.to == [w["b"].email]  # the other co-owner, not the one who cast
    assert "has voted in Repave the pond path?" in msg.subject
    assert _person(w["a"]).display_name in msg.body
    assert "Yes" not in msg.body and "No" not in msg.body.split()  # never the choice
    assert w["other"].email not in [m.to[0] for m in mail.outbox]  # another home: nothing
    event = AuditEvent.objects.get(action="vote.co_owners_told")
    assert event.metadata == {"kind": "vote", "count": 1}


def test_a_sole_owner_ballot_emails_nobody(w, django_capture_on_commit_callbacks):
    vote = _formal(w)
    mail.outbox.clear()
    lot = next(iter(policy.roles_for(w["other"]).owned_lot_ids))
    with django_capture_on_commit_callbacks(execute=True):
        gov.cast_ballot(
            vote, option_id=vote.options.get(label="No").pk, lot_id=lot, actor=w["other"]
        )
    assert mail.outbox == []
    assert not AuditEvent.objects.filter(action="vote.co_owners_told").exists()


def test_election_ballot_tells_the_co_owner(w, django_capture_on_commit_callbacks):
    election = _election(w)
    mail.outbox.clear()
    cand = elections.ballot_candidates(election).get()
    with django_capture_on_commit_callbacks(execute=True):
        elections.cast_election_ballot(
            election, lot_id=w["shared_lot"].pk, candidate_ids=[cand.pk], actor=w["b"]
        )
    [msg] = mail.outbox
    assert msg.to == [w["a"].email] and "2027 election" in msg.subject
    assert _person(w["other"]).display_name not in msg.body  # never who was chosen


def test_informal_polls_tell_nobody(w, django_capture_on_commit_callbacks):
    poll = legacy_poll(w["board"])
    gov.open_vote(poll, actor=w["board"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        gov.cast_ballot(poll, option_id=poll.options.first().pk, actor=w["a"])
    assert mail.outbox == []
