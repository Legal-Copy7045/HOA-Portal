"""Announcements on the dashboard (owner, 2026-12-02): the reader's audience,
urgent first, an optional expiry set when publishing (after it the
announcement leaves the dashboard and stays on Announcements, marked
expired), and Hide for one's own login only (append-only rows; a co-owner
still sees it; Show on my dashboard again). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import services
from comms.models import Announcement, AnnouncementDismissal, Audience
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot = LotFactory()
    return {
        "board": make_member(board=True),
        "owner": make_member(lots=[lot]),
        "co_owner": make_member(lots=[lot]),
        "other": make_member(lots=[LotFactory()]),
    }


def _publish(w, title, **kw):
    return services.publish_announcement(
        title=title, body="Details in the portal.", actor=w["board"], **kw
    )


def _dash(client, user) -> str:
    client.force_login(user)
    response = client.get("/")
    assert response.status_code == 200
    html = response.content.decode()
    if 'data-testid="dash-news"' not in html:
        return ""
    return html.split('data-testid="dash-news"', 1)[1].split("</section>", 1)[0]


def test_latest_news_on_the_dashboard_urgent_first(client, w):
    _publish(w, "Pool opens")
    _publish(w, "Water main break", urgent=True)
    _publish(w, "Older news")
    news = _dash(client, w["owner"])
    assert news.index("Water main break") < news.index("Older news")
    assert news.count('data-testid="news-row"') == services.DASHBOARD_NEWS
    assert "Urgent" in news


def test_board_only_news_reaches_only_its_audience(client, w):
    _publish(w, "Board only quotes", audience=Audience.BOARD)
    assert "Board only quotes" not in _dash(client, w["owner"])
    assert "Board only quotes" in _dash(client, w["board"])


def test_an_expiry_takes_it_off_the_dashboard_and_marks_it_expired(client, w):
    tomorrow = timezone.localdate() + datetime.timedelta(days=1)
    a = _publish(w, "Road closed", expires_at=tomorrow)
    assert "Road closed" in _dash(client, w["owner"])
    with pytest.raises(services.CommsError):
        _publish(w, "Bad expiry", expires_at=timezone.localdate() - datetime.timedelta(days=1))
    # After it expires (Announcement rows are never edited: a later clock).
    import time_machine

    with time_machine.travel(a.expires_at + datetime.timedelta(minutes=1), tick=False):
        assert "Road closed" not in _dash(client, w["owner"])
        page = client.get(reverse("announcements")).content.decode()
        assert "Road closed" in page and 'data-testid="announcement-expired"' in page


def test_the_publish_form_offers_the_optional_expiry(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("announcements")).content.decode()
    assert 'name="expires_at"' in page
    response = client.post(
        reverse("announcements"),
        {
            "title": "Snow plan",
            "body": "Plows at two inches.",
            "audience": Audience.MEMBERS,
            "expires_at": (timezone.localdate() + datetime.timedelta(days=5)).isoformat(),
        },
    )
    assert response.status_code == 302
    assert Announcement.objects.get(title="Snow plan").expires_at is not None


def test_hide_is_for_ones_own_login_only(client, w):
    a = _publish(w, "Hide me")
    client.force_login(w["owner"])
    url = reverse("announcement_dashboard", args=[a.pk])
    assert client.post(url, {"action": "hide", "next": "/"}).status_code == 302
    assert "Hide me" not in _dash(client, w["owner"])
    # The co-owner of the same home still sees it.
    assert "Hide me" in _dash(client, w["co_owner"])
    # The archive keeps it and offers it back.
    client.force_login(w["owner"])
    page = client.get(reverse("announcements")).content.decode()
    assert "Hide me" in page and 'data-testid="announcement-show"' in page
    client.post(url, {"action": "show"})
    assert "Hide me" in _dash(client, w["owner"])
    rows = list(AnnouncementDismissal.objects.filter(user=w["owner"]))
    assert [r.hidden for r in rows] == [True, False]  # nothing deleted or changed
    with pytest.raises(AppendOnlyError):
        rows[0].delete()


def test_nobody_hides_for_someone_else_or_outside_their_audience(client, w):
    board_only = _publish(w, "Board only", audience=Audience.BOARD)
    client.force_login(w["other"])
    url = reverse("announcement_dashboard", args=[board_only.pk])
    assert client.post(url, {"action": "hide"}).status_code == 404
    # A post hides only for the login that sent it: another owner's dashboard is unchanged.
    a = _publish(w, "Shared news")
    client.post(reverse("announcement_dashboard", args=[a.pk]), {"action": "hide"})
    assert "Shared news" in _dash(client, w["owner"])
    assert not AnnouncementDismissal.objects.filter(user=w["owner"]).exists()
    # GET does nothing.
    client.force_login(w["owner"])
    assert client.get(reverse("announcement_dashboard", args=[a.pk])).status_code == 405


def test_a_foreign_next_url_is_not_followed(client, w):
    a = _publish(w, "Redirect test")
    client.force_login(w["owner"])
    response = client.post(
        reverse("announcement_dashboard", args=[a.pk]),
        {"action": "hide", "next": "https://example.com/"},
    )
    assert response["Location"] == reverse("announcements")
