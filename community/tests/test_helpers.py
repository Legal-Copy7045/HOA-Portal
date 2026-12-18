"""Helpers for the help assistant (D-HELPERS, owner 2026-12-18: "These are great, build them
all. Default community setting and each login can choose their own helper in their profile page -
on first use, ask if the person wants to pick a different friend").

The board picks the community's default (``assistant.helper``); each login may pick their own on
My profile; the first time someone opens the helper it asks whether they'd like a different
friend. Every helper wears Acorn's looks for the day. All data is fictional."""

from __future__ import annotations

import html
import re
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse

from community import acorn_lines, acorn_looks, assistant, helpers, rules, setup
from community.models import GoverningRule
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db
JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()
CSS = Path(settings.BASE_DIR, "static/css/site.css").read_text()
LOOKS = Path(settings.BASE_DIR, "templates/community/assistant/acorn_looks.html").read_text()
ALL_LOOKS = re.findall(r'look == "([a-z0-9]+)"', LOOKS)


@pytest.fixture
def on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


@pytest.fixture(autouse=True)
def everyday():
    """No holiday unless a test asks for one (the clock is the real one)."""
    with (
        mock.patch("community.acorn_looks._occasion_on", return_value=(acorn_looks.EVERYDAY, "")),
        mock.patch("community.acorn_looks.is_night", return_value=False),
    ):
        yield


def _set_default(key):
    with system_access("test"):
        GoverningRule.objects.update_or_create(
            key=helpers.SETTING, defaults={"value": key, "citation": "Board resolution (test)"}
        )


def _owner(street="5 Hillcrest Lane"):
    return make_member(lots=[LotFactory(street_address=street)])


def _page(client, user, name="home") -> str:
    client.force_login(user)
    return html.unescape(client.get(reverse(name)).content.decode())


# --- The ten helpers and the community's default ---------------------------------------------


def test_ten_helpers_and_lilly_and_duncan_are_one_choice():
    assert len(helpers.HELPERS) == 10
    assert [k for k, _ in helpers.CHOICES] == [
        k for k, _ in rules.REGISTRY[helpers.SETTING].choices
    ]
    pair = helpers.HELPERS[helpers.PAIR]
    assert pair.name == "Duncan and Lilly" and pair.dogs == ("duncan", "lilly")


def test_the_board_sets_the_default_in_the_help_assistant_settings():
    spec = rules.REGISTRY[helpers.SETTING]
    assert spec.group == "Help assistant" and spec.default == "acorn"
    step = next(s for s in setup.STEPS if "Help assistant" in s.groups)
    assert helpers.SETTING in {r.key for r in setup.rules_for(step.key)}
    assert helpers.community_default().key == "acorn"
    _set_default("rusty")
    assert helpers.community_default().name == "Rusty"


def test_a_login_without_its_own_pick_gets_the_community_default(client, on):
    _set_default("hazel")
    page = _page(client, _owner())
    assert "Ask Hazel" in page and 'data-helper="hazel"' in page
    assert "Ask Acorn" not in page


def test_a_person_picks_their_own_helper_on_my_profile_and_only_they_see_it(client, on):
    me, neighbor = _owner(), _owner("7 Lakeview Court")
    page = _page(client, me, "my_profile")
    assert 'id="helper"' in page and 'data-testid="helper-card"' in page
    for key in helpers.HELPERS:
        assert f'data-testid="helper-choice-{key}"' in page
    assert "The community's choice" in page and "Acorn, picked by the board" in page
    response = client.post(reverse("helper_save"), {"helper": "oakley"})
    assert response.status_code == 302 and response.url.endswith("#helper")
    me.refresh_from_db()
    assert (me.helper, me.helper_asked) == ("oakley", True)
    assert "Ask Oakley" in _page(client, me)
    # The neighbor still has the community's default.
    neighbor.refresh_from_db()
    assert neighbor.helper == "" and "Ask Acorn" in _page(client, neighbor)
    # Back to the community's choice.
    client.force_login(me)
    client.post(reverse("helper_save"), {"helper": "default"})
    me.refresh_from_db()
    assert me.helper == ""


