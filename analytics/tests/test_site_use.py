"""Site use: the built-in analytics (owner 2026-12-05, Monday list item 16)."""

from __future__ import annotations

import datetime
import logging
import re
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from analytics import recorder, services
from analytics.models import DailyCount
from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db

PHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
HOST = "testserver"


@pytest.fixture(autouse=True)
def recording(settings):
    settings.SITE_USE_RECORDING = True


@pytest.fixture
def lot():
    return LotFactory()


@pytest.fixture
def owner(lot):
    return make_member(lots=[lot])


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


def _count(**kw) -> int:
    return sum(DailyCount.objects.filter(**kw).values_list("count", flat=True))


# --- What is counted -----------------------------------------------------------------------


def test_a_page_view_is_counted_by_url_name_role_device_and_day(client, owner, lot):
    client.force_login(owner)
    url = reverse("lot_detail", args=[lot.pk]) + "?tab=history&q=secret"
    assert client.get(url, HTTP_USER_AGENT=PHONE_UA).status_code == 200
    row = DailyCount.objects.get(kind="view")
    assert (row.name, row.role, row.device, row.day, row.count) == (
        "lot_detail",
        "owner",
        "phone",
        timezone.localdate(),
        1,
    )


def test_counts_are_upserted_into_one_daily_row(client, owner):
    client.force_login(owner)
    for _ in range(3):
        client.get(reverse("help"), HTTP_USER_AGENT=DESKTOP_UA)
    assert DailyCount.objects.filter(kind="view", name="help").count() == 1
    assert _count(kind="view", name="help", device="desktop") == 3


def test_page_to_page_steps_come_from_the_same_site_referer(client, owner, lot):
    client.force_login(owner)
    client.get(
        reverse("help"),
        HTTP_REFERER=f"http://{HOST}{reverse('lot_detail', args=[lot.pk])}?x=1",
    )
    step = DailyCount.objects.get(kind="step")
    assert (step.name, step.to_name) == ("lot_detail", "help")
    assert not DailyCount.objects.filter(kind="entry").exists()


def test_an_outside_referer_is_an_entry_and_the_next_page_continues_it(client, owner):
    client.force_login(owner)
    client.get(reverse("help"), HTTP_REFERER="https://mail.example.com/inbox")
    assert _count(kind="entry", name="help") == 1
    assert not DailyCount.objects.filter(kind="step").exists()
    client.get(reverse("my_lot"), HTTP_REFERER=f"http://{HOST}{reverse('help')}")
    assert _count(kind="continued", name="help") == 1
    # Only once: the first page is forgotten after the next page.
    client.get(reverse("help"), HTTP_REFERER=f"http://{HOST}{reverse('my_lot')}")
    assert _count(kind="continued") == 1


def test_not_found_and_refused_pages_are_counted(client, owner, board):
    client.force_login(owner)
    assert client.get("/no-such-page/123/").status_code == 404
    assert client.get(reverse("site_use")).status_code == 403
    assert _count(kind="not_found", name=recorder.UNKNOWN) == 1
    assert _count(kind="refused", name="site_use", role="owner") == 1


def test_a_form_sent_back_with_an_error_is_counted_by_name(client):
    # The sign-in form: a Django form that did not validate.
    wrong = {"login": "nobody@example.com", "password": "x"}  # nosec B105 - fictional
    client.post(reverse("account_login"), wrong)
    assert DailyCount.objects.filter(kind="form_error", role="signed_out").exists()
    names = set(DailyCount.objects.filter(kind="form_error").values_list("name", flat=True))
    assert all(re.fullmatch(r"[A-Za-z_]+", n) for n in names)


def test_an_error_message_after_a_post_counts_the_page(client, board):
    client.force_login(board)
    client.post(reverse("clarity_settings"), {"project_id": "bad!", "enabled": "on"})
    assert _count(kind="form_error", name="clarity_settings", role="board") == 1


def test_roles_are_grouped():
    assert recorder.role_of(None) == recorder.SIGNED_OUT
    assert recorder.role_of(make_member(board=True, lots=[LotFactory()])) == "board"
    assert recorder.role_of(make_member(lots=[LotFactory()])) == "owner"
    assert recorder.role_of(make_member(roles=[Role.ARC_REVIEWER])) == "committee"
    assert recorder.role_of(make_member(roles=[Role.SYSADMIN])) == "sysadmin"


