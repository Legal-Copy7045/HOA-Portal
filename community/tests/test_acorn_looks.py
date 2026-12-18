"""Acorn dressed for the day (D-ACORN-LOOKS, owner 2026-12-18).

He wears a night cap from 10 PM to 6 AM community time, a look for a holiday, a season, a
community event the board marked, the annual meeting or a new owner's first week, and his
everyday look otherwise. Several looks for a day: one at random per visit. The board can turn
the looks and the night cap off. The greeting and his busy line follow the day; days of
remembrance stay plain. He explains his own look without the AI. All data is fictional."""

from __future__ import annotations

import datetime
import re
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from community import acorn_looks, assistant, docread
from community.tests.factories import LotFactory, days_ago, make_member
from community.tests.test_assistant import DECLARATION, _txt
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

DEFS = Path(settings.BASE_DIR, "templates/community/assistant/acorn_defs.html").read_text()
LOOKS = Path(settings.BASE_DIR, "templates/community/assistant/acorn_looks.html").read_text()
ART = dict(re.findall(r'\{% (?:el)?if look == "(\w+)" %\}(.*?)(?=\{% (?:elif|endif))', LOOKS, re.S))


def _at(y, m, d, hour=12):
    return timezone.make_aware(datetime.datetime(y, m, d, hour, 0))


def _req(user=None, session=None):
    return SimpleNamespace(user=user, session={} if session is None else session)


@pytest.mark.parametrize(
    "day,occasion",
    [
        ((2026, 12, 25), "christmas"),
        ((2026, 12, 31), "new_year"),
        ((2027, 1, 2), "new_year"),
        ((2027, 1, 10), "winter"),
        ((2027, 1, 18), "mlk"),  # third Monday of January
        ((2027, 2, 2), "groundhog"),
        ((2027, 2, 14), "valentines"),
        ((2027, 2, 15), "presidents"),
        ((2027, 3, 17), "st_patricks"),
        ((2027, 3, 18), ""),
        ((2027, 3, 28), "easter"),  # Easter Sunday 2027
        ((2027, 4, 10), "spring"),
        ((2027, 4, 22), "earth_day"),
        ((2027, 4, 30), "arbor_day"),  # last Friday of April
        ((2027, 5, 9), "mothers_day"),
        ((2027, 5, 29), "memorial_day"),  # the weekend before Memorial Day
        ((2027, 5, 31), "memorial_day"),
        ((2027, 6, 10), ""),
        ((2027, 6, 19), "juneteenth"),
        ((2027, 6, 20), "fathers_day"),
        ((2027, 7, 4), "july_4"),
        ((2027, 7, 20), "summer"),
        ((2027, 8, 30), "back_to_school"),
        ((2027, 9, 6), "labor_day"),  # wins over back to school
        ((2027, 10, 10), "fall"),
        ((2027, 10, 31), "halloween"),
        ((2027, 11, 11), "veterans_day"),
        ((2027, 11, 25), "thanksgiving"),  # fourth Thursday of November
        ((2027, 12, 5), "winter"),
    ],
    ids=lambda v: "-".join(map(str, v)) if isinstance(v, tuple) else (v or "none"),
)
def test_the_day_decides_the_occasion(day, occasion):
    assert acorn_looks.calendar_occasion(datetime.date(*day)) == occasion


def test_every_look_is_drawn_inside_the_circle_with_the_moving_parts():
    looks = {k for o in acorn_looks.OCCASIONS.values() for k in o.looks}
    assert looks - {"everyday"} == set(ART), "every look has a drawing and no spares"
    defined = set(re.findall(r'id="([\w-]+)"', DEFS))
    for key, body in ART.items():
        assert set(re.findall(r"url\(#([\w-]+)\)", body)) <= defined, key
        assert "acorn-eyes" in body and "acorn-mouth" in body, key
        # Fixed drawings only: nothing a person typed, no script or link.
        assert "<script" not in body and "href" not in body
        assert not re.search(r"\son\w+=", body), key
    # That each drawing stays inside the cream circle was checked by drawing it (MAN-1104).


