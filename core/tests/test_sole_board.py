"""The sole board member (D177, owner 2026-12-08): while exactly one person
holds a board seat, that member completes every board step alone with a
fresh second factor (own matters, two-person rules, self-recorded ownership
and offices), each recorded append-only and audited; never without the fresh
check; never for a board seat; never for anyone else; never after removing a
colleague in the last 90 days; and it ends when a second member is seated,
who then reads and acknowledges the list. All data here is fictional."""

from __future__ import annotations

import datetime
import time
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import register_import as ri
from community import services as community
from community.models import BoardSeat, Ownership, Person, Role, SeatType
from community.services import CommunityError
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import conflicts, fresh_mfa, setup_mode, sole_board
from core.models import SoleBoardAcknowledgement, SoloApproval
from core.my_items import items_for
from core.policy import SYSTEM
from core.scoping import system_access
from documents.models import ScanResult

pytestmark = pytest.mark.django_db

HEADER = "lot,street_address,owner_name,owner_email,owner_since,ownership_type"


def fresh(user):
    return SimpleNamespace(
        user=user,
        method="POST",
        session={
            fresh_mfa.SESSION_KEY: [
                {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
            ]
        },
        META={},
        path="/",
    )


def stale(user):
    return SimpleNamespace(user=user, method="POST", session={}, META={}, path="/")


def _mfa(client, user):
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _person(user) -> Person:
    with system_access("t"):
        return Person.objects.get(user=user)


def _sole_rows():
    return SoloApproval.objects.filter(basis=sole_board.BASIS)


def _ended_colleague_seat():
    """A seat that ended long ago (no audit: before the portal), so that a
    new seat needs a second approval (two seats ever, D66)."""
    with system_access("t"):
        return BoardSeat.objects.create(
            person=PersonFactory(),
            seat_type=SeatType.OWNER_ELECTED,
            term_start=days_ago(900),
            ended_on=days_ago(400),
            end_reason="term_expired",
        )


@pytest.fixture
def sole():
    return make_member(board=True)


# --- When it holds -----------------------------------------------------------------------


def test_holds_with_one_board_member_only(sole):
    assert sole_board.holds() and sole_board.applies(sole)
    assert sole_board.may_act_alone(sole, fresh(sole))
    assert not sole_board.may_act_alone(sole, stale(sole))
    other = make_member(board=True)
    assert not sole_board.holds()
    assert not sole_board.applies(sole) and not sole_board.applies(other)
    assert not sole_board.may_act_alone(sole, fresh(sole))


def test_non_board_roles_gain_nothing(sole):
    for role in (Role.SYSADMIN, Role.MANAGER):
        user = make_member(roles=[role])
        assert not sole_board.applies(user)
        assert not sole_board.may_act_alone(user, fresh(user))
        assert not setup_mode.may_act_alone(user, fresh(user))
    lot = LotFactory()
    owner = make_member(lots=[lot])
    assert not sole_board.applies(owner)
    assert not sole_board.may_act_alone(owner, fresh(owner))


def test_a_manager_still_cannot_advance_their_own_home(sole):
    lot = LotFactory()
    manager = make_member(roles=[Role.MANAGER], lots=[lot])
    with pytest.raises(conflicts.OwnMatterError):
        conflicts.refuse(manager, lot, area="account", action="t", request=fresh(manager))


def test_removing_a_colleague_withholds_the_rule_for_90_days(monkeypatch):
    b1 = make_member(board=True)
    b2 = make_member(board=True)
    with system_access("t"):
        seat = BoardSeat.objects.active().get(person__user=b2)
    community.end_board_seat(seat, reason="removed", actor=b1)
    assert sole_board.holds()
    assert not sole_board.applies(b1)
    assert not sole_board.may_act_alone(b1, fresh(b1))
    later = timezone.now() + datetime.timedelta(days=sole_board.GUARD_DAYS + 1)
    monkeypatch.setattr(sole_board.timezone, "now", lambda: later)
    assert sole_board.applies(b1)


def test_a_colleague_resigning_does_not_withhold_it():
    b1 = make_member(board=True)
    b2 = make_member(board=True)
    with system_access("t"):
        seat = BoardSeat.objects.active().get(person__user=b2)
    community.end_board_seat(seat, reason="resigned", actor=b2)
    assert sole_board.applies(b1)


# --- Own matters (D65) -------------------------------------------------------------------


def test_own_matter_completed_alone_with_a_fresh_check_and_recorded():
    lot = LotFactory()
    b = make_member(board=True, lots=[lot])
    with pytest.raises(conflicts.OwnMatterError) as exc:
        conflicts.refuse(b, lot, area="account", action="t", request=stale(b))
    assert "only board member" in str(exc.value)
    conflicts.refuse(b, lot, area="account", action="t", request=fresh(b))
    row = _sole_rows().get()
    assert row.area == "account" and row.action == "account.t"
    assert row.lot_number == str(lot.number)
    event = AuditEvent.objects.get(action="sole_board.approved_alone")
    assert event.actor_id == b.pk
    assert set(event.metadata) == {"action", "area", "target_type", "target_id"}


def test_two_board_members_bring_back_every_refusal():
    lot = LotFactory()
    b = make_member(board=True, lots=[lot])
    make_member(board=True)
    with pytest.raises(conflicts.OwnMatterError):
        conflicts.refuse(b, lot, area="account", action="t", request=fresh(b))
    with pytest.raises(CommunityError):
        community.record_ownership(
            person=_person(b), lot=LotFactory(), start_date=days_ago(5), actor=b, request=fresh(b)
        )
    assert not _sole_rows().exists()


def test_records_own_ownership_alone():
    lot = LotFactory()
    b = make_member(board=True)
    with pytest.raises(CommunityError) as exc:
        community.record_ownership(
            person=_person(b), lot=lot, start_date=days_ago(5), actor=b, request=stale(b)
        )
    assert "only board member" in str(exc.value)
    community.record_ownership(
        person=_person(b), lot=lot, start_date=days_ago(5), actor=b, request=fresh(b)
    )
    with system_access("t"):
        assert Ownership.objects.active().get(lot=lot).person == _person(b)
    assert _sole_rows().filter(action="self_grant.ownership").exists()
    # Now their own home: a further owner is recorded alone too.
    community.record_ownership(
        person=PersonFactory(), lot=lot, start_date=days_ago(2), actor=b, request=fresh(b)
    )
    assert _sole_rows().filter(action="account.record_ownership").exists()


def test_a_board_seat_for_oneself_is_still_refused(sole):
    with pytest.raises(CommunityError):
        community.record_board_seat(
            person=_person(sole),
            seat_type=SeatType.OWNER_ELECTED,
            term_start=timezone.localdate(),
            actor=sole,
            request=fresh(sole),
        )


def test_records_own_office_alone(sole):
    community.record_office(
        person=_person(sole),
        office="president",
        start_date=timezone.localdate(),
        actor=sole,
        request=fresh(sole),
    )
    assert _sole_rows().filter(action="self_grant.office").exists()


def test_register_import_fills_the_sole_members_own_home(client, monkeypatch):
    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))
    importer = make_member(board=True)
    mine = _person(importer)
    _mfa(client, importer)
    text = f"{HEADER}\n9,118 Fictional Lane,Me Myself,{mine.email},2018-01-05,\n"
    upload = SimpleUploadedFile("register.csv", text.encode(), content_type="text/csv")
    client.post(reverse("register_import"), {"file": upload})
    with system_access("t"):
        from community.models import RegisterImport

        record = RegisterImport.objects.latest("id")
    page = client.get(reverse("register_import_detail", args=[record.pk]))
    assert page.context["result"].own_lots == []
    client.post(
        reverse("register_import_run", args=[record.pk]), {"expect": page.context["fingerprint"]}
    )
    with system_access("t"):
        assert Ownership.objects.active().get(lot__number=9).person == mine
    assert _sole_rows().filter(action="self_grant.ownership").exists()
    assert AuditEvent.objects.filter(action="sole_board.approved_alone").exists()


