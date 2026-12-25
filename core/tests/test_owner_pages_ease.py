"""Owner pages made easier to use (#719 to #722, D-OWNER-EASE): forms open at what
to fix, a refused booking keeps what was typed, nothing hides behind the phone's
bottom bar or runs off the screen, and the words say what the portal really does."""

from __future__ import annotations

import datetime
import re
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from community import reservations
from community.models import CommonArea, Reservation
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access

CSS = Path("static/css/site.css").read_text()


# --- Forms with something to fix (#719) -------------------------------------------------


@pytest.fixture
def booking():
    FeatureSetting.objects.create(key="reservations", enabled=True)
    home, other = LotFactory(), LotFactory()
    area = CommonArea.objects.create(name="Pavilion", kind="amenity")
    reservations.save_area_settings(
        area, actor=SYSTEM, bookable=True, needs_approval=False, citation="Rules (test)"
    )
    start = timezone.localtime() + datetime.timedelta(days=3)
    start = start.replace(hour=10, minute=0, second=0, microsecond=0)
    return {
        "area": area,
        "home": home,
        "owner": make_member(lots=[home]),
        "other": other,
        "neighbor": make_member(lots=[other]),
        "start": start,
        "end": start + datetime.timedelta(hours=2),
    }


def _typed(booking, **changes) -> dict:
    return {
        "area": booking["area"].pk,
        "lot": booking["home"].pk,
        "starts_at": f"{booking['start']:%Y-%m-%dT%H:%M}",
        "ends_at": f"{booking['end']:%Y-%m-%dT%H:%M}",
        "purpose": "Birthday lunch",
    } | changes


def _taken(booking):
    return reservations.request_reservation(
        area=booking["area"],
        lot_id=booking["other"].pk,
        starts_at=booking["start"],
        ends_at=booking["end"],
        purpose="Neighbor's private party",
        actor=booking["neighbor"],
    )


@pytest.mark.django_db
def test_a_booking_refused_as_taken_keeps_what_was_typed(client, booking):
    _taken(booking)
    client.force_login(booking["owner"])
    page = client.post(reverse("reservations"), _typed(booking))
    text = page.content.decode()
    assert page.status_code == 200
    assert "That time is already booked. Choose another time." in text
    assert "Birthday lunch" in text and f"{booking['start']:%Y-%m-%dT%H:%M}" in text
    # The page comes back as the owner may see it: never the neighbor's purpose.
    assert "Neighbor&#x27;s private party" not in text
    with system_access("test"):
        assert Reservation.objects.count() == 1


@pytest.mark.django_db
def test_an_incomplete_booking_names_what_is_missing_and_keeps_the_rest(client, booking):
    client.force_login(booking["owner"])
    text = client.post(reverse("reservations"), _typed(booking, ends_at="")).content.decode()
    box = text.split("form-errors", 1)[1].split("</ul>", 1)[0]
    assert box.count("<li>") == 1 and 'href="#id_ends_at"' in box
    assert "Birthday lunch" in text


@pytest.mark.django_db
def test_a_booking_for_somebody_elses_home_is_refused(client, booking):
    client.force_login(booking["owner"])
    page = client.post(reverse("reservations"), _typed(booking, lot=booking["other"].pk))
    assert page.status_code == 200 and booking["other"].label not in page.content.decode()
    with system_access("test"):
        assert not Reservation.objects.exists()


def test_a_page_with_errors_opens_at_the_message():
    js = Path("static/js/app.js").read_text()
    body = js[js.index("function toErrors()") : js.index("function toErrors()") + 900]
    assert "main .form-errors, main .errorlist.nonfield" in body
    assert "box.focus(" in body and "box.scrollIntoView(" in body
    assert "else toErrors();" in js  # an address with a #part opens there instead
    # A form sent with files swaps its page in place: the same box first.
    assert 'querySelector(".form-errors") ||' in Path("static/js/upload-progress.js").read_text()


# --- Phones, large text, keyboard (#720, #721) -------------------------------------------


def test_the_item_in_use_stops_above_the_phone_tab_bar():
    rule = re.search(r"html:has\(\.tabbar\) \{ scroll-padding-bottom: ([^}]+)\}", CSS)
    assert rule and "--tabbar-h" in rule[1] and "safe-area-inset-bottom" in rule[1]


def test_the_calendar_menu_stays_on_a_phones_screen():
    rule = re.search(r"details\.menu-details\.cal-menu > \.panel-body \{([^}]+)\}", CSS)
    assert rule and "left: 1rem" in rule[1] and "right: 1rem" in rule[1]


@pytest.mark.django_db
def test_an_email_reads_out_each_link_once_and_its_footer_is_dark_enough():
    html = Path("templates/email/base.html").read_text()
    arrow = html[: html.index("&rsaquo;")].rsplit("<a ", 1)[1]
    assert 'aria-hidden="true"' in arrow and 'tabindex="-1"' in arrow
    assert "#8a988f" not in html


# --- Plain words (#722) ------------------------------------------------------------------


@pytest.mark.django_db
def test_autopay_is_described_as_it_works():
    from payments.services import AUTOPAY_LINE

    help_source = Path("community/help.py").read_text()
    assert "not late fees or fines" in AUTOPAY_LINE
    assert "your charges are paid automatically" not in AUTOPAY_LINE
    assert "Pay {terms} automatically to" not in help_source
    # The help names the buttons as the page shows them (payments.hub).
    assert "Set up monthly auto-pay" in help_source and "Set up annual auto-pay" in help_source
    assert "only if you include them in monthly" in help_source


@pytest.mark.parametrize(
    ("hour", "words"),
    [(0, "the end of Tue Dec 29"), (9, "Wed Dec 30, 9:00 AM")],
    ids=["midnight", "morning"],
)
def test_a_midnight_deadline_names_the_day_that_ends(hour, words):
    from operations.templatetags.volunteering_tags import deadline

    at = timezone.make_aware(datetime.datetime(2026, 12, 30, hour))
    assert deadline(at) == words


def test_a_plain_sentence_leaves_out_the_account_number():
    from ledger.insights import _plain_name

    assert _plain_name("5300 Insurance") == "Insurance"
    assert _plain_name("5300 Insurance, 5310 Bonds") == "Insurance, Bonds"
    assert _plain_name("Insurance") == "Insurance"


@pytest.mark.django_db
def test_sign_in_pages_use_everyday_words(client):
    reset = client.get(reverse("account_reset_password")).content.decode()
    assert "Forgot your password?" in reset and reverse("signin_help") in reset
    assert "Forgotten" not in reset and "Reset My Password" not in reset
    source = Path("templates/account/base_reauthenticate.html").read_text()
    assert "reauthenticate to safeguard" not in source and "Confirm Access" not in source
    code = Path("templates/account/request_login_code.html").read_text()
    assert "special code" not in code


@pytest.mark.django_db
def test_owners_see_fees_not_charged_as_one_list_and_the_board_keeps_the_cards(client):
    client.force_login(make_member(lots=[LotFactory()]))
    owner = client.get(reverse("fees_and_fines")).content.decode()
    assert owner.count('data-testid="fees-not-charged"') == 1
    client.force_login(make_member(board=True))
    board = client.get(reverse("fees_and_fines")).content.decode()
    assert "fees-not-charged" not in board
    keys = re.compile(r'data-fee="([^"]+)"')
    assert sorted(keys.findall(owner)) == sorted(keys.findall(board))  # none is hidden