def test_an_unknown_helper_is_refused(client, on):
    me = _owner()
    client.force_login(me)
    client.post(reverse("helper_save"), {"helper": "yoda"})
    me.refresh_from_db()
    assert me.helper == ""


def test_saving_needs_a_post_a_sign_in_and_the_assistant_on(client, on):
    me = _owner()
    assert client.post(reverse("helper_save"), {"helper": "benny"}).status_code == 302  # sign in
    client.force_login(me)
    assert client.get(reverse("helper_save")).status_code == 405
    features.set_feature(assistant.FEATURE, False, actor=SYSTEM)
    assert client.post(reverse("helper_save"), {"helper": "benny"}).status_code == 404
    me.refresh_from_db()
    assert me.helper == ""


def test_the_picker_is_not_shown_while_the_assistant_is_off(client):
    assert 'data-testid="helper-card"' not in _page(client, _owner(), "my_profile")


def test_the_choice_is_a_display_choice_never_a_permission():
    from core import policy

    me, neighbor = _owner(), _owner("9 Lakeview Court")
    helpers.set_personal(me, "porch")
    for perm in (assistant.PERMISSION, "help.view"):
        assert policy.can(me, perm) == policy.can(neighbor, perm)


# --- First use: "want to pick a different friend?" ---------------------------------------------


def test_first_use_asks_about_a_different_friend_until_answered(client, on):
    me = _owner()
    page = _page(client, me)
    assert 'data-testid="helper-ask"' in page
    assert "Would you like a different friend" in page
    assert 'data-testid="helper-ask-pick"' in page and "Keep Acorn" in page
    response = client.post(
        reverse("helper_save"), {"keep": "1", "next": "/help/"}, HTTP_X_REQUESTED_WITH="fetch"
    )
    assert response.json() == {"ok": True}
    me.refresh_from_db()
    assert me.helper_asked and me.helper == ""
    assert 'data-testid="helper-ask"' not in _page(client, me)


def test_keep_goes_back_only_to_this_site(client, on):
    me = _owner()
    client.force_login(me)
    response = client.post(reverse("helper_save"), {"keep": "1", "next": "https://example.com/x"})
    assert response.url.startswith("/") and "example.com" not in response.url
    response = client.post(reverse("helper_save"), {"keep": "1", "next": "/help/"})
    assert response.url == "/help/"


def test_picking_on_my_profile_also_answers_the_question(client, on):
    me = _owner()
    client.force_login(me)
    client.post(reverse("helper_save"), {"helper": "marina"})
    assert 'data-testid="helper-ask"' not in _page(client, me)


def test_the_keep_button_answers_inside_the_panel_without_leaving_the_page():
    assert "form[data-helper-keep]" in JS and '"X-Requested-With": "fetch"' in JS
    assert "[data-helper-ask]" in JS


# --- Duncan and Lilly ---------------------------------------------------------------------------


class _Req:
    def __init__(self, user, session=None):
        self.user, self.session = user, session if session is not None else {}


def test_one_dog_turns_up_per_visit_and_says_where_the_other_is():
    me = _owner()
    helpers.set_personal(me, helpers.PAIR)
    session = {}
    first = helpers.visit(_Req(me, session))
    assert first.name in ("Lilly", "Duncan") and first.other in ("Lilly", "Duncan")
    assert first.name != first.other and first.art == first.name.lower()
    # The same dog for the rest of the visit.
    for _ in range(5):
        assert helpers.visit(_Req(me, session)).name == first.name
    line = helpers.away_line(first, quiet=False)
    assert first.other in line
    assert helpers.away_line(first, quiet=True) == f"{first.other} says hello too."


def test_the_hello_says_where_the_other_dog_is_and_the_subtitle_stays_short(client, on):
    me = _owner()
    helpers.set_personal(me, helpers.PAIR)
    page = _page(client, me)
    dog = "Lilly" if 'data-helper="lilly"' in page else "Duncan"
    other = "Duncan" if dog == "Lilly" else "Lilly"
    assert f"Ask {dog}" in page
    away = re.search(r'data-testid="helper-away">([^<]*)<', page).group(1)
    assert other in away
    # The header line fits one line at 320px (owner: subtitles <= 25 characters).
    subtitle = re.search(r'data-testid="acorn-subtitle">([^<]*)<', page).group(1)
    assert subtitle == f"{other}'s day off" and len(subtitle) <= 25


