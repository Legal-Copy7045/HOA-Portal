"""Volunteering (D-VOLUNTEER, owner 2026-12-18): turns, swaps, done records,
terms, who may do what, reminders, the feature switch and the announcement link."""

from __future__ import annotations

import datetime
import io

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Person
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from core.scoping import system_access
from governance import services as gov
from operations import volunteering as vol
from operations.volunteering_models import (
    SwapState,
    TurnAction,
    VolunteerDone,
    VolunteerTerms,
    VolunteerTurnChange,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2026, 6, 15)  # a Monday
START = datetime.date(2026, 6, 22)


@pytest.fixture(autouse=True)
def _feature_on(db):
    FeatureSetting.objects.update_or_create(key="volunteering", defaults={"enabled": True})


@pytest.fixture
def board():
    return make_member(board=True)


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


@pytest.fixture
def grounds(board):
    return gov.create_committee(name="Grounds committee", actor=board)


@pytest.fixture
def chair(board, grounds):
    user = make_member(lots=[LotFactory()])
    gov.appoint_committee_member(grounds, person=_person(user), actor=board)
    return user


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory()])


@pytest.fixture
def neighbor():
    return make_member(lots=[LotFactory()])


def _values(committee, **extra):
    return {
        "title": "Lawn care 2026",
        "subtitle": "One week each",
        "job_text": "Mow the common lawn\nKeep the basin under 12 inches",
        "places": "Common lawn, Basin floor",
        "committee": committee,
        "season_start": START,
        "season_end": START + datetime.timedelta(days=69),
        "turn_days": 7,
        "back_out_hours": 48,
        "swap_hours": 24,
        "open_alert_days": 4,
        "late_days": 2,
        "photo_required": True,
        **extra,
    }


@pytest.fixture
def activity(chair, grounds):
    a = vol.create_activity(values=_values(grounds), actor=chair)
    return vol.set_state(a, state="open", actor=chair)


def _ready(*users):
    for u in users:
        vol.accept_terms(typed_name="Pat Example", adult=True, agree=True, actor=u)


def _jpeg():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (20, 120, 40)).save(buf, "JPEG")
    return SimpleUploadedFile("cut.jpg", buf.getvalue(), content_type="image/jpeg")


def _at(day, hour=12):
    return datetime.datetime.combine(
        day, datetime.time(hour), tzinfo=timezone.get_current_timezone()
    )


# --- Setting up ---------------------------------------------------------------------------------


def test_terms_version_one_is_seeded_with_the_general_clause():
    terms = VolunteerTerms.objects.get(version=1)
    assert "indemnif" in terms.body.lower()
    assert "does not inspect" in terms.body.lower()


def test_opening_makes_the_turns_and_fixes_the_season(activity, chair):
    turns = vol.turns(activity)
    assert len(turns) == 10
    assert turns[0].starts_on == START and turns[0].ends_on == START + datetime.timedelta(days=6)
    vol.edit_activity(
        activity,
        values={**_values(activity.committee), "season_start": START, "turn_days": 3},
        actor=chair,
    )
    activity.refresh_from_db()
    assert activity.turn_days == 7


def test_only_the_committee_and_the_board_run_an_activity(activity, owner, board, grounds):
    other = gov.create_committee(name="Social committee", actor=board)
    member = make_member(lots=[LotFactory()])
    gov.appoint_committee_member(other, person=_person(member), actor=board)
    for user in (owner, member):
        with pytest.raises(PermissionDenied):
            vol.set_state(activity, state="closed", actor=user)
    with pytest.raises(PermissionDenied):
        vol.create_activity(values=_values(grounds), actor=owner)
    with pytest.raises(vol.VolunteerError):
        vol.create_activity(values=_values(grounds), actor=member)  # not their committee
    vol.set_state(activity, state="closed", actor=board)


def test_a_draft_is_hidden_from_owners(chair, grounds, owner):
    draft = vol.create_activity(values=_values(grounds, title="Draft job"), actor=chair)
    with pytest.raises(Http404):
        vol.activity_for(owner, draft.pk)
    assert vol.activity_for(chair, draft.pk) == draft


# --- Taking, backing out ------------------------------------------------------------------------


def test_terms_come_first_then_a_turn_is_taken_once(activity, owner, neighbor):
    turn = vol.turns(activity)[0]
    with pytest.raises(vol.VolunteerError, match="terms"):
        vol.take(turn, actor=owner)
    with pytest.raises(vol.VolunteerError, match="18"):
        vol.accept_terms(typed_name="Pat Example", adult=False, agree=True, actor=owner)
    _ready(owner, neighbor)
    vol.take(turn, actor=owner)
    with pytest.raises(vol.VolunteerError, match="took this turn"):
        vol.take(turn, actor=neighbor)
    with system_access("test"):
        change = VolunteerTurnChange.objects.get(turn=turn)
    assert change.action == TurnAction.TOOK and change.holder == _person(owner)
    assert AuditEvent.objects.filter(action="volunteer.turn_taken").exists()


def test_fair_share_limits_turns_each(chair, grounds, owner):
    a = vol.create_activity(values=_values(grounds, fair_share_max=1), actor=chair)
    vol.set_state(a, state="open", actor=chair)
    _ready(owner)
    first, second = vol.turns(a)[:2]
    vol.take(first, actor=owner)
    with pytest.raises(vol.VolunteerError, match="shared"):
        vol.take(second, actor=owner)


def test_back_out_until_48_hours_before(activity, owner, neighbor):
    _ready(owner, neighbor)
    turn = vol.turns(activity)[0]  # starts Mon Jun 22 at midnight
    vol.take(turn, actor=owner)
    with pytest.raises(PermissionDenied):
        vol.back_out(turn, actor=neighbor)
    with (
        time_machine.travel(_at(datetime.date(2026, 6, 20), 1), tick=False),
        pytest.raises(vol.VolunteerError, match="48 hours"),
    ):
        vol.back_out(turn, actor=owner)
    vol.back_out(turn, actor=owner)
    turn.refresh_from_db()
    assert turn.holder_id is None


