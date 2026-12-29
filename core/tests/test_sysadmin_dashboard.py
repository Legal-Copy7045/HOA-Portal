"""System administration (D-SYSADMIN, owner 2026-12-18: "Put a refactoring
of Server Tasks and System Status on the list - these pages are very long and
the difference between them isn't clear"; "maybe some graphs to show what's
going on would be good too"; the dashboard replaces System status, Server
tasks, Incidents and Error reports in the menu).

Presentation only: who may open what is unchanged (health figures stay the
sysadmin's, D9; the board reads backups, the update card and the history),
every task sits on exactly one area page, and every button still goes
through the view that always handled it.
"""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import ops_trends, sysadmin
from core.models import ErrorTally, HostTask, ServerSample, UpdateStatus

pytestmark = pytest.mark.django_db
GB = 1024 * 1024  # kB

# The HostTask kinds that are not tasks a person starts.
NOT_TASKS: set[str] = set()


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


def test_every_server_task_has_exactly_one_area():
    placed: dict[str, list[str]] = {}
    for area in sysadmin.AREAS:
        for kind in area.kinds:
            placed.setdefault(kind, []).append(area.slug)
    kinds = {str(k) for k in HostTask.Kind.values} - NOT_TASKS
    missing = sorted(kinds - set(placed))
    twice = {k: v for k, v in placed.items() if len(v) > 1}
    unknown = sorted(set(placed) - kinds)
    assert not missing, f"Put these server tasks on an area page (core/sysadmin.py): {missing}"
    assert not twice, f"These tasks are on more than one area page: {twice}"
    assert not unknown, f"Not server tasks: {unknown}"


def test_every_area_keeps_the_permission_of_what_it_shows():
    # The board (system.view_tasks) never reaches a page with health figures.
    for area in sysadmin.AREAS:
        assert area.permission in (
            "system.view_status",
            "system.view_tasks",
            "system.run_task",
            "system.helper_insights",  # D-HELPER-INSIGHTS: sysadmins only, counts only
            "system.service_costs",  # D-SERVICE-COSTS: amounts only; the board's too
            "system.signin_insights",  # D-SIGNIN-EASY: sysadmins only, counts only
            "system.connector_review",  # D-CONNECTOR: sysadmins only, no owner data
        ), area.slug
    assert {a.slug for a in sysadmin.AREAS if a.permission == "system.view_tasks"} == {
        "backups",
        "updates",
        "secrets",
        "testing",
        "history",
        "jobs",  # D-JOB-TIMES: the board reads the times, a sysadmin changes them
    }


def test_the_sysadmin_menu_has_one_entry_for_the_four_pages(client, admin):
    from core.tests.test_nav_streamline import menu

    server = menu(client, admin)["Server"]
    assert server[0] == "System administration"
    for gone in ("System status", "Server tasks", "Incidents", "Error reports"):
        assert gone not in server


def test_the_dashboard_leads_with_what_needs_action(client, admin):
    client.force_login(admin)
    response = client.get(reverse("sysadmin_home"))
    assert response.status_code == 200
    html = response.content.decode()
    needs = html.index('data-testid="needs-action"')
    assert needs < html.index('data-testid="ops-tiles"') < html.index('data-testid="ops-areas"')
    for slug in ("health", "backups", "updates", "files", "usage", "errors", "history"):
        assert f'data-testid="area-{slug}"' in html
    assert f'href="{reverse("incidents")}"' in html  # Incidents keeps its own page
    # Release review 0.148 (SIR-501/502): the count badge shows what the card
    # lists (alerts, approvals and key changes too: catch-up #333), and nothing is listed twice.
    ctx = response.context
    n = ctx["needs_count"]
    card = html[needs : html.index('data-testid="ops-tiles"')]
    assert n >= len(ctx["failing"]) + len(ctx["task_first"]) + card.count('class="alert ')
    if n:
        assert f'<span class="badge-count">{n}</span>' in html
    labels = [d["label"] for d in [*ctx["failing"], *ctx["task_first"]]]
    assert len(labels) == len(set(labels)), labels