def test_the_santa_hat_is_fluffy_and_stays_inside_the_circle():
    # Owner 2026-12-18: "make Acorn's santa hat look a bit more fluffy", in the shape of his
    # picture: a cloud-like fur brim, a fluffy pom-pom, and the tip curling over to the right.
    cap = re.search(r'<g class="acorn-cap">(.*)</g>', ART["santa"], re.S).group(1)
    found = re.findall(r'<circle cx="([\d.]+)" cy="([\d.]+)" r="([\d.]+)"', cap)
    circles = [tuple(map(float, c)) for c in found]
    assert len(circles) >= 30, "the brim and pom-pom are drawn as soft bumps, not a plain band"
    pom = [c for c in circles if c[1] < 26]
    assert pom and min(c[0] for c in pom) > 46, "the pom-pom hangs at the right"
    # The fur keeps inside the cream circle (radius 40 in drawing units), with room for the bob.
    assert all(((x - 32) ** 2 + (y - 32) ** 2) ** 0.5 + r <= 34 for x, y, r in circles)


def test_night_cap_wins_late_at_night_and_quiet_days_keep_plain_words(settings):
    night = acorn_looks.today(_req(), now=_at(2027, 10, 31, 23))
    assert night.look in ("night", "night2")
    assert night.greeting == "Burning the midnight oil? I'm Acorn"
    early = acorn_looks.today(_req(), now=_at(2027, 10, 31, 5))
    assert early.look in ("night", "night2")
    morning = acorn_looks.today(_req(), now=_at(2027, 10, 31, 6))
    assert morning.look in ("witch", "pumpkin", "ghost")
    assert morning.greeting == "Happy Halloween! I'm Acorn"
    # Memorial Day at night: night cap, but the plain greeting and lines.
    quiet = acorn_looks.today(_req(), now=_at(2027, 5, 31, 23))
    assert quiet.look in ("night", "night2")
    assert quiet.greeting == "Hi, I'm Acorn" and quiet.subtitle == "In remembrance."
    assert acorn_looks.busy_line(SimpleNamespace(_acorn_today=quiet)) == ""


def test_the_board_can_turn_the_looks_and_the_night_cap_off():
    features.set_feature(acorn_looks.SEASONAL_FEATURE, False, actor=SYSTEM)
    day = acorn_looks.today(_req(), now=_at(2026, 12, 25, 12))
    assert day.look == "everyday" and day.greeting == "Hi, I'm Acorn"
    assert acorn_looks.today(_req(), now=_at(2026, 12, 25, 23)).look in ("night", "night2")
    features.set_feature(acorn_looks.NIGHT_FEATURE, False, actor=SYSTEM)
    assert acorn_looks.today(_req(), now=_at(2026, 12, 25, 23)).look == "everyday"
    features.set_feature(acorn_looks.SEASONAL_FEATURE, True, actor=SYSTEM)
    christmas = acorn_looks.today(_req(), now=_at(2026, 12, 25, 23)).look
    assert christmas in ("santa", "elf", "reindeer", "holly")


def test_one_look_at_random_per_visit_kept_for_the_day():
    session = {}
    with mock.patch("community.acorn_looks.secrets.choice", side_effect=lambda looks: looks[2]):
        first = acorn_looks.today(_req(session=session), now=_at(2026, 12, 20, 10)).look
    assert first == "reindeer"
    # Later pages of the same visit keep it, whatever the dice say.
    with mock.patch("community.acorn_looks.secrets.choice", side_effect=lambda looks: looks[0]):
        later = acorn_looks.today(_req(session=session), now=_at(2026, 12, 20, 15)).look
        assert later == "reindeer"
        # A new visit can draw another one.
        assert acorn_looks.today(_req(session={}), now=_at(2026, 12, 20, 15)).look == "santa"
        # The next day is drawn afresh.
        assert acorn_looks.today(_req(session=session), now=_at(2026, 12, 21, 10)).look == "santa"


