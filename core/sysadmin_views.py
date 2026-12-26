"""System administration (D-SYSADMIN, owner 2026-12-18): the dashboard and
its area pages. See ``core/sysadmin.py`` for what lives where.

The pages only arrange what System status and Server tasks computed; every
button posts to the page it is on, which hands the request to the view that
always handled it (``system_status`` for the status actions, ``server_tasks``
for a server task) with that view's own permission checks, and sends the
person back to the page they were on.
"""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.template.loader import render_to_string
from django.urls import reverse

from core import ops_trends, policy, restart_window, sysadmin

HISTORY_PAGE = 25


def _status_context(request, only=None) -> dict:
    from core.views import status_context

    return status_context(request, only=only)


def _tasks_context(request) -> dict:
    from core.server_task_views import tasks_context

    return tasks_context(request)


def _dispatch_post(request, here: str):
    """Hand a button's POST to the view that owns it and come back ``here``
    when that view would have returned to System status or Server tasks."""
    from core.server_task_views import server_tasks
    from core.views import system_status

    response = server_tasks(request) if "kind" in request.POST else system_status(request)
    if isinstance(response, HttpResponseRedirect):
        location = response["Location"]
        for old in (reverse("system_status"), reverse("server_tasks")):
            if location == old or location.startswith(old + "#"):
                response["Location"] = here + location[len(old) :]
                break
    return response


@login_required
def sysadmin_home(request):
    """The dashboard: what needs action, then the figures, the graphs, the
    areas and the newest tasks. Sysadmins (health is theirs, D9)."""
    policy.require(request.user, "system.view_status")
    here = reverse("sysadmin_home")
    if request.method == "POST":
        return _dispatch_post(request, here)
    status = _status_context(request)
    tasks = _tasks_context(request)
    ctx = _merge(status, tasks)
    # The notices System status drew above its checks (repair, tunnel
    # orphans, the recovery kit, a needed restart, open incidents...): the
    # Needs action card holds them, so it shows whenever one would draw.
    if ctx.get("waiting"):
        # "Waiting for a decision" lists them on this card already (SIR-502).
        ctx["ops_waiting"] = []
    alerts = render_to_string("core/ops/_status_alerts.html", ctx, request=request).strip()
    # Server tasks' own "Do these first" (backups, the disaster recovery
    # test) and System status's failing checks, each opening its area.
    failing = [dict(d, href=sysadmin.check_href(d)) for d in status["do_first"]]
    if any(d.get("url") == "#backups" for d in tasks["do_first"]):
        # Server tasks' "Backups need attention" already says it, with its fix.
        failing = [d for d in failing if d.get("key") != "backups"]
    dr = None
    if any(d.get("url") == reverse("dr_test") for d in tasks["do_first"]):
        # Server tasks' own "Disaster recovery test" item says it once.
        # With the health check's own words: the date it was due and why (#333 SIR-521).
        dr = next((d for d in failing if d.get("key") == "dr_test"), None)
        failing = [d for d in failing if d.get("key") != "dr_test"]
    task_first = [
        dict(
            d,
            url=sysadmin.url("backups", d["url"][1:]) if d["url"].startswith("#") else d["url"],
        )
        for d in tasks["do_first"]
    ]
    if dr:
        for d in task_first:
            if d["url"] == reverse("dr_test"):
                d["detail"] = dr["detail"]
    key_changes = (status.get("key_changes") or {}).get("open") or []
    ctx.update(
        {
            "failing": failing,
            "task_first": task_first,
            # Everything on the card (#333 SIR-520).
            "needs_count": len(failing)
            + len(task_first)
            + alerts.count('class="alert ')
            + len(tasks.get("waiting") or [])
            + len(key_changes),
            "needs_action": bool(
                failing
                or task_first
                or alerts
                or tasks.get("waiting")
                or tasks.get("agent_warning")
                or key_changes
            ),
            "tiles": _tiles(status, tasks),
            "charts": ops_trends.charts(),
            "areas": _area_cards(request.user, status, tasks),
            "recent": tasks["history"][:5],
            "checks_total": len(status["health"]),
            "checks_failing": sum(1 for r in status["health"] if not r.ok),
        }
    )
    return render(request, "core/ops/home.html", ctx)


def _merge(status: dict, tasks: dict) -> dict:
    """One context for the shared partials. Both pages named some things
    alike: System status's ``update`` (the agent's state and host security)
    and ``do_first`` (failing checks) keep their names; Server tasks' are
    ``task_update`` and ``task_do_first``."""
    ctx = {**tasks, **status}
    # A failing check opens its area at the section that explains it.
    ctx["do_first"] = [dict(d, href=sysadmin.check_href(d)) for d in status.get("do_first", [])]
    ctx["task_update"] = tasks["update"]
    ctx["task_do_first"] = tasks["do_first"]
    if "update" not in status:
        ctx["update"] = None
    return ctx