def test_backing_out_tells_the_backup_list(
    activity, owner, neighbor, django_capture_on_commit_callbacks
):
    _ready(owner, neighbor)
    vol.join_backup(activity, actor=neighbor)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        vol.back_out(turn, actor=owner)
    assert any(neighbor.email in m.to for m in mail.outbox)
    assert all(owner.email not in m.to for m in mail.outbox)


# --- Swaps --------------------------------------------------------------------------------------


def test_a_trade_swaps_both_turns_when_accepted(activity, owner, neighbor):
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    swap = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    assert swap.ends_at == vol.starts_at(mine) - datetime.timedelta(hours=24)
    mine.refresh_from_db()
    assert mine.holder == _person(owner)  # nothing changes until accepted
    with pytest.raises(PermissionDenied):
        vol.answer_swap(swap, accept=True, actor=owner)
    vol.answer_swap(swap, accept=True, actor=neighbor)
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert mine.holder == _person(neighbor) and theirs.holder == _person(owner)
    swap.refresh_from_db()
    assert swap.state == SwapState.ACCEPTED


def test_a_trade_for_an_earlier_turn_says_until_when_it_can_be_accepted(
    activity, owner, neighbor, client, django_capture_on_commit_callbacks
):
    """#755: the asked person's own turn comes first, so accepting closes earlier."""
    _ready(owner, neighbor)
    theirs, mine = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        swap = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    until = vol.starts_at(theirs) - datetime.timedelta(hours=24)
    assert vol.answer_until(swap) == until < swap.ends_at
    told = next(m for m in mail.outbox if neighbor.email in m.to)
    local = timezone.localtime(until)
    assert f"Accept by {local:%a} {local:%b} {local.day}, " in told.body
    client.force_login(neighbor)
    url = reverse("volunteer_swap", args=[swap.pk])
    assert 'value="accept"' in client.get(url).content.decode()
    with time_machine.travel(until + datetime.timedelta(hours=1), tick=False):
        client.force_login(neighbor)
        assert 'value="accept"' not in client.get(url).content.decode()


def test_a_declined_trade_changes_nothing(activity, owner, neighbor):
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    swap = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    vol.answer_swap(swap, accept=False, actor=neighbor)
    mine.refresh_from_db()
    assert mine.holder == _person(owner)


def test_a_trade_is_not_accepted_once_sign_up_closes(activity, owner, neighbor, chair):
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    swap = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    vol.set_state(activity, state="closed", actor=chair)
    with pytest.raises(vol.VolunteerError, match=r"closed|ended"):
        vol.answer_swap(swap, accept=True, actor=neighbor)
    mine.refresh_from_db()
    assert mine.holder == _person(owner)


def test_closing_sign_up_ends_waiting_offers_and_trades(activity, owner, neighbor, chair):
    """#482 SIR-6003: they never come back to life when sign-up opens again."""
    _ready(owner, neighbor)
    mine, theirs, offered = vol.turns(activity)[1:4]
    vol.take(mine, actor=owner)
    vol.take(offered, actor=owner)
    vol.take(theirs, actor=neighbor)
    trade = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    offer = vol.ask_swap(offered, actor=owner)
    vol.set_state(activity, state="closed", actor=chair)
    for swap in (trade, offer):
        swap.refresh_from_db()
        assert swap.state == SwapState.WITHDRAWN and swap.decided_by == chair
    vol.set_state(activity, state="open", actor=chair)
    with pytest.raises(vol.VolunteerError):
        vol.answer_swap(trade, accept=True, actor=neighbor)
    with pytest.raises(vol.VolunteerError):
        vol.take_offer(offer, actor=neighbor)


def test_an_offer_left_from_before_the_update_ends_when_sign_up_opens(
    activity, owner, neighbor, chair
):
    """Sign-up closed before 0.176.0 kept its offers; the turns are locked before them."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _ready(owner, neighbor)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    offer = vol.ask_swap(turn, actor=owner)
    type(activity).objects.filter(pk=activity.pk).update(state="closed")
    with CaptureQueriesContext(connection) as seen:
        vol.set_state(activity, state="open", actor=chair)
    offer.refresh_from_db()
    assert offer.state == SwapState.WITHDRAWN
    sql = [q["sql"] for q in seen]
    locked = [i for i, q in enumerate(sql) if "FOR UPDATE" in q and "volunteerturn" in q]
    ended = [i for i, q in enumerate(sql) if q.startswith("UPDATE") and "volunteerswap" in q]
    assert locked and ended and locked[0] < ended[0]


def test_a_request_made_while_sign_up_closes_reads_the_locked_activity(activity, owner, neighbor):
    """An offer in the same moment as the close never outlives it."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from operations.models import VolunteerActivity

    _ready(owner, neighbor)
    mine = vol.turns(activity)[1]
    vol.take(mine, actor=owner)
    with CaptureQueriesContext(connection) as seen:
        vol.ask_swap(mine, actor=owner)
    locks = [q["sql"] for q in seen if "FOR NO KEY UPDATE" in q["sql"] or "FOR UPDATE" in q["sql"]]
    assert VolunteerActivity._meta.db_table in locks[0] and "FOR NO KEY UPDATE" in locks[0]


def test_crossed_trades_lock_the_turns_in_one_order(activity, owner, neighbor, monkeypatch):
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    swap = vol.ask_swap(theirs, target_turn=mine, actor=neighbor)
    order = []
    real = vol._locked_turn
    monkeypatch.setattr(vol, "_locked_turn", lambda t: order.append(t.pk) or real(t))
    vol.answer_swap(swap, accept=True, actor=owner)
    assert order == sorted(order)