def test_old_addresses_send_people_to_their_new_page(client, admin, board):
    client.force_login(admin)
    for name in ("system_status", "server_tasks"):
        assert client.get(reverse(name))["Location"] == reverse("sysadmin_home")
    client.force_login(board)
    assert client.get(reverse("server_tasks"))["Location"] == sysadmin.url("history")


def test_who_opens_which_area(client, admin, board):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("sysadmin_home")).status_code == 403
    for area in sysadmin.AREAS:
        if not area.url_name:
            assert client.get(sysadmin.url(area.slug)).status_code == 403, area.slug
    client.force_login(board)
    assert client.get(reverse("sysadmin_home")).status_code == 403
    page = client.get(sysadmin.url("backups"))
    assert page.status_code == 200
    # Read only for the board: no Run buttons, no health figures.
    assert b'name="kind"' not in page.content
    assert b'id="health"' not in page.content
    assert client.get(sysadmin.url("health")).status_code == 403
    client.force_login(admin)
    assert client.get(reverse("sysadmin_area", args=["nope"])).status_code == 404
    assert client.get(reverse("sysadmin_area", args=["incidents"])).status_code == 404


def test_a_task_started_on_an_area_page_comes_back_there(client, admin, monkeypatch):
    from core import host_tasks

    monkeypatch.setattr(host_tasks, "agent_ok", lambda: True)
    client.force_login(admin)
    here = sysadmin.url("health")
    response = client.post(here, {"kind": "health_check"})
    assert response.status_code == 302
    assert response["Location"] == here
    assert HostTask.objects.filter(kind="health_check", requested_by=admin).exists()


def test_a_status_action_on_the_dashboard_comes_back_there(client, admin):
    client.force_login(admin)
    response = client.post(reverse("sysadmin_home"), {"action": "check_updates"})
    assert response.status_code == 302
    assert response["Location"] == reverse("sysadmin_home")


def test_the_board_cannot_start_a_task_from_an_area_page(client, board):
    client.force_login(board)
    response = client.post(sysadmin.url("backups"), {"kind": "backup"})
    assert response.status_code == 403
    assert not HostTask.objects.filter(kind="backup").exists()


def test_task_history_pages_and_filters(client, admin):
    for i in range(30):
        HostTask.objects.create(
            kind="backup" if i % 2 else "health_check",
            state=HostTask.State.SUCCEEDED if i % 3 else HostTask.State.FAILED,
        )
    client.force_login(admin)
    url = sysadmin.url("history")
    page = client.get(url)
    assert len(page.context["history_rows"]) == 25
    assert page.context["history_page"].paginator.num_pages == 2
    backups = client.get(url, {"area": "backups", "state": "failed"})
    rows = backups.context["history_rows"]
    assert rows and all(r.task.kind == "backup" and r.task.state == "failed" for r in rows)
    # Anything not on the lists is ignored, never passed to the query.
    odd = client.get(url, {"area": "<script>", "state": "x' OR 1=1"})
    assert odd.status_code == 200
    assert odd.context["history_area"] == "" and odd.context["history_state"] == ""


def _report(avail_kb):
    UpdateStatus.objects.update_or_create(
        pk=1,
        defaults={
            "agent_seen_at": timezone.now(),
            "host_resources": {
                "mem_total_kb": 4 * GB,
                "mem_available_kb": avail_kb,
                "swap_total_kb": GB,
                "swap_free_kb": GB,
                "load1": 0.5,
                "cpus": 2,
            },
        },
    )


def test_memory_is_sampled_once_an_hour_and_kept_30_days():
    assert ops_trends.record_sample() is False  # no agent report: nothing stored
    _report(3 * GB)
    now = timezone.now()
    assert ops_trends.record_sample(now) is True
    assert ops_trends.record_sample(now) is True  # the same hour: one row
    assert ServerSample.objects.count() == 1
    sample = ServerSample.objects.get()
    assert sample.mem_total_mb == 4096 and sample.mem_used_mb == 1024
    ServerSample.objects.create(
        hour=now - datetime.timedelta(days=31), mem_total_mb=1, mem_used_mb=1
    )
    ops_trends.record_sample(now)
    assert ServerSample.objects.count() == 1


