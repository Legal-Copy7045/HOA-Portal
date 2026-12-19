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
    with pytest.raises(vol.VolunteerError, match="closed"):
        vol.answer_swap(swap, accept=True, actor=neighbor)
    mine.refresh_from_db()
    assert mine.holder == _person(owner)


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