def test_an_offer_goes_to_the_first_taker(activity, owner, neighbor, chair):
    _ready(owner, neighbor, chair)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    swap = vol.ask_swap(turn, actor=owner)
    with pytest.raises(vol.VolunteerError, match="your own"):
        vol.take_offer(swap, actor=owner)
    vol.take_offer(swap, actor=neighbor)
    turn.refresh_from_db()
    assert turn.holder == _person(neighbor)
    with pytest.raises(vol.VolunteerError):
        vol.take_offer(swap, actor=chair)


def test_swap_requests_close_24_hours_before_and_expire(activity, owner):
    _ready(owner)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    swap = vol.ask_swap(turn, actor=owner)
    with time_machine.travel(_at(datetime.date(2026, 6, 21), 1), tick=False):
        assert vol.expire_swaps() == 1
        with pytest.raises(vol.VolunteerError, match="24 hours"):
            vol.ask_swap(turn, actor=owner)
    swap.refresh_from_db()
    assert swap.state == SwapState.EXPIRED


def test_a_swap_is_seen_only_by_the_people_in_it(activity, owner, neighbor, chair):
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    swap = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    outsider = make_member(lots=[LotFactory()])
    with pytest.raises(Http404):
        vol.swap_for(outsider, swap.pk)
    assert vol.swap_for(neighbor, swap.pk) == swap
    assert vol.swap_for(chair, swap.pk) == swap  # the committee running it


# --- Done ---------------------------------------------------------------------------------------


def test_marking_done_needs_a_photo_and_is_kept(activity, owner, neighbor):
    _ready(owner, neighbor)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    with time_machine.travel(_at(datetime.date(2026, 6, 24)), tick=False):
        with pytest.raises(PermissionDenied):
            vol.mark_done(
                turn,
                done_on=datetime.date(2026, 6, 24),
                covered=["Common lawn"],
                photos=[_jpeg()],
                actor=neighbor,
            )
        with pytest.raises(vol.VolunteerError, match="photo"):
            vol.mark_done(
                turn, done_on=datetime.date(2026, 6, 24), covered=["Common lawn"], actor=owner
            )
        done = vol.mark_done(
            turn,
            done_on=datetime.date(2026, 6, 24),
            covered=["Common lawn", "Not a place"],
            height="under6",
            photos=[_jpeg()],
            actor=owner,
        )
    assert done.covered == "Common lawn"
    assert len(vol.photos_of(done)) == 1
    with system_access("test"), pytest.raises(AppendOnlyError):
        VolunteerDone.objects.filter(pk=done.pk).update(note="changed")


def test_marking_done_checks_the_holder_before_reading_photos(activity, owner, neighbor):
    _ready(owner, neighbor)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)

    def _never(_photo):
        raise AssertionError("photos read for someone who may not mark the turn done")

    with (
        time_machine.travel(_at(datetime.date(2026, 6, 24)), tick=False),
        pytest.MonkeyPatch.context() as mp,
    ):
        mp.setattr(vol, "_photo", _never)
        with pytest.raises(PermissionDenied):
            vol.mark_done(
                turn,
                done_on=datetime.date(2026, 6, 24),
                covered=["Common lawn"],
                photos=[_jpeg()],
                actor=neighbor,
            )


def test_the_committee_covers_an_open_turn(activity, chair):
    turn = vol.turns(activity)[0]
    with time_machine.travel(_at(datetime.date(2026, 6, 25)), tick=False):
        done = vol.mark_done(
            turn,
            done_on=datetime.date(2026, 6, 25),
            covered=["Common lawn"],
            photos=[_jpeg()],
            actor=chair,
        )
    assert done.person == _person(chair)
    event = AuditEvent.objects.filter(action="volunteer.turn_done").latest("id")
    assert event.metadata["covered_by_committee"] is True


def test_the_committee_assigns_only_people_who_accepted(activity, chair, owner):
    turn = vol.turns(activity)[2]
    with pytest.raises(vol.VolunteerError, match="terms"):
        vol.assign(turn, person=_person(owner), actor=chair)
    _ready(owner)
    vol.assign(turn, person=_person(owner), actor=chair)
    turn.refresh_from_db()
    assert turn.holder == _person(owner)
    with pytest.raises(PermissionDenied):
        vol.assign(turn, person=None, actor=owner)


# --- What neighbors see -------------------------------------------------------------------------


def test_names_show_only_to_volunteers_who_accepted(activity, owner, neighbor, client):
    _ready(owner)
    vol.take(vol.turns(activity)[0], actor=owner)
    with system_access("test"):
        Person.objects.filter(user=owner).update(display_name="Quinn Volunteerlast")
    client.force_login(neighbor)
    page = client.get(reverse("volunteer_activity", args=[activity.pk])).content.decode()
    assert "Taken" in page and "Quinn" not in page
    _ready(neighbor)
    page = client.get(reverse("volunteer_activity", args=[activity.pk])).content.decode()
    assert "Quinn V." in page and "Volunteerlast" not in page
    assert "About volunteering" in page


def test_an_offer_hides_the_askers_name_until_the_reader_accepted(
    activity, owner, neighbor, client
):
    _ready(owner)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    swap = vol.ask_swap(turn, actor=owner)
    with system_access("test"):
        Person.objects.filter(user=owner).update(display_name="Quinn Volunteerlast")
    client.force_login(neighbor)
    page = client.get(reverse("volunteer_swap", args=[swap.pk])).content.decode()
    assert "Quinn" not in page and "A neighbor" in page
    _ready(neighbor)
    page = client.get(reverse("volunteer_swap", args=[swap.pk])).content.decode()
    assert "Quinn V." in page


def test_a_signature_binds_to_the_terms_version_read(owner, chair, board):
    old = vol.current_terms()
    vol.adopt_terms(title="Volunteer terms", summary="Short", body="Version two", actor=board)
    with pytest.raises(vol.VolunteerError, match="changed"):
        vol.accept_terms(
            typed_name="Pat Example", adult=True, agree=True, version=old.version, actor=owner
        )
    assert vol.accepted(owner) is None
    vol.accept_terms(
        typed_name="Pat Example",
        adult=True,
        agree=True,
        version=vol.current_terms().version,
        actor=owner,
    )
    assert vol.accepted(owner) is not None


