"""Decisions waiting for you (D134): the one page for every decision that
waits on a board member (``core/decisions.py``).

Choose Approve, Object / Decline / Cancel (with a reason where the step
takes one) or Skip for each batch item and press Check my decisions; the
check page shows only the summary and the one button that records them. Each
choice is recorded as its own decision through its own service. No fresh
second-factor check for the list (D168); only when a sensitive kind is
chosen (granting sysadmin or a board seat, lowering a security setting)
is the person asked to confirm it's you (``core/fresh_mfa.py``: a passkey,
else the authenticator app, within the security level's window). Sign-in resets keep
their own button (a one-time code shown to that approver); key changes,
shorter recovery waits and older written consents open their own page.
``?kind=`` filters to one kind or group (the old list pages send their
bookmarks here).
"""

from __future__ import annotations

import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from core import batch_decisions, decisions, fresh_mfa

SESSION_BATCH = "decisions_batch"
# Which reviewed list a press of Record my decisions is for (#537): the list may
# have been replaced since, by a review in another tab.
LIST_FIELD = "reviewed_list"


def _keep(request, decisions_, list_id: str) -> None:
    request.session[SESSION_BATCH] = {
        "id": list_id,
        "rows": [[d.kind, d.target_id, d.choice, d.note, d.seen] for d in decisions_],
    }


def _kept(request) -> tuple[str, list]:
    """The list waiting to be recorded: (its id, its rows), or ("", [])."""
    kept = request.session.get(SESSION_BATCH)
    if not isinstance(kept, dict) or not kept.get("id"):
        return "", []
    return kept["id"], kept.get("rows") or []


def _consents(user, kinds) -> list:
    from governance import agenda

    if kinds is not None and "board_consent" not in kinds:
        return []
    return [
        {
            "decision": d,
            "item": d.item,
            "documents": agenda.item_documents(d.item, user),
            "tally": agenda.tally(d),
        }
        for d in agenda.awaiting_signature(user)
    ]


def _chosen(request, consents, others) -> list:
    out = []
    for row in others:
        if not row["batch"]:
            continue
        choice = request.POST.get(f"choice_{row['key']}", "skip")
        allowed = ("approve", "object", "skip") if row["can_object"] else ("approve", "skip")
        if choice not in allowed:
            raise batch_decisions.BatchError("Choose approve, object or skip for each item.")
        out.append(
            batch_decisions.Decision(
                row["kind"],
                row["target_id"],
                choice,
                request.POST.get(f"note_{row['key']}", "")[:500],
                request.POST.get(f"seen_{row['key']}", "")[:40],
            )
        )
    for row in consents:
        pk = row["decision"].pk
        choice = request.POST.get(f"choice_{pk}", "skip")
        if choice not in ("approve", "object", "skip"):
            raise batch_decisions.BatchError("Choose approve, object or skip for each item.")
        out.append(
            batch_decisions.Decision(
                "board_consent", pk, choice, request.POST.get(f"note_{pk}", "")[:500]
            )
        )
    return batch_decisions.clean(out)


def _choose_again(request, consents, others) -> None:
    """ "Change my choices": the list opens on what was chosen, not on Skip."""
    _list_id, stored = _kept(request)
    chosen = {(row[0], row[1]): (row[2], row[3]) for row in stored}
    for row in others:
        row["chosen"], row["chosen_note"] = chosen.get((row["kind"], row["target_id"]), ("", ""))
    for row in consents:
        row["chosen"], row["chosen_note"] = chosen.get(
            ("board_consent", row["decision"].pk), ("", "")
        )


def _here(filter_key: str, review: bool = False, change: bool = False) -> str:
    url = reverse("decisions")
    params = []
    if filter_key:
        params.append(f"kind={filter_key}")
    if review:
        params.append("review=1")
    if change:
        params.append("change=1")
    return url + ("?" + "&".join(params) if params else "")