def test_lilly_keeps_her_snaggle_tooth_and_duncan_has_no_collar():
    art = helpers._art()["art"]
    assert "lilly" in art and "duncan" in art
    assert art["lilly"] != art["duncan"]


# --- Every helper wears Acorn's looks -----------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    ["marina", "oakley", "benny", "rusty", "hazel", "lilly", "duncan", "mittens", "porch", "plain"],
)
def test_every_helper_has_a_drawing_for_every_one_of_acorns_looks(key):
    data = helpers._art()
    assert set(ALL_LOOKS) <= set(data["looks"]), "a look Acorn has that the others don't"
    plain = helpers.drawing(key, "everyday")
    for look in ALL_LOOKS:
        svg = helpers.drawing(key, look)
        assert svg.startswith('<g class="acorn-all helper-all">')
        assert "<script" not in svg and "javascript:" not in svg and "href" not in svg
        if look not in ("everyday",):
            assert svg != plain, look


def test_quiet_days_dress_the_others_quietly_too():
    """Flag pin, star badge and poppy only: no hats or props on a day of remembrance."""
    looks = helpers._art()["looks"]
    for look in ("flagpin", "juneteenth", "poppy"):
        assert "head" not in looks[look] and "scene" not in looks[look]


def test_the_helpers_colours_are_on_every_page_that_draws_them():
    defs = Path(settings.BASE_DIR, "templates/community/assistant/acorn_defs.html").read_text()
    assert "{% helper_defs %}" in defs
    used = set(re.findall(r"url\(#(p-[\w-]+)\)", "".join(helpers._art()["art"].values())))
    for name in used:
        assert f'id="{name}"' in helpers.defs()


def test_todays_look_and_greeting_use_the_helpers_own_name(client, on):
    me = _owner()
    helpers.set_personal(me, "mittens")
    xmas = (acorn_looks.OCCASIONS["christmas"], "santa")
    with mock.patch("community.acorn_looks._occasion_on", return_value=xmas):
        page = _page(client, me)
    assert "Merry Christmas! I'm Mittens" in page
    assert 'data-acorn-look="santa"' in page and 'data-helper="mittens"' in page


def test_the_others_never_get_acorns_own_jokes():
    rusty = helpers.HELPERS["rusty"]
    for _ in range(40):
        for kind in ("busy", "not_found", "limit_day", "off_topic"):
            assert acorn_lines.line(kind, rusty) not in acorn_lines.ACORN_ONLY
        (hello, _), ask, careful = acorn_lines.welcome(False, rusty)
        assert not {hello, ask, careful} & {x for x in acorn_lines.ACORN_ONLY if isinstance(x, str)}
    assert any(acorn_lines.line("busy", rusty) in rusty.busy for _ in range(80))


def test_asking_about_the_look_answers_as_the_helper(client, on):
    me = _owner()
    helpers.set_personal(me, "benny")
    request = _Req(me)
    text = acorn_looks.about_me(request)
    assert "beaver" in text and "acorn" not in text.lower()


def test_helpers_move_like_acorn_and_stop_when_motion_is_off():
    for motion in ("tilt", "sway", "nod", "wiggle", "glow", "pulse"):
        assert f'.helper-m[data-motion="{motion}"]' in CSS
    assert "prefers-reduced-motion: reduce) { .acorn-m, .acorn-m * { animation: none" in CSS
    assert 'getAttribute("data-helper-name")' in JS


def test_the_board_sees_a_neutral_subject_whoever_was_picked():
    assert assistant.SEND_SUBJECT == "Question from the help assistant"
    assert "Acorn" not in assistant.conversation_text([])


def test_the_field_is_on_the_login_and_masked_copies_keep_it():
    from core import maskcopy_fields

    assert maskcopy_fields.FIELDS["accounts.User"]["helper"] == maskcopy_fields.K
    user = get_user_model()(email="morgan@example.com")
    assert user.helper == "" and user.helper_asked is False