def test_the_board_side_is_for_the_committee_and_the_board(activity, owner, chair, board, client):
    client.force_login(owner)
    assert client.get(reverse("volunteer_manage", args=[activity.pk])).status_code in (403, 404)
    assert client.get(reverse("volunteer_board")).status_code == 403
    for user in (chair, board):
        client.force_login(user)
        assert client.get(reverse("volunteer_manage", args=[activity.pk])).status_code == 200
        assert client.get(reverse("volunteer_board")).status_code == 200


def test_pages_load_for_a_volunteer(activity, owner, client):
    _ready(owner)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    swap = vol.ask_swap(turn, actor=owner)
    client.force_login(owner)
    for url in (
        reverse("volunteer"),
        reverse("volunteer_terms"),
        reverse("volunteer_activity", args=[activity.pk]),
        reverse("volunteer_turn", args=[turn.pk]),
        reverse("volunteer_swap", args=[swap.pk]),
        reverse("volunteer_turn_ics", args=[turn.pk]),
    ):
        assert client.get(url).status_code == 200, url


def test_taking_through_the_page_asks_for_the_terms_first(activity, owner, client):
    client.force_login(owner)
    turn = vol.turns(activity)[0]
    response = client.post(reverse("volunteer_take", args=[turn.pk]))
    assert response.status_code == 302 and "/volunteer/terms/" in response["Location"]
    client.post(
        reverse("volunteer_terms"),
        {
            "agree": "1",
            "adult": "1",
            "typed_name": "Pat Example",
            "version": vol.current_terms().version,
            "next": f"/volunteer/{activity.pk}/",
        },
    )
    client.post(reverse("volunteer_take", args=[turn.pk]))
    turn.refresh_from_db()
    assert turn.holder == _person(owner)


def test_the_feature_switched_off_hides_every_page(activity, owner, client):
    FeatureSetting.objects.filter(key="volunteering").update(enabled=False)
    from core import request_cache

    request_cache.clear() if hasattr(request_cache, "clear") else None
    client.force_login(owner)
    assert client.get(reverse("volunteer")).status_code == 404
    assert client.get(reverse("volunteer_activity", args=[activity.pk])).status_code == 404


def test_the_committee_writes_the_activity_through_the_page(chair, grounds, client):
    client.force_login(chair)
    data = {
        "title": "Storm drain helpers",
        "subtitle": "Clear the grates after heavy rain",
        "job_text": "Rake leaves off the grates",
        "places": "",
        "committee": str(grounds.pk),
        "season_start": "2026-07-01",
        "season_end": "2026-07-31",
        "turn_days": "7",
        "back_out_hours": "48",
        "swap_hours": "24",
        "open_alert_days": "4",
        "late_days": "2",
    }
    response = client.post(reverse("volunteer_new"), data)
    assert response.status_code == 302
    from operations.volunteering_models import VolunteerActivity

    a = VolunteerActivity.objects.get(title="Storm drain helpers")
    assert a.committee == grounds and a.state == "draft" and not a.photo_required


def test_the_board_writes_an_activity_it_runs_itself(board, client):
    client.force_login(board)
    data = {
        "title": "Entrance planters",
        "job_text": "Water the planters",
        "committee": "",
        "season_start": "2026-07-01",
        "season_end": "2026-07-31",
        "turn_days": "7",
        "back_out_hours": "48",
        "swap_hours": "24",
        "open_alert_days": "4",
        "late_days": "2",
    }
    response = client.post(reverse("volunteer_new"), data)
    assert response.status_code == 302
    from operations.volunteering_models import VolunteerActivity

    assert VolunteerActivity.objects.get(title="Entrance planters").committee is None


def test_a_committee_member_must_name_their_committee(chair, client):
    client.force_login(chair)
    response = client.post(
        reverse("volunteer_new"),
        {
            "title": "No committee",
            "committee": "",
            "season_start": "2026-07-01",
            "season_end": "2026-07-31",
            "turn_days": "7",
            "back_out_hours": "48",
            "swap_hours": "24",
            "open_alert_days": "4",
            "late_days": "2",
        },
    )
    assert response.status_code == 200
    from operations.volunteering_models import VolunteerActivity

    assert not VolunteerActivity.objects.filter(title="No committee").exists()


# --- Reminders ----------------------------------------------------------------------------------


def test_holders_are_reminded_after_sign_up_closes(
    activity, owner, chair, django_capture_on_commit_callbacks
):
    _ready(owner)
    turn = vol.turns(activity)[1]  # starts Jun 29
    vol.take(turn, actor=owner)
    vol.set_state(activity, state="closed", actor=chair)
    mail.outbox.clear()
    with (
        time_machine.travel(_at(datetime.date(2026, 6, 22), 8), tick=False),
        django_capture_on_commit_callbacks(execute=True),
    ):
        vol.send_reminders(datetime.date(2026, 6, 22))
    mine = [m for m in mail.outbox if owner.email in m.to and "Your turn" in m.subject]
    assert mine and "Offer a swap" not in mine[0].body
    assert not any("Nobody has" in m.subject for m in mail.outbox)


def test_reminders_go_once(activity, owner, chair, django_capture_on_commit_callbacks):
    _ready(owner)
    turn = vol.turns(activity)[1]  # starts Jun 29
    vol.take(turn, actor=owner)
    mail.outbox.clear()
    with (
        time_machine.travel(_at(datetime.date(2026, 6, 22), 8), tick=False),
        django_capture_on_commit_callbacks(execute=True),
    ):
        vol.send_reminders(datetime.date(2026, 6, 22))
        vol.send_reminders(datetime.date(2026, 6, 22))
    to_owner = [m for m in mail.outbox if owner.email in m.to]
    assert len(to_owner) == 1 and "Your turn" in to_owner[0].subject
    # The first turn (Jun 22) is open and starts today: the committee is told.
    assert any(chair.email in m.to and "Nobody has" in m.subject for m in mail.outbox)