@login_required
def decisions_page(request):
    from governance.agenda_views import _ask_to_confirm, confirm_with

    user = request.user
    if not decisions.may_open(user):
        raise PermissionDenied("decisions")
    filter_key = request.GET.get("kind", "")
    kinds = decisions.kinds_for(filter_key)
    if kinds is None:
        filter_key = ""
    from core import my_items

    items = my_items.items_for_request(request)
    everything = decisions.waiting(user, items=items)
    consents = _consents(user, kinds)
    others = [r for r in everything if kinds is None or r["kind"] in kinds]
    recused = [r for r in decisions.recused(user) if kinds is None or r["kind"] in kinds]
    mine = decisions.own_proposals(user) if kinds is None or "mfa_reset" in kinds else []
    pending = pending_summary = None
    list_id = ""
    pending_sensitive = False
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "review":
            try:
                chosen = _chosen(request, consents, others)
                if not chosen:
                    raise batch_decisions.BatchError(
                        "Choose at least one decision (nothing is approved by default)."
                    )
            except batch_decisions.BatchError as exc:
                messages.error(request, str(exc))
            else:
                _keep(request, chosen, secrets.token_hex(8))
                return redirect(_here(filter_key, review=True))
        elif action == "confirm":
            list_id, stored = _kept(request)
            if not stored:
                messages.error(request, "Choose your decisions first.")
                return redirect(_here(filter_key))
            if request.POST.get(LIST_FIELD, "") != list_id:
                messages.error(
                    request,
                    "Nothing was recorded: you have chosen other decisions since then. "
                    "Check this list and record it.",
                )
                return redirect(_here(filter_key, review=True))
            chosen = [batch_decisions.Decision(*row) for row in stored]
            # D168: only a list with a sensitive kind in it (granting
            # sysadmin or a seat, lowering a security setting) asks again.
            if batch_decisions.needs_sensitive(chosen) and not fresh_mfa.is_fresh(request):
                return _ask_to_confirm(request, _here(filter_key, review=True))
            try:
                outcomes = batch_decisions.record_all(
                    chosen,
                    actor=user,
                    request=request,
                    sensitive_fresh=fresh_mfa.is_fresh(request),
                )
            except batch_decisions.BatchError as exc:
                messages.error(request, str(exc))
                return redirect(_here(filter_key))
            done = sum(1 for o in outcomes if o.ok)
            if done:
                messages.success(request, f"Recorded {done} decision{'s' if done != 1 else ''}.")
            # What was refused is kept: when the refusal asks for the check, the
            # same press is sent again after it.
            left = [o.decision for o in outcomes if not o.ok]
            if left:
                _keep(request, left, list_id)
            else:
                request.session.pop(SESSION_BATCH, None)
            for o in outcomes:
                if not o.ok:
                    messages.error(request, o.message)
            return redirect(_here(filter_key))
        else:
            raise Http404
    if request.GET.get("review"):
        list_id, stored = _kept(request)
        by_key = {("board_consent", row["decision"].pk): row for row in _consents(user, None)}
        by_key.update({(o["kind"], o["target_id"]): o for o in everything})
        pending = []
        for kind, target, choice, note, *_seen in stored:
            row = by_key.get((kind, target))
            if row is None:
                continue
            title = row["item"].title if kind == "board_consent" else row["title"]
            word = "Object" if kind == "board_consent" else row["object_word"]
            pending.append(
                {"row": row, "title": title, "choice": choice, "note": note, "word": word}
            )
        chosen = [batch_decisions.Decision(*row) for row in stored]
        pending_summary = batch_decisions.summary(chosen)
        pending_sensitive = batch_decisions.needs_sensitive(chosen)
        if not pending:  # nothing kept, or all of it settled since: the list instead
            pending = None
            if stored:
                messages.info(request, "What you chose no longer waits for you.")
    elif request.method == "GET" and request.GET.get("change"):
        _choose_again(request, consents, others)
    batch_others = [r for r in others if r["batch"]]
    single = [r for r in others if not r["batch"]]
    return render(
        request,
        "core/decisions.html",
        {
            "rows": consents,
            "others": batch_others,
            "single": single,
            "recused": recused,
            "mine": mine,
            "pending": pending,
            "list_field": LIST_FIELD,
            "list_id": list_id,
            "summary": pending_summary,
            "confirm_with": confirm_with(user),
            "fresh": fresh_mfa.is_fresh(request),
            "pending_sensitive": pending_sensitive,
            "filter_key": filter_key,
            "filter_label": decisions.filter_label(filter_key) if filter_key else "",
            "total": decisions.count(user, items=items),
            "here": _here(filter_key),
            "change": _here(filter_key, change=True),
            "any_sensitive": any(r["sensitive"] for r in batch_others),
        },
    )