# --- Two-person rules, the end of the rule and the handover --------------------------------


def test_a_two_person_step_alone_then_the_handover(client, sole):
    _ended_colleague_seat()
    newcomer = make_member()
    _, nomination = community.propose_board_seat(
        person=_person(newcomer),
        seat_type=SeatType.OWNER_ELECTED,
        term_start=timezone.localdate(),
        citation="Bylaws 4.2",
        actor=sole,
    )
    with pytest.raises(CommunityError) as exc:
        community.decide_seat_nomination(nomination, approve=True, actor=sole, request=stale(sole))
    assert "only board member" in str(exc.value)
    community.decide_seat_nomination(nomination, approve=True, actor=sole, request=fresh(sole))
    assert setup_mode.approved_alone(nomination, "seat.approve")
    assert setup_mode.alone_words(nomination) == sole_board.ALONE_WORDS
    assert _sole_rows().filter(action="seat.approve").exists()
    # A second member is seated: the rule ends by itself, audited.
    assert not sole_board.holds()
    assert AuditEvent.objects.filter(action="sole_board.ended").exists()
    assert not sole_board.may_act_alone(sole, fresh(sole))
    # The newcomer reads the list once and acknowledges it.
    titles = [i.title for i in items_for(newcomer)]
    assert "Done alone by the sole board member" in titles
    assert sole_board.unacknowledged(sole) == []  # never one's own steps
    client.force_login(newcomer)
    page = client.get(reverse("sole_board"))
    assert page.status_code == 200
    assert b"seat.approve" in page.content and b"I have read the list" in page.content
    client.post(reverse("sole_board"))
    assert SoleBoardAcknowledgement.objects.filter(by=newcomer).exists()
    assert AuditEvent.objects.filter(action="sole_board.acknowledged").exists()
    assert sole_board.unacknowledged(newcomer) == []
    assert "Done alone by the sole board member" not in [i.title for i in items_for(newcomer)]


