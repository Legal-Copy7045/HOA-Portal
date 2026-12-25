"""Outside service costs (D-SERVICE-COSTS, owner 2026-12-22): the page, its typed prices and
Read the bills now. Board and sysadmin (``system.service_costs``). The invoices entered from the
real bills are the board's (D-SERVICE-INVOICES, ``operations.service_invoices``)."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_cache_control

from audit.services import record_event
from core import ai, policy, service_bills
from core import service_costs as costs
from core.money import parse_cents


def _first_months() -> list[datetime.date]:
    """The months a typed price may start in: a year back to next month."""
    now = costs.first_of(timezone.localdate())
    return [costs.add_months(now, n) for n in range(1, -12, -1)]


def _add(request) -> None:
    try:
        cents = parse_cents(request.POST.get("amount", ""))
    except ValueError as exc:
        raise costs.CostError("Enter the price, such as 12.50.") from exc
    try:
        first = datetime.date.fromisoformat(f"{request.POST.get('first_month', '')}-01")
    except ValueError as exc:
        raise costs.CostError("Choose the first month.") from exc
    if first not in _first_months():
        raise costs.CostError("Choose the first month from the list.")
    price = costs.add_price(
        name=request.POST.get("name", ""),
        amount_cents=cents,
        per=request.POST.get("per", ""),
        first_month=first,
        actor=request.user,
        request=request,
    )
    messages.success(request, f"{price.name} is added.")


def _end(request, *, mistake: bool) -> None:
    pk = request.POST.get("price", "")
    if not (pk.isascii() and pk.isdigit() and len(pk) < 12):
        raise costs.CostError("That price is no longer on the list.")
    price = costs.end_price(int(pk), mistake=mistake, actor=request.user, request=request)
    messages.success(
        request,
        f"{price.name} is removed from every month."
        if mistake
        else f"{price.name} stops after {price.last_month:%B %Y}.",
    )


def _read_now(request) -> None:
    from procrastinate.exceptions import AlreadyEnqueued

    from core.tasks import read_service_bills

    if not service_bills.wanted():
        messages.info(request, "No service with a bill to read is connected yet.")
        return
    queued = True
    try:
        with transaction.atomic():
            read_service_bills.defer(timestamp=int(timezone.now().timestamp()))
    except AlreadyEnqueued:
        queued = False
    record_event(
        "core.service_bills_requested",
        actor=request.user,
        request=request,
        metadata={"queued": queued},
    )
    if not queued:
        messages.info(request, "The bills are already being read. Open this page again shortly.")
        return
    until = service_bills.wait_until("amazon", timezone.now())
    later = ""
    if until and "amazon" in service_bills.wanted():
        at = timezone.localtime(until)
        later = (
            f" Amazon charges for each read, so its bill can be read again after "
            f"{at:%B} {at.day}, {at:%I:%M %p}."
        ).replace(", 0", ", ")
    messages.success(request, "Reading the bills now. Open this page again in a minute." + later)


def _pk(value: str | None) -> int | None:
    value = value or ""
    return int(value) if value.isascii() and value.isdigit() and len(value) < 12 else None


def _invoices(request, action: str) -> None:
    """D-SERVICE-INVOICES: the board's choice for a service, or its answer on a
    held bill."""
    from operations import service_invoices as si

    service = request.POST.get("service", "")
    if action == "invoice-rule":
        rule = si.set_rule(
            service,
            vendor_id=_pk(request.POST.get("vendor")),
            add_vendor=request.POST.get("vendor") == "new",
            category_id=_pk(request.POST.get("category")),
            actor=request.user,
            request=request,
        )
        if si.waiting_for_approval(rule.vendor):
            messages.success(
                request,
                f"{rule.vendor.name} waits for the board's approval as a vendor. Its "
                f"bills are entered after that, from {rule.first_month:%B %Y} on.",
            )
            return
        messages.success(
            request,
            f"{si.VENDORS[service]}'s monthly bills are entered on {rule.category} from "
            f"{rule.first_month:%B %Y} on, for the board to approve.",
        )
    elif action == "invoice-stop":
        si.stop_rule(service, actor=request.user, request=request)
        messages.success(request, f"{si.VENDORS[service]}'s bills are no longer entered.")
    else:
        same = action == "held-same"
        row = si.decide(
            _pk(request.POST.get("bill")),
            same_as=request.POST.get("match", "") if same else None,
            cents=_pk(request.POST.get("cents")),
            actor=request.user,
            request=request,
        )
        messages.success(
            request,
            "Nothing more is entered for that bill."
            if same or row.invoice is None
            else f"Invoice {row.invoice.number} is entered. Another board member approves it.",
        )


def _dollars(value: str) -> int:
    from operations.service_topups import TopUpError

    try:
        return parse_cents(value or "")
    except ValueError as exc:
        raise TopUpError("Enter each limit in dollars, such as 50.") from exc


def _topups(request, action: str) -> None:
    """D-SERVICE-TOPUPS: how a service is paid, its top-up rule and the bank
    lines waiting for an answer."""
    from operations import service_topups as topups

    who = {"actor": request.user, "request": request}
    post = request.POST
    if action == "paid-how":
        try:
            first = datetime.date.fromisoformat(f"{post.get('first_month', '')}-01")
        except ValueError:
            first = None
        row = topups.choose(post.get("service", ""), post.get("how", ""), first_month=first, **who)
        name = topups.SERVICES[row.service]
        messages.success(request, f"{name}: {row.get_how_display().lower()}.")
        left = topups.open_invoices(row.service) if row.how != topups.PaidHow.AFTER else []
        if left:
            messages.warning(
                request,
                f"{name} still has unpaid invoices the portal entered. Reject or void those the "
                "association doesn't owe: they are listed under How each service is paid.",
            )
    elif action == "topup-rule":
        rule = topups.propose(
            post.get("service", ""),
            contains=post.get("contains", ""),
            category_id=_pk(post.get("category")),
            limit_cents=_dollars(post.get("limit")),
            month_limit_cents=_dollars(post.get("month_limit")),
            **who,
        )
        messages.success(
            request,
            "The rule is approved. Its top-ups are booked by themselves."
            if topups.state(rule).status == "approved"
            else "Saved. Another board member approves the rule and its limits.",
        )
    elif action == "topup-approve":
        topups.approve(_pk(post.get("rule")), **who)
        messages.success(request, "The rule is approved. Its top-ups are booked by themselves.")
    elif action == "topup-stop":
        topups.stop(_pk(post.get("rule")), **who)
        messages.success(request, "The rule is stopped.")
    else:
        done = topups.confirm(_pk(post.get("line")), note=post.get("note", ""), **who)
        messages.success(
            request, "The refund is booked." if done.refund else "The top-up is booked."
        )


TOPUP_ACTIONS = (
    "paid-how",
    "topup-rule",
    "topup-approve",
    "topup-stop",
    "topup-confirm",
)


@login_required
def service_costs(request):
    from operations import service_invoices, service_topups
    from operations.service_invoices import ServiceInvoiceError

    policy.require(request.user, costs.PERMISSION)
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "add":
                _add(request)
            elif action in ("stop", "remove"):
                _end(request, mistake=action == "remove")
            elif action == "read":
                _read_now(request)
            elif action in ("invoice-rule", "invoice-stop", "held-same", "held-enter"):
                _invoices(request, action)
            elif action in TOPUP_ACTIONS:
                _topups(request, action)
            elif action in ("paid", "not_paid"):
                shown = request.POST.get("key", "")
                ai.say_paid(action == "paid", shown=shown, actor=request.user, request=request)
                messages.success(request, "Saved for the Gemini key in use.")
        except (
            costs.CostError,
            ServiceInvoiceError,
            service_topups.TopUpError,
            ai.AIError,
        ) as exc:
            messages.error(request, str(exc))
        return redirect(reverse("service_costs"))
    data = costs.page()
    data.update(service_invoices.page(request.user))
    data.update(service_topups.page(request.user))
    data["entered_services"] = service_invoices.working()
    data["first_months"] = _first_months()
    data["ai_key"], data["ai_paid"] = bool(ai.api_key()), ai.paid_key()
    data["ai_said_free"] = ai.plan_said() is False
    data["ai_mark"] = ai.key_mark()
    data["can_say_paid"] = policy.can(request.user, "community.manage_rules")
    data["can_keys"] = policy.can(request.user, "system.manage_keys")
    data["from_admin"] = policy.can(request.user, "system.view_status")
    data["can_bill"] = policy.can(request.user, "mail.print") and policy.can(
        request.user, "invoice.enter"
    )
    response = render(request, "core/ops/service_costs.html", data)
    patch_cache_control(response, private=True, no_store=True)
    return response