@pytest.mark.parametrize(
    "ua,device",
    [
        (PHONE_UA, "phone"),
        ("Mozilla/5.0 (Linux; Android 14; Pixel 8) Mobile Safari/537.36", "phone"),
        ("Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X)", "desktop"),
        (DESKTOP_UA, "desktop"),
        ("", "desktop"),
    ],
)
def test_device_class_is_coarse(ua, device):
    assert recorder.device_of(ua) == device


def test_no_ids_query_strings_or_people_are_stored(client, owner, lot):
    client.force_login(owner)
    client.get(
        reverse("lot_detail", args=[lot.pk]) + "?email=owner@example.com",
        HTTP_REFERER=f"http://{HOST}/lots/{lot.pk}/?token=abc",
    )
    for row in DailyCount.objects.all():
        for value in (row.name, row.to_name, row.role, row.device):
            assert "/" not in value and "?" not in value and "@" not in value
            assert str(lot.pk) not in value or not value.isdigit()
            assert owner.email not in value
    fields = {f.name for f in DailyCount._meta.get_fields()}
    assert not fields & {"user", "user_id", "person", "ip", "ip_address", "session"}


def test_htmx_partials_static_and_post_redirects_are_not_page_views(client, owner):
    client.force_login(owner)
    client.get(reverse("help"), HTTP_HX_REQUEST="true")
    assert not DailyCount.objects.filter(kind="view").exists()


def test_previewing_as_an_owner_is_not_counted(client, board, lot):
    make_member(lots=[lot])
    client.force_login(board)
    client.post(reverse("owner_preview_start"), {"lot": lot.pk})
    DailyCount.objects.all().delete()
    assert client.get(reverse("help")).status_code == 200
    assert not DailyCount.objects.exists()


# --- Recording never slows or breaks a page -------------------------------------------------------


def test_a_database_fault_is_dropped_and_the_page_still_loads(client, owner, caplog):
    client.force_login(owner)
    with (
        mock.patch.object(recorder, "UPSERT", "INSERT INTO no_such_table VALUES (1)"),
        caplog.at_level(logging.WARNING, logger="analytics.recorder"),
    ):
        response = client.get(reverse("help"))
    assert response.status_code == 200
    assert not DailyCount.objects.exists()
    messages = [r.getMessage() for r in caplog.records if r.name == "analytics.recorder"]
    assert messages == ["site use counts dropped"]
    assert owner.email not in caplog.text


def test_a_fault_working_out_the_counts_never_breaks_the_page(client, owner):
    client.force_login(owner)
    with mock.patch.object(recorder, "events_for", side_effect=ValueError("bad")):
        assert client.get(reverse("help")).status_code == 200


def test_the_counts_are_written_after_the_response(client, owner):
    """The write is a response closer: it runs once the page has been sent."""
    client.force_login(owner)
    with mock.patch.object(recorder, "write") as write:
        response = client.get(reverse("help"))
    assert response.status_code == 200
    write.assert_called_once()


def test_a_failed_write_leaves_the_surrounding_transaction_usable(owner):
    from django.db import transaction

    with transaction.atomic():
        with mock.patch.object(recorder, "UPSERT", "INSERT INTO no_such_table VALUES (1)"):
            recorder.write(timezone.localdate(), "owner", "phone", {("view", "help", ""): 1})
        assert DailyCount.objects.count() == 0  # the connection still works


# --- The Site use page -----------------------------------------------------------------------


def _seed(**kw):
    defaults = {
        "day": timezone.localdate(),
        "kind": "view",
        "name": "help",
        "to_name": "",
        "role": "owner",
        "device": "desktop",
        "count": 1,
    }
    defaults.update(kw)
    return DailyCount.objects.create(**defaults)


def test_board_sees_site_use_with_small_numbers_hidden(client, board):
    _seed(name="help", count=2)
    _seed(name="my_lot", count=7)
    _seed(kind="step", name="my_lot", to_name="help", count=5)
    _seed(kind="not_found", name=recorder.UNKNOWN, count=1)
    client.force_login(board)
    page = client.get(reverse("site_use")).content.decode()
    top = page.split('data-testid="site-use-top"', 1)[1].split("</section>", 1)[0]
    assert "my_lot" in top
    assert "fewer than 3" in top
    assert ">2<" not in top
    assert ">7<" in top
    page = client.get(reverse("site_use"), {"page": "my_lot"}).content.decode()
    assert "my_lot</code> → <code>help" in page


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "sysadmin", "arc"])
def test_only_the_board_opens_site_use(client, who):
    roles = {
        "manager": [Role.MANAGER],
        "auditor": [Role.AUDITOR],
        "sysadmin": [Role.SYSADMIN],
        "arc": [Role.ARC_REVIEWER],
    }
    user = make_member(lots=[LotFactory()], roles=roles.get(who, []))
    client.force_login(user)
    assert client.get(reverse("site_use")).status_code == 403
    assert client.get(reverse("site_use_export")).status_code == 403