def test_a_community_event_the_board_marked_dresses_him_for_its_day():
    from comms import services as comms

    board = make_member(board=True, lots=[LotFactory(street_address="3 Lakeview Lane")])
    owner = make_member(lots=[LotFactory(street_address="4 Lakeview Lane")], since=days_ago(60))
    when = _at(2027, 7, 20, 10)
    event = comms.create_event(
        title="Clean-up day", starts_at=when, acorn_look="cleanup", actor=board
    )
    look = acorn_looks.today(_req(owner), now=_at(2027, 7, 20, 8))
    assert look.look == "cleanup" and look.greeting == "Hi, neighbor! I'm Acorn"
    assert acorn_looks.today(_req(owner), now=_at(2027, 7, 21, 8)).look == "straw"
    # Only people who may see the calendar see an event's look.
    assert acorn_looks.today(_req(), now=_at(2027, 7, 20, 8)).look == "straw"
    from audit.models import AuditEvent

    audit = AuditEvent.objects.filter(action="event.created", target_id=str(event.pk)).get()
    assert audit.metadata["acorn_look"] == "cleanup"
    # Cancelled events don't count.
    comms.cancel_event(event, actor=board)
    assert acorn_looks.today(_req(owner), now=_at(2027, 7, 20, 8)).look == "straw"


def test_only_events_for_the_whole_community_get_a_look():
    from comms import services as comms
    from comms.models import Audience

    board = make_member(board=True, lots=[LotFactory(street_address="3 Lakeview Lane")])
    when = _at(2027, 7, 22, 10)
    with pytest.raises(comms.CommsError):
        comms.create_event(
            title="Board walk",
            starts_at=when,
            acorn_look="night_out",
            audience=Audience.BOARD,
            actor=board,
        )
    with pytest.raises(comms.CommsError):
        comms.create_event(title="Odd", starts_at=when, acorn_look="pirate", actor=board)
    assert acorn_looks.today(_req(board), now=_at(2027, 7, 22, 8)).look == "straw"


def test_the_annual_meeting_day_has_its_bow_tie():
    from governance.models import Meeting, MeetingKind, MeetingStatus

    board = make_member(board=True)
    Meeting.objects.create(
        title="Annual meeting",
        kind=MeetingKind.ANNUAL,
        status=MeetingStatus.SCHEDULED,
        starts_at=_at(2027, 4, 14, 19),
        created_by=board,
    )
    assert acorn_looks.today(_req(), now=_at(2027, 4, 14, 9)).look == "meeting"


def _joined(user, days: int):
    from django.contrib.auth import get_user_model

    get_user_model().objects.filter(pk=user.pk).update(
        date_joined=timezone.now() - datetime.timedelta(days=days)
    )
    user.refresh_from_db()
    return user


def test_someone_new_to_the_portal_sees_the_welcome_look_and_nobody_else_does():
    """D-ACORN-NEWCOMER (owner 2026-12-18): new to the portal, not moving in: a login made in
    the last week, whether a new owner, a household member just added or everyone at go-live."""
    newcomer = _joined(make_member(lots=[LotFactory(street_address="9 Hillcrest Way")]), 2)
    neighbour = _joined(make_member(lots=[LotFactory(street_address="11 Hillcrest Way")]), 200)
    now = timezone.now().replace(hour=12)
    mine = acorn_looks.today(_req(newcomer), now=now)
    assert mine.look == "welcome" and mine.greeting == "Welcome! I'm Acorn"
    assert acorn_looks.today(_req(neighbour), now=now).look != "welcome"
    old = _joined(make_member(lots=[LotFactory(street_address="13 Hillcrest Way")]), 8)
    assert acorn_looks.today(_req(old), now=now).look != "welcome"


def test_an_owner_buying_a_second_home_is_not_welcomed_again():
    """Release 0.132.0 review BUG-004: a long-time login is not new, whatever it buys."""
    from community import services
    from core.policy import SYSTEM

    owner = _joined(make_member(lots=[LotFactory(street_address="17 Hillcrest Way")]), 400)
    services.record_ownership(
        person=owner.person,
        lot=LotFactory(street_address="19 Hillcrest Way"),
        start_date=days_ago(2),
        actor=SYSTEM,
    )
    now = timezone.now().replace(hour=12)
    assert acorn_looks.today(_req(owner), now=now).look != "welcome"