def test_the_page_is_board_only(client, sole):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("sole_board")).status_code in (403, 404)
    assert client.post(reverse("sole_board")).status_code in (403, 404)
    assert not SoleBoardAcknowledgement.objects.exists()


def test_the_banner_shows_for_the_sole_member_only(client, sole):
    client.force_login(sole)
    assert b"data-sole-board-banner" in client.get(reverse("sole_board")).content
    other = make_member(board=True)
    client.force_login(other)
    assert b"data-sole-board-banner" not in client.get(reverse("sole_board")).content


def test_records_are_append_only(sole):
    lot = LotFactory()
    community.record_ownership(
        person=_person(sole), lot=lot, start_date=days_ago(5), actor=sole, request=fresh(sole)
    )
    row = _sole_rows().get()
    from django.db import DatabaseError, transaction

    from core.append_only import AppendOnlyError

    with pytest.raises((AppendOnlyError, DatabaseError)), transaction.atomic():
        SoloApproval.objects.filter(pk=row.pk).update(action="changed")


def test_cross_owner_access_unchanged(client, sole):
    """An owner still sees only their own home while the rule holds."""
    from community.models import Lot

    a, b = LotFactory(), LotFactory()
    owner = make_member(lots=[a])
    ids = set(Lot.objects.for_user(owner).values_list("pk", flat=True))
    assert a.pk in ids and b.pk not in ids
    assert not sole_board.may_act_alone(owner, fresh(owner))
    assert SYSTEM is not None


# --- Release review 0.84.0 ----------------------------------------------------------------


def test_a_future_end_date_never_starts_the_rule_early():
    """M1: ending a colleague's seat 100 days ahead: while the seat runs the
    board has two members; after it lapses the guard holds until 90 days
    after the end date, not after the day it was recorded."""
    import time_machine

    b1 = make_member(board=True)
    b2 = make_member(board=True)
    with system_access("t"):
        seat = BoardSeat.objects.active().get(person__user=b2)
    ends = timezone.localdate() + datetime.timedelta(days=100)
    community.end_board_seat(seat, reason="removed", ended_on=ends, actor=b1)
    assert not sole_board.holds()  # the colleague's seat is still active
    assert not sole_board.may_act_alone(b1, fresh(b1))
    with time_machine.travel(ends + datetime.timedelta(days=1), tick=False):
        assert sole_board.holds()
        assert not sole_board.applies(b1)  # 1 day after the end, not 101 after the record
    with time_machine.travel(ends + datetime.timedelta(days=89), tick=False):
        assert not sole_board.applies(b1)
    with time_machine.travel(ends + datetime.timedelta(days=sole_board.GUARD_DAYS + 1), tick=False):
        assert sole_board.applies(b1)