def test_not_done_tells_the_committee(activity, owner, chair, django_capture_on_commit_callbacks):
    _ready(owner)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    mail.outbox.clear()
    day = datetime.date(2026, 6, 30)  # ended Jun 28, two days on
    with (
        time_machine.travel(_at(day, 8), tick=False),
        django_capture_on_commit_callbacks(execute=True),
    ):
        vol.send_reminders(day)
    assert any(chair.email in m.to and "Not marked done" in m.subject for m in mail.outbox)


def test_a_missed_turn_is_told_after_sign_up_closes(
    activity, owner, chair, django_capture_on_commit_callbacks
):
    # Closing sign-up doesn't end the season: a held turn left undone still reaches the committee.
    _ready(owner)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    vol.set_state(activity, state="closed", actor=chair)
    mail.outbox.clear()
    day = datetime.date(2026, 6, 30)  # ended Jun 28, two days on
    with (
        time_machine.travel(_at(day, 8), tick=False),
        django_capture_on_commit_callbacks(execute=True),
    ):
        vol.send_reminders(day)
    assert any(chair.email in m.to and "Not marked done" in m.subject for m in mail.outbox)


# --- Announcements ------------------------------------------------------------------------------


def test_an_announcement_links_to_the_activity(activity, board, client):
    from comms.models import Announcement

    client.force_login(board)
    page = client.get(reverse("announcements") + f"?volunteer={activity.pk}").content.decode()
    assert "Volunteers wanted: Lawn care 2026" in page
    client.post(
        reverse("announcements"),
        {
            "title": "Volunteers wanted",
            "body": "Pick a week.",
            "audience": "members",
            "volunteer_activity": str(activity.pk),
        },
    )
    a = Announcement.objects.get(title="Volunteers wanted")
    assert a.volunteer_activity == activity
    page = client.get(reverse("announcement_detail", args=[a.pk])).content.decode()
    assert "Pick a turn" in page
    from comms.tasks import email_announcement

    mail.outbox.clear()
    email_announcement(announcement_id=a.pk)
    assert mail.outbox and "needs a login" in mail.outbox[0].body


# --- The season strip (D-VOLUNTEER-STRIP) -------------------------------------------------------


def test_every_turn_state_has_a_strip_look():
    from operations.volunteering_views import TONES

    assert set(vol.STRIP) == set(TONES)
    assert set(vol.STRIP.values()) == {"done", "taken", "offered", "open", "missed"}


def test_the_season_strip_shows_each_turn_on_both_pages(activity, owner, neighbor, chair, client):
    _ready(owner, neighbor)
    first, second = vol.turns(activity)[:2]
    vol.take(first, actor=owner)
    vol.take(second, actor=neighbor)
    vol.ask_swap(second, actor=neighbor)
    total = len(vol.turns(activity))
    for user, name in ((owner, "volunteer_activity"), (chair, "volunteer_manage")):
        client.force_login(user)
        html = client.get(reverse(name, args=[activity.pk])).content.decode()
        strip = html.split('class="season-strip"')[1].split("</ol>")[0]
        assert strip.count('class="block ') == total
        assert 'class="block taken' in strip and 'class="block offered' in strip
        assert strip.count('class="block open') == total - 2
        assert "Offered for a swap</span>" in strip  # read aloud, not only colored
        assert "Missed</li>" in html  # the key
        # The strip names nobody: each block says only the dates and the state.
        assert "Pat Example" not in strip and _person(neighbor).display_name not in strip


# --- Names shown or hidden (D-VOLUNTEER-NAMES) --------------------------------------------------


def test_the_committee_hides_names_from_neighbors(activity, owner, neighbor, chair, board, client):
    _ready(owner, neighbor)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    swap = vol.ask_swap(turn, actor=owner)
    with system_access("test"):
        Person.objects.filter(user=owner).update(display_name="Quinn Volunteerlast")
    values = {k: getattr(activity, k) for k in vol.ACTIVITY_FIELDS}
    activity = vol.edit_activity(activity, values={**values, "show_names": False}, actor=chair)
    assert activity.show_names is False
    event = AuditEvent.objects.filter(action="volunteer.activity_changed").latest("id")
    assert "show_names" in event.metadata["fields"]
    client.force_login(neighbor)
    for url in (
        reverse("volunteer_activity", args=[activity.pk]),
        reverse("volunteer_swap", args=[swap.pk]),
        reverse("volunteer_turn", args=[turn.pk]),
    ):
        page = client.get(url).content.decode()
        assert "Quinn" not in page, url
    # The committee and the board still see full names; the holder sees "You".
    for user in (chair, board):
        client.force_login(user)
        page = client.get(reverse("volunteer_manage", args=[activity.pk])).content.decode()
        assert "Quinn Volunteerlast" in page
    # Turned back on, neighbors who accepted see the short name again.
    vol.edit_activity(activity, values={**values, "show_names": True}, actor=chair)
    client.force_login(neighbor)
    page = client.get(reverse("volunteer_activity", args=[activity.pk])).content.decode()
    assert "Quinn V." in page


def test_names_are_shown_unless_the_committee_says_otherwise(chair, grounds):
    a = vol.create_activity(values=_values(grounds), actor=chair)
    assert a.show_names is True


def test_only_the_runners_change_whether_names_show(activity, owner, board, grounds):
    values = {k: getattr(activity, k) for k in vol.ACTIVITY_FIELDS}
    with pytest.raises(PermissionDenied):
        vol.edit_activity(activity, values={**values, "show_names": False}, actor=owner)
    activity.refresh_from_db()
    assert activity.show_names is True