def test_the_charts_draw_from_what_the_portal_keeps(client, admin):
    now = timezone.now()
    hour = now.replace(minute=0, second=0, microsecond=0)
    ErrorTally.objects.create(hour=hour - datetime.timedelta(days=2), count=4)
    HostTask.objects.create(kind="backup", state=HostTask.State.SUCCEEDED)
    HostTask.objects.create(kind="backup", state=HostTask.State.FAILED)
    for h in range(3):
        ServerSample.objects.create(
            hour=hour - datetime.timedelta(hours=h), mem_total_mb=4096, mem_used_mb=2000 + h
        )
    charts = {c["key"]: c for c in ops_trends.charts(now)}
    assert {"memory", "email", "errors", "backups", "ai"} <= set(charts)
    assert charts["errors"]["figure"].startswith("4 errors")
    assert charts["backups"]["nights"][-1]["state"] == "ok"  # a success wins the day
    assert charts["memory"]["line"]["points"]
    client.force_login(admin)
    html = client.get(reverse("sysadmin_home")).content.decode()
    for key in charts:
        assert f'data-testid="chart-{key}"' in html
    # Each drawing says what it shows in words.
    assert 'role="img" aria-label="' in html


def test_a_chart_that_fails_never_breaks_the_page(client, admin, monkeypatch):
    def broken(now=None):
        raise RuntimeError("no data")

    monkeypatch.setattr(ops_trends, "CHARTS", (broken, ops_trends.nightly_backups))
    assert [c["key"] for c in ops_trends.charts()] == ["backups"]
    client.force_login(admin)
    assert client.get(reverse("sysadmin_home")).status_code == 200


def test_a_failing_check_opens_its_area():
    assert sysadmin.check_href({"anchor": "email", "href": "#email"}) == sysadmin.url(
        "usage", "email"
    )
    assert sysadmin.check_href({"anchor": "health", "href": "#health"}) == sysadmin.url(
        "health", "health"
    )
    assert sysadmin.check_href({"anchor": "x", "href": "/finance/payments/#s"}) == (
        "/finance/payments/#s"
    )


def test_system_administration_links_open_the_page_itself(client, admin, board):
    """Links to System administration go straight to each person's page, never through the
    old Server tasks address, which only redirects (nightly walk 2026-12-20: "/ops/tasks/
    opens a page, not only a redirect" for the board, an officer and the sysadmin)."""
    from pathlib import Path

    assert sysadmin.home_url(admin) == reverse("sysadmin_home")
    assert sysadmin.home_url(board) == sysadmin.url("history")
    client.force_login(admin)
    keys = client.get(reverse("keys_connections")).content.decode()
    assert f'href="{reverse("sysadmin_home")}"' in keys
    assert 'href="/ops/tasks/"' not in keys
    client.force_login(board)
    step = client.get(reverse("setup_step", args=["server"]))
    assert step.status_code == 200
    page = step.content.decode()
    assert f'href="{sysadmin.url("history")}"' in page
    assert 'href="/ops/tasks/"' not in page
    templates = Path(__file__).resolve().parents[2] / "templates"
    stale = [
        str(p.relative_to(templates))
        for p in templates.rglob("*.html")
        if "{% url 'server_tasks' %}" in p.read_text(encoding="utf-8")
    ]
    assert not stale, f"link with {{% sysadmin_url %}} instead: {stale}"


# --- Catch-up #333 -----------------------------------------------------------------------------


def _update(**over):
    values = {
        "agent_seen_at": timezone.now(),
        "checked_at": timezone.now(),
        "state": "idle",
        "behind": 0,
        **over,
    }
    return UpdateStatus.objects.update_or_create(pk=1, defaults=values)[0]


def _tile(ctx, key):
    return next(t for t in ctx["tiles"] if t["key"] == key)