@login_required
def sysadmin_area(request, slug: str):
    area = sysadmin.BY_SLUG.get(slug)
    if area is None or area.url_name:
        raise Http404
    policy.require(request.user, area.permission)
    here = reverse("sysadmin_area", args=[slug])
    if request.method == "POST":
        return _dispatch_post(request, here)
    can_status = policy.can(request.user, "system.view_status")
    # Only what this area shows (catch-up #349); an area missing from the
    # map would gather everything, never show less.
    status = _status_context(request, only=sysadmin.AREA_STATUS.get(slug)) if can_status else {}
    tasks = _tasks_context(request)
    ctx = _merge(status, tasks)
    offered = tasks["tasks"]
    ctx.update(
        {
            "area": area,
            "can_status": can_status,
            "area_tasks": sysadmin.tasks_for(area, offered),
            "area_history": _area_history(area, tasks["history"]),
            "other_areas": [
                {"title": a.title, "href": sysadmin.url(a.slug)}
                for a in sysadmin.visible(request.user)
                if a.slug != slug
            ],
            "current_here": (
                tasks["current"]
                if tasks["current"] and str(tasks["current"].task.kind) in area.kinds
                else None
            ),
        }
    )
    if slug == "history":
        ctx.update(_history_page(request))
    if slug == "updates" and can_status:
        from core import updates_panel

        ctx["tunnel"] = _tunnel()
        ctx["server_updates"] = updates_panel.panel()
        ctx["run_words"] = updates_panel.RUN_WORDS
    if slug == "files" and can_status:
        ctx["charts"] = [c for c in ops_trends.charts() if c["area"] == "files"]
    elif slug in ("usage", "errors", "backups") and can_status:
        ctx["charts"] = [c for c in ops_trends.charts() if c["area"] == slug]
    return render(request, "core/ops/area.html", ctx)


def _tunnel() -> dict | None:
    """The Tunnel connector card (D-TUNNEL-GUARD)."""
    from core import tunnel_status

    info = tunnel_status.summary()
    if info is None:
        return None
    return {**info, "problem": tunnel_status.problem(info), "pill": tunnel_status.pill(info)}


def _area_history(area: sysadmin.Area, history) -> list:
    if not area.kinds:
        return []
    return [row for row in history if str(row.task.kind) in area.kinds][:10]


def _history_page(request) -> dict:
    """Task history: 25 a page, filtered by area and state (plain choices,
    checked against the lists; anything else is ignored)."""
    from core.models import HostTask
    from core.server_task_views import HistoryRow

    rows = HostTask.objects.select_related("requested_by").order_by("-requested_at", "-pk")
    area_key = request.GET.get("area") or ""
    area = sysadmin.BY_SLUG.get(area_key)
    if area and area.kinds:
        rows = rows.filter(kind__in=area.kinds)
    else:
        area_key = ""
    state = request.GET.get("state") or ""
    if state in HostTask.State.values:
        rows = rows.filter(state=state)
    else:
        state = ""
    page = Paginator(rows, HISTORY_PAGE).get_page(request.GET.get("page"))
    return {
        "history_rows": [HistoryRow(t) for t in page.object_list],
        "history_page": page,
        "history_area": area_key,
        "history_state": state,
        "history_areas": [a for a in sysadmin.AREAS if a.kinds],
        "history_states": HostTask.State.choices,
    }


