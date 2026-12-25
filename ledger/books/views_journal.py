"""Journal entries (0.54.0): Finance → Accounting → Journal entries. Books
readers (board, manager, auditor) see the entries; the board and the manager
enter one; a different board member approves or refuses it."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core import approval_rules, policy, setup_mode
from core.money import parse_cents
from ledger.books import adjustments
from ledger.books.models import Fund
from ledger.models_adjustments import JournalBasis, JournalEntry, Outcome

START_ROWS = 4


def _date(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _row_count(post) -> int:
    try:
        n = int(post.get("rows") or START_ROWS)
    except ValueError:
        n = START_ROWS
    return max(2, min(n, adjustments.MAX_LINES))


def _typed_rows(post, count: int) -> list[dict]:
    return [
        {
            "i": i,
            "account": post.get(f"account_{i}", ""),
            "fund": post.get(f"fund_{i}", Fund.OPERATING),
            "debit": post.get(f"debit_{i}", ""),
            "credit": post.get(f"credit_{i}", ""),
            "memo": post.get(f"memo_{i}", ""),
        }
        for i in range(count)
    ]


def _lines(rows: list[dict]) -> list[adjustments.LineInput]:
    out = []
    for n, row in enumerate(rows, start=1):
        try:
            debit = parse_cents(row["debit"]) if row["debit"].strip() else 0
            credit = parse_cents(row["credit"]) if row["credit"].strip() else 0
        except ValueError as exc:
            raise adjustments.JournalError(
                f"Line {n}: check the amount (dollars, e.g. 1250.00)."
            ) from exc
        out.append(adjustments.LineInput(row["account"], row["fund"], debit, credit, row["memo"]))
    return out


def _page(request, *, rows=None, typed=None, status=200):
    user = request.user
    rows = rows or [
        {"i": i, "account": "", "fund": Fund.OPERATING, "debit": "", "credit": "", "memo": ""}
        for i in range(START_ROWS)
    ]
    choices = adjustments.account_choices()
    groups: dict[str, list] = {}
    for c in choices:
        groups.setdefault(c.group, []).append(c)
    return render(
        request,
        "ledger/books/journal_entries.html",
        {
            "entries": adjustments.entries(),
            "groups": groups,
            "funds": Fund.choices,
            "bases": JournalBasis.choices,
            "rows": rows,
            "row_count": len(rows),
            "max_rows": adjustments.MAX_LINES,
            "typed": typed or {},
            "today": timezone.localdate(),
            "can_enter": policy.can(user, "books.journal_enter"),
            "can_setup": policy.can(user, "accounting.manage"),
            "can_approve": policy.can(user, adjustments.ACTION),
        },
        status=status,
    )


@login_required
def journal_entries(request):
    policy.require(request.user, "books.view")
    if request.method != "POST":
        return _page(request)
    policy.require(request.user, "books.journal_enter")
    count = _row_count(request.POST)
    rows = _typed_rows(request.POST, count)
    typed = {
        "entry_on": request.POST.get("entry_on", ""),
        "reason": request.POST.get("reason", ""),
        "basis": request.POST.get("basis", JournalBasis.BOTH),
    }
    if request.POST.get("more"):
        rows = _typed_rows(request.POST, min(count + 1, adjustments.MAX_LINES))
        return _page(request, rows=rows, typed=typed)
    try:
        entry = adjustments.enter(
            entry_on=_date(typed["entry_on"]),
            reason=typed["reason"],
            lines=_lines(rows),
            basis=typed["basis"],
            document=request.FILES.get("document"),
            actor=request.user,
            request=request,
            typed=True,
        )
    except adjustments.JournalError as exc:
        messages.error(request, str(exc))
        return _page(request, rows=rows, typed=typed, status=400)
    if adjustments.status(entry) == Outcome.APPROVED:
        messages.success(request, f"Entry {setup_mode.alone_words(entry)} and posted to the books.")
    else:
        messages.success(request, "Entry saved: a second board member must approve it.")
    return redirect("journal_entry", pk=entry.pk)


def _files(entry):
    from documents.attachments import attachments_for

    return list(attachments_for(entry).filter(label=adjustments.FILE_LABEL))


@login_required
def journal_entry(request, pk):
    user = request.user
    policy.require(user, "books.view")
    entry = get_object_or_404(
        JournalEntry.objects.select_related("entered_by", "reverses").prefetch_related("lines"),
        pk=pk,
    )
    if request.method == "POST":
        action = request.POST.get("action", "")
        note = request.POST.get("note", "")
        try:
            if action == "approve":
                adjustments.approve(entry, note=note, actor=user, request=request)
                messages.success(request, "Approved: the entry is in the books.")
            elif action == "refuse":
                adjustments.refuse(entry, note=note, actor=user, request=request)
                messages.success(request, "Recorded.")
            elif action == "reverse":
                rev = adjustments.reverse(
                    entry,
                    entry_on=_date(request.POST.get("entry_on")) or timezone.localdate(),
                    reason=request.POST.get("reason", ""),
                    actor=user,
                    request=request,
                )
                messages.success(
                    request,
                    f"Reversing entry {setup_mode.alone_words(rev)} and posted to the books."
                    if adjustments.status(rev) == Outcome.APPROVED
                    else "Reversing entry saved: a second board member approves it.",
                )
                return redirect("journal_entry", pk=rev.pk)
            else:
                raise Http404
        except adjustments.JournalError as exc:
            messages.error(request, str(exc))
        except PermissionDenied as exc:
            messages.error(request, str(exc) or "You can't do that here.")
        return redirect("journal_entry", pk=entry.pk)
    state = adjustments.status(entry)
    lines = list(entry.lines.all())
    waiting = state == "waiting"
    return render(
        request,
        "ledger/books/journal_entry.html",
        {
            "entry": entry,
            "lines": lines,
            "state": state,
            "decision": entry.decision if not waiting else None,
            "reversals": list(entry.reversals.select_related("decision")),
            "files": _files(entry),
            "can_approve": waiting
            and policy.can(user, adjustments.ACTION)
            and approval_rules.decide_offered(
                adjustments.RULE,
                user,
                entry.entered_by_id,
                started_at=entry.entered_at,
                within_limit=adjustments.small(entry.total_cents, lines),
            ),
            "can_withdraw": waiting
            and entry.entered_by_id == user.pk
            and policy.can(user, "books.journal_enter"),
            "can_refuse": waiting
            and policy.can(user, adjustments.ACTION)
            and entry.entered_by_id != user.pk,
            "can_reverse": state == Outcome.APPROVED
            and not entry.reverses_id
            and adjustments.standing_reversal(entry) is None
            and policy.can(user, "books.journal_enter"),
            "today": timezone.localdate(),
            "list_url": reverse("journal_entries"),
        },
    )


@login_required
def journal_entry_file(request, pk, file_id):
    from documents.attachments import serve

    policy.require(request.user, "books.view")
    entry = get_object_or_404(JournalEntry, pk=pk)
    return serve(request, entry, file_id)
