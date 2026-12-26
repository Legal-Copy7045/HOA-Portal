"""The page "Set up the rest together" (D-SIMPLER): every automation that spends money
or writes to owners, proposed, approved and covered by a resolution once."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from core import policy
from operations import standing
from operations import standing_together as together
from operations.models import ExpenseCategory
from operations.standing import StandingError
from operations.standing_views import _fields, _numbers, _pk


def _offer(o: together.Offer, categories) -> dict:
    fields = _fields(o.spec, None)
    for f in fields:
        value = o.limits.get(f["limit"].key)
        if value is not None:
            f["value"] = f"{value / 100:.2f}" if f["limit"].unit == "cents" else str(value)
    ready = not o.not_ready and (bool(categories) or not o.spec.expense_line)
    return {"offer": o, "fields": fields, "ready": ready}


def _chosen(post) -> list[dict]:
    """The ticked lines, as ``standing.propose`` takes them."""
    out = []
    for o in together.offers():
        if o.key not in post.getlist("choose"):
            continue
        mine = {x.key: post.get(f"{o.key}-{x.key}", "") for x in o.spec.limits}
        out.append(
            {
                "kind": o.spec.kind,
                "vendor": o.vendor,
                "category_id": _pk(post.get(f"{o.key}-category", "")),
                "limits": _numbers(o.spec, mine),
            }
        )
    if len(out) != len(set(post.getlist("choose"))):
        raise StandingError("The list has changed. Look at it again.")
    return out


def _change(request) -> str:
    post, action = request.POST, request.POST.get("action", "")
    who = {"actor": request.user, "request": request, "note": post.get("note", "")}
    if action == "propose":
        rows = together.propose(_chosen(post), **who)
        if all(standing.still(r.pk) for r in rows):
            return "Saved. They are on."
        return "Proposed. They count once another board member approves them here."
    if action == "approve":
        rows = together.approve([_pk(i) for i in post.getlist("approval")], **who)
        return f"Approved. {len(rows)} on." if len(rows) != 1 else "Approved. It is on."
    if action == "cite":
        together.cite_all([_pk(i) for i in post.getlist("approval")], who.pop("note"), **who)
        return "Resolution added."
    raise StandingError("Choose one of the buttons on this page.")


@login_required
def automations_together(request):
    policy.require(request.user, standing.PERMISSION)
    if request.method == "POST":
        try:
            messages.success(request, _change(request))
        except StandingError as exc:
            messages.error(request, str(exc))
        return redirect("automations_together")
    mine, others = together.waiting(request.user)
    uncovered = together.without_resolution()
    categories = list(ExpenseCategory.objects.filter(active=True))
    offers = [_offer(o, categories) for o in together.offers()]
    return render(
        request,
        "operations/automations_together.html",
        {
            "mine": mine,
            "others": others,
            "uncovered": uncovered,
            "words": together.resolution_words([*mine, *others, *uncovered])
            if mine or others or uncovered
            else "",
            "ready": [o for o in offers if o["ready"]],
            "later": [o for o in offers if not o["ready"]],
            "categories": categories,
        },
    )
