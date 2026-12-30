"""Automations (D-AUTOMATIONS, owner 2026-12-24): one page with everything the
portal does by itself, each with its switch, its limits and tolerance, and what it
did lately. Made from ``operations.standing_specs``; the board only. Every board member
sees it and turns one off; proposing one is ``standing.PERMISSION``."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.module_loading import import_string

from core import approval_rules, features, policy
from core.money import parse_cents
from operations import standing, standing_runs, standing_start, standing_together
from operations.models import ExpenseCategory, Vendor
from operations.standing import SPECS, Limit, Spec, StandingError, State


def _number(limit: Limit, raw: str) -> int | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    if limit.unit == "cents":
        try:
            return parse_cents(raw)
        except ValueError as exc:
            raise StandingError(f"{limit.label}: enter dollars, such as 250 or 250.00.") from exc
    raw = raw.removesuffix("%").strip()
    if not (raw.isascii() and raw.isdigit() and len(raw) < 9):
        raise StandingError(f"{limit.label}: enter a whole number.")
    return int(raw)


def _numbers(spec: Spec, post) -> dict:
    found = {x.key: _number(x, post.get(x.key, "")) for x in spec.limits}
    return {k: v for k, v in found.items() if v is not None}


def _pk(raw: str) -> int:
    return int(raw) if raw and raw.isascii() and raw.isdigit() and len(raw) < 12 else 0


def _change(request) -> tuple[str, str]:
    """(what to say, the automation's kind) after one button."""
    post, action = request.POST, request.POST.get("action", "")
    who = {"actor": request.user, "request": request}
    if action == "propose":
        spec = SPECS.get(post.get("kind", ""))
        if spec is None:
            raise StandingError("Choose the automation from the list.")
        vendor = None
        if spec.per_vendor:
            vendor = Vendor.objects.filter(pk=_pk(post.get("vendor", "")), active=True).first()
        row = standing.propose(
            spec.kind,
            limits=_numbers(spec, post),
            category_id=_pk(post.get("category", "")),
            vendor=vendor,
            **who,
        )
        if standing.state(row).status == standing.IN_FORCE:
            return "Saved. It is on.", spec.kind
        if approval_rules.starter_could_finish(
            spec.rule, request.user, started_at=row.proposed_at
        ):  # the only board member, or setup mode
            return "Proposed. It counts once it is approved: you can press Approve here.", spec.kind
        return "Proposed. It counts once another board member approves it.", spec.kind
    pk = _pk(post.get("approval", ""))
    if action == "approve":
        return "Approved. It is on.", standing.approve(pk, **who).kind
    if action == "stop":
        was = standing.stop(pk, seen=post.get("seen", ""), **who)
        return ("Declined." if was == standing.WAITING else "Turned off."), ""
    if action == "tolerance":
        row = standing._get(pk)
        values = _numbers(SPECS[row.kind], post)
        standing.set_tolerances(pk, values, **who)
        return "Tolerance saved. The board is told by email.", row.kind
    if action == "cite":
        row = standing.cite(pk, note=post.get("note", ""), **who)
        return "Resolution added.", row.kind
    raise StandingError("Choose one of the buttons on this page.")


def _fields(spec: Spec, st: State | None, *, only_tolerance: bool = False) -> list[dict]:
    """The form's number boxes, filled in with what counts now."""
    out = []
    for x in spec.limits:
        if only_tolerance and not (x.tolerance and x.key in st.approval.limits):
            continue
        most = st.approval.limits.get(x.key) if st is not None else x.default
        value = st.limits.get(x.key) if only_tolerance else most
        out.append(
            {
                "limit": x,
                "value": ""
                if value is None
                else f"{value / 100:.2f}"
                if x.unit == "cents"
                else str(value),
                "most": x.words(most) if only_tolerance else "",
                "unit": {"cents": "in dollars", "percent": "%"}.get(x.unit, x.unit),
            }
        )
    return out


def _one(st: State, user) -> dict:
    """One approval in force, as the page shows it."""
    return {
        "state": st,
        "key": str(st.approval.pk),
        "fields": _fields(st.spec, st),
        "tolerances": _fields(st.spec, st, only_tolerance=True)
        if standing.may_set_tolerances(st, user)
        else [],
        # One that spares an approver, with nobody on the board behind it yet.
        "unapproved": st.from_start and st.spec.rule == standing.ONE_APPROVER_RULE,
    }


def _entry(spec: Spec, states: list[State], user, runs: dict) -> dict:
    mine = [s for s in states if s.approval.kind == spec.kind]
    if standing_start.held(spec):  # those it started end with the next run
        mine = [s for s in mine if not s.from_start]
    on = [_one(s, user) for s in mine if s.status == standing.IN_FORCE]
    recent = import_string(spec.recent)() if spec.recent and on else []
    return {
        "spec": spec,
        "on": on,
        "last": standing_runs.words(spec, recent, runs) if on else "",
        "waiting": [s for s in mine if s.status == standing.WAITING],
        "fields": _fields(spec, None),
        "not_ready": import_string(spec.not_ready)() if spec.not_ready else "",
        "waits": not on and standing_start.waits(spec),
        "recent": recent,
    }


# What else runs by itself, each with its own switch elsewhere: (title, community
# setting or a function telling whether it is on, page, anchor, feature).
ELSEWHERE = (
    (
        "Approve the first bill of each period under an approved contract",
        "operations.standing_views.contracts_on",
        "contracts",
        "",
        "",
    ),
    (
        "Book outside services' top-ups",
        "operations.standing_views.topups_on",
        "service_costs",
        "",
        "",
    ),
    (
        "Match recorded payments and deposits to bank lines",
        "books.auto_match",
        "community_settings",
        "rule-books.auto_match",
        "bank_feeds",
    ),
    (
        "Post the assessments",
        "dues.auto_post",
        "community_settings",
        "rule-dues.auto_post",
        "",
    ),
    (
        "Email the welcome letter to a new owner who has a login",
        "welcome.after_sale",
        "community_settings",
        "rule-welcome.after_sale",
        "",
    ),
)


def contracts_on() -> bool:
    from operations.models import Contract

    return Contract.objects.filter(state="active").exists()


def topups_on() -> bool:
    from operations import service_topups

    return bool(service_topups.in_force())


def _elsewhere() -> list[dict]:
    from community.rules import REGISTRY, rule

    out = []
    for title, source, page, anchor, feature in ELSEWHERE:
        if feature and not features.enabled(feature):
            continue
        on = bool(rule(source)) if source in REGISTRY else import_string(source)()
        out.append(
            {"title": title, "on": on, "url": reverse(page) + (f"#{anchor}" if anchor else "")}
        )
    return out


@login_required
def automations(request):
    policy.require(request.user, standing.STOP_PERMISSION)
    if request.method == "POST":
        kind = ""
        try:
            said, kind = _change(request)
        except StandingError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, said)
        return redirect(reverse("automations") + (f"#{kind}" if kind else ""))
    states = standing.states()
    runs = standing_runs.last_runs()
    entries = [_entry(spec, states, request.user, runs) for spec in SPECS.values()]
    return render(
        request,
        "operations/automations.html",
        {
            "waiting": [
                {"state": s, "may": standing.decidable(s, request.user)}
                for s in states
                if s.status == standing.WAITING
            ],
            "entries": entries,
            "month_mail": standing_runs.month_mail({e["spec"].kind for e in entries if e["on"]}),
            "together": standing_together.open_work(),
            "elsewhere": _elsewhere(),
            "may_propose": policy.can(request.user, standing.PERMISSION),
            "vendors": Vendor.objects.filter(active=True).order_by("name"),
            "categories": ExpenseCategory.objects.filter(active=True),
        },
    )