def _tiles(status: dict, tasks: dict) -> list[dict]:
    health = status["health"]
    failing = sum(1 for r in health if not r.ok)
    backups = tasks.get("backups") or {}
    update = tasks.get("update") or {}
    resources = status.get("resources")
    growth = status.get("growth") or {}
    email = (status.get("email") or {}).get("usage") if status.get("email") else None
    env = status.get("environment") or {}
    security = status.get("security") or {}
    latest = growth.get("latest") if growth else None
    disk_free = None
    if latest is not None and latest.disk_total_bytes and latest.disk_free_bytes is not None:
        disk_free = round(latest.disk_free_bytes * 100 / latest.disk_total_bytes)
    tiles = [
        {
            "key": "health",
            "label": "Health",
            "value": f"{len(health) - failing} of {len(health)}",
            "hint": "checks passing" if not failing else f"{failing} failing",
            "tone": "danger" if failing else "success",
            "href": sysadmin.url("health"),
        },
        {
            "key": "backups",
            "label": "Backups",
            "value": "OK" if backups.get("ok") else "Needs attention",
            "hint": _short(backups.get("detail", "")),
            "tone": "success" if backups.get("ok") else "danger",
            "href": sysadmin.url("backups"),
        },
        {
            "key": "version",
            "label": "Version",
            "value": update.get("running") or status.get("version", ""),
            # The Portal update card's own pill: a failed update or an old check is
            # never "up to date" (#333 SIR-505).
            "hint": _update_word(update).lower(),
            "tone": update.get("tone", "warning"),
            "href": sysadmin.url("updates"),
        },
        {
            "key": "server",
            "label": "Server",
            "value": f"{disk_free}% disk free" if disk_free is not None else "—",
            "hint": (
                f"{resources['used_gb']} of {resources['total_gb']} GB memory"
                if resources
                else "memory not reported"
            ),
            "tone": (
                "danger"
                if (disk_free is not None and disk_free < 10)
                or (resources and resources["available_percent"] < 10)
                else "success"
            ),
            "href": sysadmin.url("files"),
        },
        {
            "key": "email",
            "label": "Email",
            "value": (
                f"{email['month']:,} / {email['monthly_limit']:,}"
                if email and email.get("monthly_limit")
                else (f"{email['month']:,}" if email else "—")
            ),
            "hint": f"this month · {email['today']:,} today" if email else "no counter",
            "tone": (
                "warning"
                if email
                and max(email.get("monthly_percent") or 0, email.get("daily_percent") or 0) >= 80
                else "success"
            ),
            "href": sysadmin.url("usage"),
        },
        {
            "key": "site",
            "label": "This site",
            "value": env.get("label", ""),
            "hint": (
                "setup mode on"
                if (security.get("setup_mode") or {}).get("on")
                else f"security level {security.get('label', '')}".strip()
            ),
            "tone": "warning" if env.get("test") or env.get("dev") else "success",
            "href": sysadmin.url("testing"),
        },
    ]
    return tiles


def _update_word(update: dict) -> str:
    if not update:
        return "Not reported"
    return "Up to date" if update["pill"] == "OK" else update["pill"]


def _short(text: str, limit: int = 60) -> str:
    text = (text or "").split(":")[0] if len(text or "") > limit else (text or "")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _area_cards(user, status: dict, tasks: dict) -> list[dict]:
    """Each area the login may open, with a short status word."""
    health = status["health"]
    by_area: dict[str, int] = {}
    for d in status["do_first"]:
        slug = sysadmin.SECTION_AREA.get(d.get("anchor") or "health", "health")
        by_area[slug] = by_area.get(slug, 0) + 1
    backups = tasks.get("backups") or {}
    update = tasks.get("update") or {}
    host = status.get("update") or {}
    incidents = status.get("incidents") or []
    words = {
        "health": (
            f"{sum(1 for r in health if r.ok)} passing",
            "danger" if by_area.get("health") else "success",
        ),
        "backups": (
            "OK" if backups.get("ok") and not tasks["do_first"] else "Needs attention",
            "success" if backups.get("ok") and not tasks["do_first"] else "warning",
        ),
        "updates": (
            "Needs attention" if by_area.get("updates") else _update_word(update),
            "danger" if by_area.get("updates") else update.get("tone", "warning"),
        ),
        "host": (
            ("Needs attention", "warning")
            if host.get("host_problem")
            else ("All on", "success")
            if host.get("host") and not host.get("host_waiting") and host.get("agent_ok")
            else ("Not reported", "warning")
        ),
        "incidents": (
            f"{len(incidents)} open" if incidents else "None open",
            "warning" if incidents else "success",
        ),
        "history": (f"{len(tasks['history'])} recent", "neutral"),
        "jobs": (
            ("Restart needed", "warning")
            if restart_window.needed()
            else (f"Window {restart_window.current().words}", "neutral")
        ),
    }
    if policy.can(user, "system.helper_insights"):
        from community import assistant_insights

        words["helper"] = assistant_insights.card_word()
    if policy.can(user, "system.signin_insights"):
        from accounts import signin_insights

        words["signins"] = signin_insights.card_word()
    if policy.can(user, "system.service_costs"):
        from core import service_costs

        words["costs"] = service_costs.card_word()
    out = []
    for area in sysadmin.visible(user):
        word, tone = words.get(
            area.slug,
            ("Needs attention", "danger") if by_area.get(area.slug) else ("OK", "success"),
        )
        out.append(
            {
                "area": area,
                "href": sysadmin.url(area.slug),
                "word": word,
                "tone": tone,
                "problems": by_area.get(area.slug, 0),
            }
        )
    return out