def test_the_form_offers_the_names_setting(chair, activity, client):
    client.force_login(chair)
    page = client.get(reverse("volunteer_edit", args=[activity.pk])).content.decode()
    assert "Show volunteers&#x27; names to neighbors" in page or "Show volunteers' names" in page


# --- Catch-up #305 and #309 (stand-in review and CodeRabbit on PR 306) -------------------------


def _done(turn, actor, day=datetime.date(2026, 6, 24)):
    with time_machine.travel(_at(day), tick=False):
        return vol.mark_done(
            turn, done_on=day, covered=["Common lawn"], photos=[_jpeg()], actor=actor
        )


def test_a_turn_marked_done_keeps_its_holder(activity, owner, neighbor, chair):
    _ready(owner, neighbor)
    turn, other = vol.turns(activity)[0], vol.turns(activity)[3]
    vol.take(turn, actor=owner)
    vol.take(other, actor=neighbor)
    swap = vol.ask_swap(other, target_turn=turn, actor=neighbor)
    _done(turn, owner)
    with pytest.raises(vol.VolunteerError, match="marked done"):
        vol.back_out(turn, actor=owner)
    with pytest.raises(vol.VolunteerError, match="marked done"):
        vol.assign(turn, person=_person(neighbor), actor=chair)
    with pytest.raises(vol.VolunteerError, match="marked done"):
        vol.assign(turn, person=None, actor=chair)
    # Marking it done ended the waiting trade (stand-in SIR-501).
    with pytest.raises(vol.VolunteerError, match="ended"):
        vol.answer_swap(swap, accept=True, actor=owner)
    turn.refresh_from_db()
    assert turn.holder == _person(owner)


def test_a_done_turn_is_never_offered_or_taken_from_an_offer(activity, owner, neighbor):
    _ready(owner, neighbor)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    offer = vol.ask_swap(turn, actor=owner)
    _done(turn, owner, datetime.date(2026, 6, 27))
    with (
        time_machine.travel(_at(datetime.date(2026, 6, 27)), tick=False),
        pytest.raises(vol.VolunteerError, match="ended"),
    ):
        vol.take_offer(offer, actor=neighbor)
    with pytest.raises(vol.VolunteerError, match="marked done"):
        vol.ask_swap(turn, actor=owner)


def test_a_runner_puts_themselves_only_on_an_open_turn_within_the_fair_share(chair, grounds, owner):
    a = vol.create_activity(values=_values(grounds, fair_share_max=1), actor=chair)
    vol.set_state(a, state="open", actor=chair)
    _ready(owner, chair)
    first, second, third = vol.turns(a)[:3]
    vol.take(first, actor=owner)
    with pytest.raises(vol.VolunteerError, match="Someone holds"):
        vol.assign(first, person=_person(chair), actor=chair)
    vol.assign(second, person=_person(chair), actor=chair)
    with pytest.raises(vol.VolunteerError, match="fair share"):
        vol.assign(third, person=_person(chair), actor=chair)
    first.refresh_from_db()
    assert first.holder == _person(owner)


def test_fair_share_counts_one_take_at_a_time(chair, grounds, owner, monkeypatch):
    from core import locks

    a = vol.create_activity(values=_values(grounds, fair_share_max=2), actor=chair)
    vol.set_state(a, state="open", actor=chair)
    _ready(owner)
    keys = []
    real = locks.lock
    monkeypatch.setattr(locks, "lock", lambda *k: keys.append(k) or real(*k))
    vol.take(vol.turns(a)[0], actor=owner)
    assert ("volunteer_fair_share", f"{a.pk}:{_person(owner).pk}") in keys


def test_opening_or_closing_checks_the_runner_again_on_the_locked_activity(
    activity, chair, monkeypatch
):
    seen = []
    real = vol.require_runs
    monkeypatch.setattr(vol, "require_runs", lambda u, a: seen.append(a.pk) or real(u, a))
    vol.set_state(activity, state="closed", actor=chair)
    assert seen == [activity.pk, activity.pk]


def _lock_order(monkeypatch):
    order = []
    turn, swap = vol._locked_turn, vol._locked_swap
    monkeypatch.setattr(vol, "_locked_turn", lambda t: order.append("turn") or turn(t))
    monkeypatch.setattr(vol, "_locked_swap", lambda s: order.append("swap") or swap(s))
    return order


def test_swaps_lock_the_turns_before_the_swap(activity, owner, neighbor, chair, monkeypatch):
    _ready(owner, neighbor, chair)
    mine, theirs, spare = vol.turns(activity)[1:4]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    vol.take(spare, actor=owner)
    trade = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    offer = vol.ask_swap(spare, actor=owner)
    order = _lock_order(monkeypatch)
    vol.answer_swap(trade, accept=True, actor=neighbor)
    assert order == ["turn", "turn", "swap"]
    order.clear()
    vol.take_offer(offer, actor=chair)
    assert order == ["turn", "swap"]


def test_withdrawing_locks_the_turn_before_the_swap(activity, owner, monkeypatch):
    _ready(owner)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    offer = vol.ask_swap(turn, actor=owner)
    order = _lock_order(monkeypatch)
    vol.withdraw_swap(offer, actor=owner)
    assert order == ["turn", "swap"]


def test_a_deadline_that_passed_while_waiting_for_the_lock_ends_the_request(
    activity, owner, neighbor, monkeypatch
):
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    trade = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    real = vol._locked_swap
    late = _at(datetime.date(2026, 6, 29), 2)

    def _waited(swap):
        traveller.start()  # the deadline passes while the locks are awaited
        return real(swap)

    traveller = time_machine.travel(late, tick=False)
    monkeypatch.setattr(vol, "_locked_swap", _waited)
    try:
        with pytest.raises(vol.VolunteerError, match="ended"):
            vol.answer_swap(trade, accept=True, actor=neighbor)
    finally:
        traveller.stop()
    mine.refresh_from_db()
    assert mine.holder == _person(owner)