def test_a_sole_member_cannot_add_themselves_to_another_households_home(sole):
    """M3, cross-owner: never an ownership on a home with owners, never an
    account contact on a home they do not own; refused and audited, nothing
    recorded."""
    from community.models import Account, AccountContact

    theirs = LotFactory()
    make_member(lots=[theirs])
    with pytest.raises(CommunityError, match="already has owners"):
        community.record_ownership(
            person=_person(sole), lot=theirs, start_date=days_ago(5), actor=sole,
            request=fresh(sole),
        )  # fmt: skip
    with system_access("t"):
        account = Account.objects.get(lot=theirs, closed_on__isnull=True)
    with pytest.raises(CommunityError, match="only on a home you own"):
        community.add_account_contact(
            account, person=_person(sole), kind="view_only", actor=sole, request=fresh(sole)
        )
    with system_access("t"):
        assert not Ownership.objects.active().filter(lot=theirs, person=_person(sole)).exists()
        assert not AccountContact.objects.filter(person=_person(sole)).exists()
    assert AuditEvent.objects.filter(action="sole_board.self_grant_refused").count() == 2
    assert not _sole_rows().exists()
    # An empty home is still theirs to record, recorded on the done-alone list.
    empty = LotFactory()
    community.record_ownership(
        person=_person(sole), lot=empty, start_date=days_ago(5), actor=sole, request=fresh(sole)
    )
    row = _sole_rows().get(action="self_grant.ownership")
    assert row.lot_number == str(empty.number)


def test_the_import_records_the_sole_member_and_their_co_owner(client, monkeypatch):
    """M3 with the owner's case: the importer is recorded first while the home
    has no owner, then the co-owner listed with them."""
    monkeypatch.setattr(ri, "scan", lambda f: (ScanResult.CLEAN, "test"))
    importer = make_member(board=True)
    mine = _person(importer)
    _mfa(client, importer)
    text = (
        f"{HEADER}\n"
        "9,118 Fictional Lane,Robin Coowner,robin.coowner@example.com,2018-01-05,joint\n"
        f"9,118 Fictional Lane,Me Myself,{mine.email},2018-01-05,joint\n"
    )
    upload = SimpleUploadedFile("register.csv", text.encode(), content_type="text/csv")
    client.post(reverse("register_import"), {"file": upload})
    from community.models import RegisterImport

    with system_access("t"):
        record = RegisterImport.objects.latest("id")
    page = client.get(reverse("register_import_detail", args=[record.pk]))
    client.post(
        reverse("register_import_run", args=[record.pk]), {"expect": page.context["fingerprint"]}
    )
    with system_access("t"):
        people = set(
            Ownership.objects.active().filter(lot__number=9).values_list("person_id", flat=True)
        )
    assert mine.pk in people and len(people) == 2


def test_a_step_alone_and_a_new_seat_share_one_lock(monkeypatch):
    """Aikido #16: the sole-board re-check and recording a seat take the same
    advisory lock, so a seat cannot commit between the re-check and the step."""
    from core import locks

    taken = []
    real = locks.lock

    def spy(model_or_table, *keys, **kw):
        taken.append((model_or_table, keys))
        return real(model_or_table, *keys, **kw)

    monkeypatch.setattr(locks, "lock", spy)
    lot = LotFactory()
    b = make_member(board=True, lots=[lot])
    from django.db import transaction

    with transaction.atomic():
        conflicts.refuse(b, lot, area="account", action="t", request=fresh(b))
    assert ("sole_board", (0,)) in taken
    taken.clear()
    community.record_board_seat(
        person=PersonFactory(),
        seat_type=SeatType.OWNER_ELECTED,
        term_start=days_ago(1),
        actor=SYSTEM,
    )
    assert ("sole_board", (0,)) in taken
