"""Full review 2026-12-28, governance G4: own-matter recusal goes by the person, not the
login, and a written consent waiting for someone who cannot sign in says so.
Fictional data only."""

import pytest

from community import services as community
from community.models import SeatType
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core.policy import SYSTEM
from governance import agenda
from governance.tests import test_live_meeting_090 as live

pytestmark = pytest.mark.django_db


def _director_without_login(lot=None):
    person = PersonFactory(email="", display_name="Dana Hillcrest")
    community.record_board_seat(
        person=person, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(200), actor=SYSTEM
    )
    if lot is not None:
        community.record_ownership(person=person, lot=lot, start_date=days_ago(300), actor=SYSTEM)
    return person


def _item_about(lot, title, chair, meeting=None):
    return agenda.add_item(
        title=title,
        kind="other",
        meeting=meeting,
        needs_decision=True,
        motion_text=f"Moved: {title}.",
        subject_lot=lot,
        actor=chair,
    )


def test_g4_a_director_without_a_login_is_left_out_of_their_own_homes_matter():
    lot_a, lot_b = LotFactory(), LotFactory()
    with_login = make_member(board=True, lots=[lot_a])  # the same kind of tie, with a login
    other = make_member(board=True)
    chair = make_member(board=True)
    dana = _director_without_login(lot_b)
    m = live._meeting(chair)
    a = _item_about(lot_a, "Waive the fine at the first home", chair, m)
    b = _item_about(lot_b, "Waive the fine at the second home", chair, m)
    _eligible_a, excluded_a = agenda.voters(a)
    eligible_b, excluded_b = agenda.voters(b)
    # The same for both: each is left out of their own home's item, and only of that one.
    assert [p.pk for p in excluded_a] == [agenda._person(with_login).pk]
    assert [p.pk for p in excluded_b] == [dana.pk]
    assert dana.pk in {p.pk for p in _eligible_a}
    assert dana.pk not in {p.pk for p in eligible_b}
    # No vote is asked or counted for her: without it 1 to 1 is not adopted.
    votes = {
        agenda._person(with_login).pk: "absent",
        agenda._person(chair).pk: "approve",
        agenda._person(other).pk: "object",
    }
    agenda.record_meeting_votes(b, votes=votes, actor=chair)
    b.refresh_from_db()
    assert b.state == "failed"
    decision = agenda.latest_decision(b)
    assert decision.excluded == [dana.pk] and dana.pk not in decision.eligible


def test_g4_a_written_consent_on_her_home_does_not_wait_for_her_signature():
    lot = LotFactory()
    chair, other = make_member(board=True), make_member(board=True)
    dana = _director_without_login(lot)
    item = _item_about(lot, "Waive the fine at the home", chair)
    decision = agenda.send(item, path="consent", actor=chair)
    assert dana.pk in decision.excluded and dana.pk not in agenda.asked(decision)
    assert not agenda.signers_without_login(decision)
    for u in (chair, other):
        agenda.sign(decision, approve=True, actor=u)
    item.refresh_from_db()
    assert item.state in ("adopted", "recorded")


def test_g4_a_consent_waiting_for_someone_who_cannot_sign_in_says_so_at_the_top():
    chair, other = make_member(board=True), make_member(board=True)
    dana = _director_without_login()
    item = agenda.add_item(
        title="Adopt the snow policy",
        kind="other",
        needs_decision=True,
        motion_text="Resolved, to adopt the snow policy.",
        actor=chair,
    )
    decision = agenda.send(item, path="consent", actor=chair)
    assert dana.pk in agenda.asked(decision)
    assert [p.pk for p in agenda.signers_without_login(decision)] == [dana.pk]
    page = live._client(other).get(f"/board/agenda/{item.pk}/").content.decode()
    assert 'data-testid="consent-no-login"' in page
    assert "Waiting for Dana Hillcrest, who cannot sign in to the portal yet." in page
    assert page.index('data-testid="consent-no-login"') < page.index('data-testid="consent-motion"')
    # Everyone who can sign in: nothing is said.
    plain = agenda.add_item(
        title="Adopt the leaf policy",
        kind="other",
        needs_decision=True,
        motion_text="Resolved, to adopt the leaf policy.",
        actor=chair,
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            agenda, "serving_people", lambda on=None: [agenda._person(chair), agenda._person(other)]
        )
        second = agenda.send(plain, path="consent", actor=chair)
        assert not agenda.signers_without_login(second)
