"""Acorn's welcome for someone new to the portal (D-ACORN-NEWCOMER, owner 2026-12-18).

"For new residents, can he have a welcome banner?"; on the mockup "it's actually awesome ...
keep this" and "can his icon hold a welcome banner instead of the book"; "make it a little more
agnostic to moving in - it might just be a new member added to the household, or at go-live,
everyone will be new". New = the login was made in the last 30 days. All data is fictional."""

from __future__ import annotations

import datetime
import html
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from community import acorn_looks, assistant, newcomer
from community.models import HelpMark
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db
JS = Path(settings.BASE_DIR, "static/js/assistant.js").read_text()
LOOKS = Path(settings.BASE_DIR, "templates/community/assistant/acorn_looks.html").read_text()
EVERYDAY = acorn_looks.Today(acorn_looks.EVERYDAY, "everyday")


@pytest.fixture(autouse=True)
def everyday():
    with mock.patch("community.acorn_looks.today", return_value=EVERYDAY):
        yield


@pytest.fixture
def on():
    with mock.patch("core.ai.api_key", return_value="TESTONLY-gemini"):
        features.set_feature(assistant.FEATURE, True, actor=SYSTEM)
        yield


def _joined(user, days: int):
    when = timezone.now() - datetime.timedelta(days=days)
    get_user_model().objects.filter(pk=user.pk).update(date_joined=when)
    user.refresh_from_db()
    return user


def _owner(days: int, street: str = "7 Lakeview Court"):
    return _joined(make_member(lots=[LotFactory(street_address=street)]), days)


def _home(client, user) -> str:
    client.force_login(user)
    return html.unescape(client.get(reverse("home")).content.decode())


def test_someone_new_to_the_portal_gets_his_welcome_card(client, on):
    page = _home(client, _owner(3))
    assert 'data-testid="newcomer-welcome"' in page
    assert "Welcome aboard" in page
    assert "moving in" not in page.lower()
    assert 'data-acorn-look="welcome"' in page and "WELCOME" in page
    for words in (
        "Getting around",
        "Ask to change your home",
        "Meet the board",
        "Read the rules",
    ):
        assert words in page
    assert 'data-testid="newcomer-ask"' in page and 'data-testid="newcomer-hide"' in page
    assert "Hide me" in page


def test_the_card_counts_from_the_login_not_a_move(client, on):
    """At go-live a long-time owner gets a new login: welcomed. A login over 30 days old: not."""
    assert newcomer.is_new(_owner(0, "9 Lakeview Court"))
    assert newcomer.is_new(_owner(29, "11 Lakeview Court"))
    assert not newcomer.is_new(_owner(30, "13 Lakeview Court"))
    assert 'data-testid="newcomer-welcome"' not in _home(client, _owner(45, "15 Lakeview Court"))


def test_hide_this_marks_only_my_login(client, on):
    me = _owner(2)
    other = _owner(2, "21 Lakeview Court")
    client.force_login(me)
    response = client.post(reverse("acorn_welcome_hide"))
    assert response.status_code == 302 and response.url == reverse("home")
    assert HelpMark.objects.filter(user=me, key=newcomer.HIDDEN).count() == 1
    assert not HelpMark.objects.filter(user=other, key=newcomer.HIDDEN).exists()
    assert 'data-testid="newcomer-welcome"' not in _home(client, me)
    assert 'data-testid="newcomer-welcome"' in _home(client, other)


def test_hide_needs_a_post_and_a_sign_in(client, on):
    me = _owner(2)
    assert client.post(reverse("acorn_welcome_hide")).status_code == 302  # to sign in
    assert not HelpMark.objects.filter(key=newcomer.HIDDEN).exists()
    client.force_login(me)
    assert client.get(reverse("acorn_welcome_hide")).status_code == 405


def test_no_card_while_acorn_is_off(client):
    assert 'data-testid="newcomer-welcome"' not in _home(client, _owner(2))


def test_a_tenant_is_not_sent_to_pages_they_cannot_open(on):
    me = _owner(2)
    with mock.patch(
        "core.policy.can", side_effect=lambda user, action, *a, **k: action != "arc.submit"
    ):
        words = [w for w, _ in newcomer.places(me)]
    assert "Ask to change your home" not in words and "Meet the board" in words