def test_a_trade_waits_for_the_asker_to_accept_newer_terms(activity, owner, neighbor, board):
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    trade = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    vol.adopt_terms(title="Volunteer terms", summary="Short", body="Version two", actor=board)
    _ready(neighbor)
    with pytest.raises(vol.VolunteerError, match="latest volunteer terms"):
        vol.answer_swap(trade, accept=True, actor=neighbor)
    _ready(owner)
    vol.answer_swap(trade, accept=True, actor=neighbor)
    mine.refresh_from_db()
    assert mine.holder == _person(neighbor)


def test_a_failed_mark_done_leaves_no_photo_file(activity, owner, monkeypatch):
    from documents import attachments

    _ready(owner)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    names = []
    real = attachments.attach

    def _second_fails(obj, file, **kw):
        if names:
            raise RuntimeError("storage went away")
        made = real(obj, file, **kw)
        names.append((made.file.storage, made.file.name))
        return made

    monkeypatch.setattr(attachments, "attach", _second_fails)
    with pytest.raises(RuntimeError):
        _done(turn, owner)
    ((storage, name),) = names
    assert not storage.exists(name)
    with system_access("test"):
        assert not VolunteerDone.objects.filter(turn=turn).exists()


def test_the_request_link_shows_only_to_those_who_may_open_it(activity, owner, neighbor, client):
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    trade = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    link = reverse("volunteer_swap", args=[trade.pk])
    outsider = make_member(lots=[LotFactory()])
    _ready(outsider)
    client.force_login(outsider)
    page = client.get(reverse("volunteer_turn", args=[mine.pk])).content.decode()
    assert "This turn is offered for a swap" in page and link not in page
    assert client.get(link).status_code == 404
    client.force_login(neighbor)
    assert link in client.get(reverse("volunteer_turn", args=[mine.pk])).content.decode()


def test_marking_a_turn_done_ends_its_waiting_offer(activity, owner, neighbor, client):
    """Stand-in SIR-501: nothing offers a done turn any more."""
    _ready(owner, neighbor)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    offer = vol.ask_swap(turn, actor=owner)
    _done(turn, owner, datetime.date(2026, 6, 27))
    offer.refresh_from_db()
    assert offer.state == SwapState.WITHDRAWN
    client.force_login(neighbor)
    with time_machine.travel(_at(datetime.date(2026, 6, 27)), tick=False):
        page = client.get(reverse("volunteer_turn", args=[turn.pk])).content.decode()
    assert "Take this turn" not in page


def test_a_trade_is_never_asked_for_a_done_turn(activity, owner, neighbor, client):
    """Stand-in SIR-502: the done turn is refused as a target and isn't offered."""
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[2], vol.turns(activity)[1]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    _done(theirs, neighbor, datetime.date(2026, 6, 27))
    with (
        time_machine.travel(_at(datetime.date(2026, 6, 27)), tick=False),
        pytest.raises(vol.VolunteerError, match="marked done"),
    ):
        vol.ask_swap(mine, target_turn=theirs, actor=owner)


def test_a_trade_needs_the_asker_to_still_take_part(activity, owner, neighbor):
    """Stand-in SIR-506: an asker who can no longer volunteer gets no turn."""
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    trade = vol.ask_swap(mine, target_turn=theirs, actor=owner)
    owner.is_active = False
    owner.save(update_fields=["is_active"])
    with pytest.raises(vol.VolunteerError, match="can no longer volunteer"):
        vol.answer_swap(trade, accept=True, actor=neighbor)
    theirs.refresh_from_db()
    assert theirs.holder == _person(neighbor)
    # The request ends for good, so it no longer waits for an answer (stand-in SIR-508).
    trade.refresh_from_db()
    assert trade.state == SwapState.WITHDRAWN


def test_an_open_turn_a_runner_covered_is_not_taken_from_a_stale_page(activity, owner, chair):
    """Stand-in SIR-001: nobody can be left holding a turn that is over and done."""
    _ready(owner, chair)
    turn = vol.turns(activity)[0]
    _done(turn, chair)
    with pytest.raises(vol.VolunteerError, match="marked done"):
        vol.take(turn, actor=owner)
    turn.refresh_from_db()
    assert turn.holder_id is None


def test_a_closed_activity_offers_no_swap_or_offered_turn(activity, owner, neighbor, chair, client):
    """Stand-in SIR-504: the page never shows a button the service refuses."""
    _ready(owner, neighbor)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    offer = vol.ask_swap(turn, actor=owner)
    pages = [reverse("volunteer_turn", args=[turn.pk]), reverse("volunteer_swap", args=[offer.pk])]
    client.force_login(neighbor)
    assert all("Take this turn" in client.get(p).content.decode() for p in pages)
    vol.set_state(activity, state="closed", actor=chair)
    for p in pages:
        response = client.get(p)
        assert response.status_code != 200 or "Take this turn" not in response.content.decode()


def test_an_attachment_whose_record_fails_leaves_no_file(activity, owner, monkeypatch):
    """Stand-in SIR-501: the file goes when its own record can't be saved."""
    from documents.models import Attachment

    _ready(owner)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    names = []

    def _refused(self, *args, **kwargs):
        names.append((self.file.storage, self.file.name))
        raise RuntimeError("database went away")

    monkeypatch.setattr(Attachment, "save", _refused)
    with pytest.raises(RuntimeError):
        _done(turn, owner)
    ((storage, name),) = names
    assert name and not storage.exists(name)


def test_an_attachment_whose_audit_line_fails_leaves_no_file(activity, owner, monkeypatch):
    """0.163 review SIR-5701, SIR-5755."""
    from documents import attachments
    from documents.models import Attachment

    _ready(owner)
    turn = vol.turns(activity)[0]
    vol.take(turn, actor=owner)
    names = []
    real = Attachment.save

    def _saved(self, *args, **kwargs):
        names.append((self.file.storage, self.file.name))
        return real(self, *args, **kwargs)

    def _refused(*args, **kwargs):
        raise RuntimeError("audit went away")

    monkeypatch.setattr(Attachment, "save", _saved)
    monkeypatch.setattr(attachments, "record_event", _refused)
    with pytest.raises(RuntimeError, match="audit"):
        _done(turn, owner)
    ((storage, name),) = names
    assert name and not storage.exists(name)