@pytest.mark.parametrize(
    "question,about",
    [
        ("Why do you have turkey feathers?", True),
        ("why do you look like that", True),
        ("What's with your hat?", True),
        ("Acorn, why are you wearing a night cap?", True),
        ("What are you wearing?", True),
        ("Can I fly a flag on my porch?", False),
        ("What do you know about the flag rules?", False),
        ("Why do I have a late fee?", False),
        ("Do I need approval to paint my front door?", False),
        ("Why do you have to get ARC approval for a flag pole?", False),
        ("How come you say I can't have a basketball hoop near my house?", False),
        ("why the hat rule?", False),
        ("why do you have a look at my request", False),
        ("Why does the tie go to the president under your bylaws?", False),
        ("Why did the board remove the flowers by your entrance sign?", False),
        ("What's with your hat? Also how do I pay my dues?", False),
        ("Why are you wearing the antlers?", True),
        ("Why do you have the hat?", True),
        ("why the antlers, Acorn?", True),
    ],
    ids=[f"q{n:02d}" for n in range(19)],
)
def test_he_knows_when_he_is_asked_about_his_look(question, about):
    assert acorn_looks.asks_about_me(question) is about


def test_he_explains_his_look_without_the_ai_or_using_a_question():
    from community.models import AssistantUse

    owner = make_member(lots=[LotFactory(street_address="15 Hillcrest Way")])
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
    turkey = acorn_looks.Today(acorn_looks.OCCASIONS["thanksgiving"], "turkey")
    request = SimpleNamespace(user=owner, session={}, _acorn_today=turkey)
    with mock.patch("core.ai.answer_question") as ai:
        answer = assistant.ask("Why do you have turkey feathers?", actor=owner, request=request)
    ai.assert_not_called()
    assert answer.outcome == "about_me"
    assert answer.summary.startswith("It's Thanksgiving, so I'm wearing my turkey feathers!")
    assert not AssistantUse.objects.exists()
    poppy = acorn_looks.Today(acorn_looks.OCCASIONS["veterans_day"], "poppy")
    quiet = SimpleNamespace(user=owner, session={}, _acorn_today=poppy)
    words = assistant.ask("why do you look like that?", actor=owner, request=quiet).summary
    assert words == "Today is Veterans Day. I'm wearing a poppy to remember those who served."
    plain = acorn_looks.Today(acorn_looks.EVERYDAY, "everyday")
    usual = SimpleNamespace(user=owner, session={}, _acorn_today=plain)
    words = assistant.ask("Why does Acorn look like that?", actor=owner, request=usual).summary
    assert words.startswith("I'm an acorn because acorns grow on oak trees and this is Oak Creek.")
    night = acorn_looks.Today(acorn_looks.OCCASIONS["veterans_day"], "night")
    late = SimpleNamespace(user=owner, session={}, _acorn_today=night)
    words = assistant.ask("why are you wearing a night cap?", actor=owner, request=late).summary
    assert words.startswith("It's late, so I've got")


def test_the_panel_greets_for_the_day_and_draws_todays_look(client):
    board = make_member(board=True, lots=[LotFactory(street_address="5 Hillcrest Way")])
    owner = make_member(lots=[LotFactory(street_address="7 Hillcrest Way")])
    today = acorn_looks.Today(acorn_looks.OCCASIONS["halloween"], "pumpkin")
    with (
        mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"),
        mock.patch("community.acorn_looks.today", return_value=today),
    ):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        docread.upload("declaration", _txt(DECLARATION, "d.txt"), actor=board)
        client.force_login(owner)
        page = client.get(reverse("my_lot")).content.decode()
        panel = client.get(reverse("assistant") + "?panel=1").content.decode()
    assert "Happy Halloween! I&#x27;m Acorn" in page
    assert 'data-acorn-look="pumpkin" data-acorn>' in page
    assert page.count('id="acorn-witchg"') == 1  # every look's colours, once per page
    assert "Boo! My books are haunted. Try again in a minute." in panel


def test_the_calendar_form_offers_acorns_looks(client):
    board = make_member(board=True, lots=[LotFactory(street_address="17 Hillcrest Way")])
    client.force_login(board)
    page = client.get(reverse("calendar") + "?new=event").content.decode()
    assert "Acorn&#x27;s look on the day" in page and "Clean-up day (hard hat and rake)" in page
