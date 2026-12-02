"""Unread resolutions and policies (0.60.0, owner request): per login read
marks, the page's Unread badges and Mark as read, and the menu count."""

import re
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import my_items
from core.append_only import AppendOnlyError
from governance import services
from governance.models import ResolutionRead

pytestmark = pytest.mark.django_db


def _bubble(html: str, label: str):
    m = re.search(
        rf"<span>{re.escape(label)}</span>(?:<span class=\"badge-count\"[^>]*>(\d+)<)?", html
    )
    assert m, f"menu entry {label!r} not found"
    return int(m.group(1)) if m.group(1) else None


@pytest.fixture
def w():
    lot = LotFactory()
    board = make_member(board=True)
    co_a, co_b = make_member(lots=[lot]), make_member(lots=[lot])  # co-owners of one home
    today = timezone.localdate()

    def record(title, days_ago=0, supersedes=None):
        return services.record_resolution(
            kind="policy",
            title=title,
            text=f"{title} text.",
            adopted_on=today - timedelta(days=days_ago),
            supersedes=supersedes,
            actor=board,
        )

    old = record("Pool hours 2019", days_ago=4000)  # before any login: counts as read
    first = record("Trash cans")
    second = record("Quiet hours")
    return {
        "board": board,
        "a": co_a,
        "b": co_b,
        "old": old,
        "first": first,
        "second": second,
        "record": record,
    }


def _ids(user):
    return set(services.unread_resolutions(user).values_list("pk", flat=True))


def test_new_resolutions_are_unread_and_the_archive_is_not(w):
    assert _ids(w["a"]) == {w["first"].pk, w["second"].pk}
    assert w["old"].pk not in _ids(w["a"])


def test_a_superseded_resolution_is_no_longer_unread(w):
    third = w["record"]("Trash cans (amended)", supersedes=w["first"])
    assert _ids(w["a"]) == {w["second"].pk, third.pk}


def test_one_co_owner_reading_does_not_mark_it_for_the_other(client, w):
    client.force_login(w["a"])
    response = client.post(reverse("resolution_read", args=[w["first"].pk]))
    assert response.status_code == 302
    assert response["Location"] == f"{reverse('resolutions')}#res-{w['first'].pk}"
    assert _ids(w["a"]) == {w["second"].pk}
    assert _ids(w["b"]) == {w["first"].pk, w["second"].pk}
    # Marking again changes nothing; the mark is the signed-in login's only.
    client.post(reverse("resolution_read", args=[w["first"].pk]), {"user": w["b"].pk})
    assert ResolutionRead.objects.filter(resolution=w["first"]).count() == 1
    assert not ResolutionRead.objects.filter(user=w["b"]).exists()


def test_read_marks_are_never_changed_or_deleted(w):
    services.mark_resolution_read(w["first"], w["a"])
    mark = ResolutionRead.objects.get(user=w["a"])
    with pytest.raises(AppendOnlyError):
        mark.delete()
    with pytest.raises(AppendOnlyError):
        ResolutionRead.objects.filter(user=w["a"]).delete()


def test_mark_all_as_read_is_the_logins_own(client, w):
    client.force_login(w["a"])
    response = client.post(reverse("resolutions_read_all"), {"all": "1"})
    assert response["Location"] == f"{reverse('resolutions')}?all=1#results"
    assert _ids(w["a"]) == set()
    assert _ids(w["b"]) == {w["first"].pk, w["second"].pk}


def test_one_you_cannot_see_is_not_found(client, w):
    """A login without community pages (a sysadmin alone) sees no resolution:
    marking one is not found, and nothing is recorded."""
    sysadmin = make_member(roles=[Role.SYSADMIN])
    client.force_login(sysadmin)
    assert client.post(reverse("resolution_read", args=[w["first"].pk])).status_code == 404
    assert client.post(reverse("resolutions_read_all")).status_code == 403
    assert not ResolutionRead.objects.filter(user=sysadmin).exists()
    assert services.unread_resolution_ids(sysadmin) == frozenset()
    client.force_login(w["a"])
    assert client.post(reverse("resolution_read", args=[999999])).status_code == 404


def test_marking_needs_a_post(client, w):
    client.force_login(w["a"])
    assert client.get(reverse("resolution_read", args=[w["first"].pk])).status_code == 405
    assert client.get(reverse("resolutions_read_all")).status_code == 405
    assert not ResolutionRead.objects.exists()


def test_the_page_badges_and_the_menu_count_agree(client, w):
    client.force_login(w["a"])
    html = client.get(reverse("resolutions")).content.decode()
    assert html.count('data-testid="resolution-unread"') == 2
    assert html.count('data-testid="resolution-read"') == 2
    assert 'data-testid="resolutions-read-all"' in html
    assert _bubble(html, "Resolutions and policies") == 2
    client.post(reverse("resolution_read", args=[w["second"].pk]))
    html = client.get(reverse("resolutions")).content.decode()
    assert html.count('data-testid="resolution-unread"') == 1
    assert 'data-testid="resolutions-read-all"' not in html  # only when more than one
    assert _bubble(html, "Resolutions and policies") == 1
    client.post(reverse("resolution_read", args=[w["first"].pk]))
    html = client.get(reverse("resolutions")).content.decode()
    assert 'data-testid="resolution-unread"' not in html
    assert _bubble(html, "Resolutions and policies") is None


def test_the_count_is_not_a_my_items_to_do(w):
    counts = my_items.nav_counts(w["a"])
    assert counts["resolutions"] == 2
    assert counts["my_items"] == len(my_items.items_for(w["a"]))
    assert not [i for i in my_items.items_for(w["a"]) if i.nav == "resolutions"]


def test_board_members_have_their_own_marks(client, w):
    board = w["board"]
    # The board member's login was created before today's resolutions.
    assert _ids(board) == {w["first"].pk, w["second"].pk}
    client.force_login(board)
    client.post(reverse("resolutions_read_all"))
    assert _ids(board) == set()
    assert _ids(w["a"]) == {w["first"].pk, w["second"].pk}


def test_a_preview_marks_nothing_and_shows_no_ones_reading(client, w, settings):
    settings.SEED_DEMO_ALLOWED = True  # View as a person exists only on test systems
    settings.DEPLOYMENT_STAGE = "poc"
    from core.tests.test_view_as_person import _view_as

    _view_as(client, w["board"], w["a"])
    html = client.get(reverse("resolutions")).content.decode()
    assert 'data-testid="resolution-unread"' not in html
    client.post(reverse("resolution_read", args=[w["first"].pk]))
    assert not ResolutionRead.objects.exists()


def test_the_page_reads_the_marks_once(client, w):
    client.force_login(w["a"])
    client.get(reverse("resolutions"))
    for i in range(6):
        w["record"](f"More {i}")
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(reverse("resolutions")).status_code == 200
    reads = [q["sql"] for q in ctx.captured_queries if "governance_resolutionread" in q["sql"]]
    assert len(reads) == 1  # the menu's count and the page's badges share one query