def test_asking_for_a_trade_locks_both_turns_in_one_order(activity, owner, neighbor, monkeypatch):
    """0.163 review SIR-5751: two holders asking for each other's turn deadlocked."""
    _ready(owner, neighbor)
    first, second = sorted(vol.turns(activity)[1:3], key=lambda t: t.pk)
    vol.take(first, actor=owner)
    vol.take(second, actor=neighbor)
    order = []
    real = vol._locked_turn
    monkeypatch.setattr(vol, "_locked_turn", lambda t: order.append(t.pk) or real(t))
    vol.ask_swap(second, target_turn=first, actor=neighbor)
    vol.ask_swap(first, target_turn=second, actor=owner)
    assert order == [first.pk, second.pk] * 2


def test_no_accept_button_once_sign_up_is_closed(activity, owner, neighbor, chair, client):
    """0.163 review SIR-5752: it could only be refused."""
    _ready(owner, neighbor)
    mine, theirs = vol.turns(activity)[1], vol.turns(activity)[2]
    vol.take(mine, actor=owner)
    vol.take(theirs, actor=neighbor)
    page = reverse("volunteer_swap", args=[vol.ask_swap(mine, target_turn=theirs, actor=owner).pk])
    client.force_login(neighbor)
    assert "Accept the swap" in client.get(page).content.decode()
    vol.set_state(activity, state="closed", actor=chair)
    response = client.get(page)
    if response.status_code == 200:
        html = response.content.decode()
        assert "Accept the swap" not in html


def test_an_offer_whose_turn_changed_hands_ends(activity, owner, neighbor, chair):
    """0.163 review SIR-5753: the close was undone with the refusal."""
    from operations.models import VolunteerTurn

    _ready(owner, neighbor, chair)
    turn = vol.turns(activity)[1]
    vol.take(turn, actor=owner)
    offer = vol.ask_swap(turn, actor=owner)
    with system_access("test"):
        VolunteerTurn.objects.filter(pk=turn.pk).update(holder=_person(chair))
    with pytest.raises(vol.VolunteerError, match="changed hands"):
        vol.take_offer(offer, actor=neighbor)
    offer.refresh_from_db()
    assert offer.state == SwapState.WITHDRAWN


@pytest.mark.parametrize("day_of_month, told", [(28, 0), (29, 1)])
def test_nobody_hears_a_turn_ended_on_its_last_day(
    activity, owner, neighbor, django_capture_on_commit_callbacks, day_of_month, told
):
    """0.179.6 review, SIR-503: "0 days after" is the day after."""
    type(activity).objects.filter(pk=activity.pk).update(late_days=0)
    activity.refresh_from_db()
    _ready(owner)
    _ready(neighbor)
    vol.take(vol.turns(activity)[0], actor=owner)  # Jun 22 to 28
    vol.join_backup(activity, actor=neighbor)
    mail.outbox.clear()
    day = datetime.date(2026, 6, day_of_month)
    with (
        time_machine.travel(_at(day, 8), tick=False),
        django_capture_on_commit_callbacks(execute=True),
    ):
        vol.send_reminders(day)
    assert len([m for m in mail.outbox if "Can you help catch up?" in m.subject]) == told
    assert any("Not marked done" in m.subject for m in mail.outbox) is bool(told)


def test_the_backup_list_hears_of_a_missed_turn_once(
    activity,
    owner,
    neighbor,
    django_capture_on_commit_callbacks,
):
    _ready(owner)
    _ready(neighbor)
    vol.take(vol.turns(activity)[0], actor=owner)
    vol.join_backup(activity, actor=neighbor)
    vol.join_backup(activity, actor=owner)
    mail.outbox.clear()
    day = datetime.date(2026, 6, 30)  # ended Jun 28, two days on
    with (
        time_machine.travel(_at(day, 8), tick=False),
        django_capture_on_commit_callbacks(execute=True),
    ):
        vol.send_reminders(day)
        vol.send_reminders(day)
    told = [m for m in mail.outbox if "Can you help catch up?" in m.subject]
    assert [m.to for m in told] == [[neighbor.email]]  # not the one whose turn it was


# --- Only while still needed (D-STILL-NEEDED) ---------------------------------------------------


def test_reminders_of_a_turn_ask_what_is_true_now(activity, owner, neighbor, chair):
    from core import reminders

    _ready(owner, neighbor)
    first, second = vol.turns(activity)[:2]
    gap = reminders.ref("volunteer_gap", "open", first.pk)
    missed = reminders.ref("volunteer_gap", "missed", first.pk)
    quiet = reminders.ref("volunteer_gap", "quiet", activity.pk, START.isoformat())
    assert reminders.needed(gap) and reminders.needed(quiet)
    vol.take(first, actor=owner)
    theirs = reminders.ref("volunteer_turn", first.pk, _person(owner).pk)
    assert not reminders.needed(gap) and reminders.needed(theirs) and reminders.needed(missed)
    assert not reminders.needed(reminders.ref("volunteer_turn", first.pk, _person(neighbor).pk))
    with time_machine.travel(_at(START + datetime.timedelta(days=1)), tick=False):
        vol.mark_done(
            first,
            done_on=START + datetime.timedelta(days=1),
            covered=["Common lawn"],
            photos=[_jpeg()],
            actor=owner,
        )
        assert not any(reminders.needed(r) for r in (gap, missed, quiet, theirs))
        # Whoever still read it as open or missed sends nothing, and records nothing.
        assert not vol._once(activity, first, "not_done_backups", missed)
    assert reminders.needed(reminders.ref("volunteer_gap", "open", second.pk))