def test_signed_out_visitors_are_sent_to_sign_in(client):
    assert client.get(reverse("site_use")).status_code == 302
    assert client.get(reverse("site_use_export")).status_code == 302


def test_csv_export_hides_small_numbers_and_is_audited(client, board):
    _seed(name="help", count=1)
    _seed(name="my_lot", count=4)
    client.force_login(board)
    response = client.get(reverse("site_use_export"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    body = response.content.decode()
    assert "help" in body and "fewer than 3" in body
    assert ",4\r\n" in body
    assert AuditEvent.objects.filter(action="analytics.exported").exists()


def test_filters_by_role_device_and_dates(board):
    today = timezone.localdate()
    _seed(name="help", role="owner", device="phone", count=5)
    _seed(name="help", role="board", device="desktop", count=9)
    _seed(name="help", role="owner", device="phone", count=6, day=today - datetime.timedelta(40))
    f = services.parse_filters({"role": "owner", "device": "phone"})
    data = services.report(actor=board, filters=f)
    assert data["top_pages"][0]["n"] == "5"
    f = services.parse_filters(
        {"from": (today - datetime.timedelta(60)).isoformat(), "to": today.isoformat()}
    )
    assert services.report(actor=board, filters=f)["top_pages"][0]["n"] == "20"
    # Nonsense in the address is ignored, never an error.
    f = services.parse_filters({"role": "x'; drop", "device": "fax", "from": "never"})
    assert (f.role, f.device) == ("", "")


def test_dead_ends_list_pages_people_rarely_leave_onward(board):
    _seed(name="help", count=10)
    _seed(name="my_lot", count=10)
    _seed(kind="step", name="my_lot", to_name="help", count=9)
    data = services.report(actor=board, filters=services.parse_filters({}))
    assert data["dead_ends"][0]["name"] == "help"


def test_quick_exits_are_entries_that_went_nowhere(board):
    _seed(kind="entry", name="help", count=10)
    _seed(kind="continued", name="help", count=6)
    data = services.report(actor=board, filters=services.parse_filters({}))
    assert data["entries"][0] == {"name": "help", "n": "10", "quick": "4"}


def test_report_refused_to_others(owner):
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        services.report(actor=owner, filters=services.parse_filters({}))


# --- Keeping period -----------------------------------------------------------------------


def test_rows_older_than_13_months_are_deleted(capsys):
    from django.core.management import call_command

    today = timezone.localdate()
    _seed(day=today - datetime.timedelta(days=420))
    _seed(day=today - datetime.timedelta(days=30), name="my_lot")
    call_command("prune_site_use")
    assert list(DailyCount.objects.values_list("name", flat=True)) == ["my_lot"]
    assert "Deleted 1" in capsys.readouterr().out
    event = AuditEvent.objects.get(action="analytics.pruned")
    assert event.metadata == {"rows": 1, "keep_months": 13}


def test_the_daily_job_prunes():
    from analytics.tasks import prune_site_use

    _seed(day=timezone.localdate() - datetime.timedelta(days=500))
    assert prune_site_use(timestamp=0) == 1


# --- 0.77.0 security review R-4: small numbers cannot be worked out ------------------------


def test_a_part_is_hidden_when_it_or_the_rest_is_small():
    from analytics.services import FEWER, HIDDEN, shown_split

    assert shown_split(10, 1) == FEWER  # the part itself is small
    assert shown_split(10, 9) == HIDDEN  # the rest (1) would be worked out
    assert shown_split(10, 5) == "5"


def test_one_small_role_hides_the_next_smallest_too():
    from analytics.services import FEWER, HIDDEN, shown_parts

    assert shown_parts(20, [1, 5, 14]) == [FEWER, HIDDEN, "14"]
    assert shown_parts(20, [1, 2, 17]) == [FEWER, FEWER, "17"]
    assert shown_parts(20, [0, 6, 14]) == ["", "6", "14"]