def test_he_holds_a_welcome_banner_instead_of_his_book():
    start = LOOKS.index('{% elif look == "welcome" %}')
    welcome = LOOKS[start : LOOKS.index("{%", start + 10)]
    assert 'class="acorn-banner"' in welcome and ">WELCOME</text>" in welcome
    assert "acorn-book" not in welcome
    assert acorn_looks.WEARING["welcome"] == "a welcome banner"


def test_ask_me_anything_opens_his_panel():
    assert 'document.querySelectorAll("[data-acorn-open]")' in JS
    assert 'el.addEventListener("click", function () { if (panel.hidden) open(); });' in JS


# --- Owner 2026-12-20: "prompt payment setup if the payment setup hasn't been done. Move
# "ask me anything" to the same line as the chips, and then put "Hide me" in the top right
# hand corner." ---------------------------------------------------------------------------------

CARD = Path(settings.BASE_DIR, "templates/community/assistant/newcomer.html").read_text()


def _card(page: str) -> str:
    start = page.index('data-testid="newcomer-welcome"')
    return page[start : page.index("</section>", start)]


def test_he_points_to_finish_setting_up_while_it_shows(client, on):
    """Owner 2026-12-21: one place for what is left, and Set up payments first while
    payments aren't set up ("There needs to be an ability to pay"), never hidden with the
    Finish setting up item."""
    me = _owner(2)
    with mock.patch("payments.autopay.autopay_enabled", return_value=True):
        card = _card(_home(client, me))
        assert 'data-testid="newcomer-finish"' in card and "Finish setting up" in card
        assert f'href="{reverse("getting_started")}"' in card
        assert 'data-testid="newcomer-pay"' in card and "First, set up your payments." in card
        assert card.index("newcomer-pay") < card.index("newcomer-finish")
        assert card.index("newcomer-finish") < card.index("Getting around")
        # Don't show again on the item: the card stops pointing to it, not to payments.
        from community import checklist

        checklist.mark(me, HelpMark.Kind.DISMISSED, checklist.ALL)
        card = _card(_home(client, me))
        assert "newcomer-finish" not in card and "Finish setting up below" not in card
        assert 'data-testid="newcomer-pay"' in card


def test_no_payment_prompt_when_autopay_is_on_or_not_offered(client, on):
    me = _owner(2)
    with mock.patch("payments.autopay.autopay_enabled", return_value=False):
        assert "newcomer-pay" not in _card(_home(client, me))
    from payments import autopay

    on_state = mock.Mock(status=autopay.ON)
    with (
        mock.patch("payments.autopay.autopay_enabled", return_value=True),
        mock.patch("payments.autopay.state", return_value=on_state),
        mock.patch(
            "community.models.Account.objects.filter",
            return_value=[mock.Mock(pk=1)],
        ),
    ):
        assert newcomer.payment_link(me) == ""


def test_a_payment_check_that_fails_never_costs_the_card(client, on):
    me = _owner(2)
    with mock.patch("community.checklist.payment_url", side_effect=RuntimeError):
        assert newcomer.payment_link(me) == ""


def test_ask_me_anything_sits_on_the_chips_line_and_hide_me_top_right():
    row = CARD[CARD.index('<div class="acorn-hello-row">') :]
    assert row.index('<ul class="acorn-hello-links">') < row.index("</ul>")
    assert row.index("</ul>") < row.index('data-testid="newcomer-ask"') < row.index("</section>")
    assert ">Ask me anything</button>" in row
    head = CARD[CARD.index('<div class="acorn-hello-head">') :]
    head = head[: head.index("</div>")]
    assert 'id="newcomer-h"' in head and ">Hide me</button>" in head
    assert head.index("newcomer-h") < head.index("Hide me")
    assert "Hide this" not in CARD and "acorn-hello-actions" not in CARD
    css = Path(settings.BASE_DIR, "static/css/site.css").read_text()
    assert ".acorn-hello-head { display: flex; align-items: center;" in css
    assert "justify-content: space-between" in css