def _card(ctx, slug):
    return next(a for a in ctx["areas"] if a["area"].slug == slug)


def test_nothing_reads_green_when_the_server_reported_nothing(client, admin):
    """SIR-505: no report yet, a failed update or an old check is not "up to date"."""
    client.force_login(admin)
    UpdateStatus.objects.all().delete()
    ctx = client.get(reverse("sysadmin_home")).context
    for word, tone in (
        (_tile(ctx, "version")["hint"], _tile(ctx, "version")["tone"]),
        (_card(ctx, "updates")["word"].lower(), _card(ctx, "updates")["tone"]),
        (_card(ctx, "host")["word"].lower(), _card(ctx, "host")["tone"]),
    ):
        assert (word, tone) == ("not reported", "warning")
    _update(state="failed", message="It broke")
    ctx = client.get(reverse("sysadmin_home")).context
    assert _tile(ctx, "version")["hint"] == "needs attention"
    assert _tile(ctx, "version")["tone"] == "danger"
    _update(checked_at=timezone.now() - datetime.timedelta(days=9))
    ctx = client.get(reverse("sysadmin_home")).context
    assert _tile(ctx, "version")["tone"] == "warning"
    _update()
    ctx = client.get(reverse("sysadmin_home")).context
    assert _tile(ctx, "version")["hint"] == "up to date"
    assert _tile(ctx, "version")["tone"] == "success"


def test_the_email_tile_follows_the_daily_limit_too():
    from core import sysadmin_views

    usage = {"month": 100, "monthly_limit": 10_000, "monthly_percent": 1, "today": 95}
    for percent, tone in ((95, "warning"), (10, "success")):
        status = {"health": [], "email": {"usage": {**usage, "daily_percent": percent}}}
        tiles = sysadmin_views._tiles(status, {})
        assert _tile({"tiles": tiles}, "email")["tone"] == tone


def test_an_old_memory_reading_is_never_called_now():
    now = timezone.now()
    for hours in (30, 29):
        ServerSample.objects.create(
            hour=(now - datetime.timedelta(hours=hours)).replace(minute=0, second=0, microsecond=0),
            mem_total_mb=8000,
            mem_used_mb=2000,
        )
    chart = ops_trends.memory(now)
    assert chart["to"] != "now" and ": now" not in chart["words"]
    assert ops_trends.memory(now - datetime.timedelta(hours=28))["to"] == "now"


def test_the_updates_area_draws_each_update_button_once(client, admin):
    """SIR-503: the Version tile repeated the card's buttons, and its Install links came
    back to the dashboard instead of the Updates area."""
    _update(behind=2, latest_version="99.0.0")
    client.force_login(admin)
    page = client.get(sysadmin.url("updates").split("#")[0]).content.decode()
    review = reverse("system_update_review")
    assert page.count('value="check_updates"') == 1
    assert page.count(f'href="{review}?next=updates"') == 2  # now and tonight
    assert page.count(">Install now</a>") == 1


def test_the_disaster_recovery_item_keeps_the_checks_date_and_reason(client, admin, monkeypatch):
    """SIR-521, and SIR-520: the badge counts what the card lists."""
    from core import health, server_task_views

    real = server_task_views._do_first
    item = {
        "label": "Disaster recovery test",
        "detail": "None has passed yet.",
        "url": reverse("dr_test"),
        "link": "Open the test",
    }
    monkeypatch.setattr(server_task_views, "_do_first", lambda *a, **k: [item])
    assert callable(real)
    monkeypatch.setattr(
        health,
        "CHECKS",
        [("dr_test", "Disaster recovery test", lambda: (False, "Due since Oct 1: none passed"))],
    )
    client.force_login(admin)
    response = client.get(reverse("sysadmin_home"))
    page = response.content.decode()
    assert "Due since Oct 1: none passed" in page and "None has passed yet." not in page
    card = page.split('data-testid="needs-action"', 1)[1].split("</section>", 1)[0]
    listed = card.count('class="todo-icon') + card.count('class="alert ')
    assert response.context["needs_count"] >= listed >= 1
