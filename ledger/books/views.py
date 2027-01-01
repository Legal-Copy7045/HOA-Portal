"""Pages of the books and close (D69-D71): Month and year close, Bank
accounts and funds, Bank categories and rules, Financial statements and the
year-end package. Board, manager and auditor read; each service checks its
own permission (the manager codes and prepares; the board decides)."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.rules import REGISTRY, rule_with_citation
from core import background, features, policy
from core.money import parse_cents
from ledger.books import close as bclose
from ledger.books import coding, funds, package, periods, statements
from ledger.books.funds import BooksError
from ledger.books.models import (
    CategoryKind,
    CodingRule,
    ExceptionNote,
    Fund,
    GLCategory,
    GLEntry,
    LineSign,
    PeriodClose,
    PeriodKind,
    PeriodReopenRequest,
    YearEndPackage,
)

ERRORS = (BooksError, periods.PeriodError, package.PackageError, ValueError)


def _money(value, *, allow_blank=False):
    text = (value or "").strip()
    if not text and allow_blank:
        return None
    negative = text.startswith("-")
    cents = parse_cents(text.lstrip("-"))
    return -cents if negative else cents


def _period_choice(request) -> tuple[str, str]:
    """(kind, key) from ?period=YYYY-MM or FY2026; default the month the
    close is working on."""
    raw = (request.GET.get("period") or request.POST.get("period") or "").strip()
    if raw.startswith("FY") and raw[2:].isdigit():
        return PeriodKind.YEAR, raw
    if raw:
        periods.month_bounds(raw)  # validates
        return PeriodKind.MONTH, raw
    due = bclose.due_months()
    if due:
        return PeriodKind.MONTH, due[0]
    last = (timezone.localdate().replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
    return PeriodKind.MONTH, periods.month_key(last)


def _month_list() -> list[dict]:
    first = funds.first_month()
    if first is None:
        return []
    today = timezone.localdate()
    standing = periods.standing_closes()
    runs = {r.period: r for r in bclose.open_runs()}
    out = []
    for key in reversed(periods.months_between(first, today)):
        start, end = periods.month_bounds(key)
        close = standing.get(key)
        out.append(
            {
                "key": key,
                "label": f"{start:%B %Y}",
                "close": close,
                "run": runs.get(key),
                "current": end >= today,
            }
        )
    return out[:18]


def _year_list() -> list[dict]:
    first = funds.first_month()
    if first is None:
        return []
    today = timezone.localdate()
    standing = periods.standing_closes(PeriodKind.YEAR)
    # D-HISTORY-CLOSE: years closed with the history before the books start.
    earliest = min([first] + [c.starts_on for c in standing.values()])
    out = []
    for fy in range(periods.fiscal_year_of(today), periods.fiscal_year_of(earliest) - 1, -1):
        key = periods.year_key(fy)
        out.append(
            {
                "key": key,
                "fy": fy,
                "close": standing.get(key),
                "packages": list(YearEndPackage.objects.filter(fiscal_year=fy)[:3]),
            }
        )
    return out


def _history_close_card() -> dict | None:
    """D-HISTORY-CLOSE: the close page's "Imported history" card."""
    from ledger.books import close_history

    closed = close_history.closed_range()
    try:
        view = close_history.plan()
    except BooksError:
        view = None
    if closed is None and (view is None or view.missing):
        return None
    return {
        "closed": closed,
        "open_months": len(view.months) if view and not view.missing else 0,
        "waiting": close_history.pending(),
    }


def _category_chosen(request) -> GLCategory:
    """The category picked on a coding or rule form, which starts on "Choose a category"."""
    pk = request.POST.get("category", "")
    if not pk:
        raise BooksError("Choose a category.")
    return get_object_or_404(GLCategory, pk=pk)


@login_required
def books_close(request):
    policy.require(request.user, "books.view")
    try:
        kind, key = _period_choice(request)
    except periods.PeriodError as exc:
        raise Http404 from exc
    if kind == PeriodKind.MONTH:
        ev = bclose.evaluate_month(key)
    else:
        ev = bclose.evaluate_year(int(key[2:]))
    close = ev.close
    reopen = periods.open_request(close) if close else None
    user = request.user
    # U2: "Start the books" goes to the first setup step still open.
    setup = next((c for c in ev.checks if c.key == "setup"), None)
    first = setup.open_items[0] if setup and setup.open_items else None
    setup_url = first.obj if first and isinstance(first.obj, str) else reverse("books_accounts")
    # Books that are set up but lack a bank account say so, never "not set up".
    left_out = bclose.accounts_left_out(setup)
    if policy.can(user, "books.code"):
        waiting = next((c for c in ev.checks if c.key == "bank_lines"), None)
        coding.mark_coded_before([i.obj for i in waiting.items if i.obj] if waiting else [])
    return render(
        request,
        "ledger/books/close.html",
        {
            "ev": ev,
            "setup_url": setup_url,
            # WD-BOARD-004: one "Set up the books first" banner instead of a
            # "Not checked yet" line on every check that reads the books.
            "needs_setup": bool(first) and not ev.is_closed,
            "setup_check": setup,
            "setup_missing_account": bool(left_out),
            "waiting_checks": sum(1 for c in ev.checks if c.status == "pending"),
            "months": _month_list(),
            "years": _year_list(),
            "history": periods.history(key, kind),
            "history_close": _history_close_card(),
            "reopen": reopen,
            "categories": funds.codable_categories(),
            "refund_accounts": coding.refund_accounts(),
            "pending": [n for n in bclose.pending_agreements() if n.period == key],
            "auto_close": rule_with_citation("books.auto_close"),
            "close_day": rule_with_citation("books.close_day"),
            "can": {
                "setup": policy.can(user, "books.setup"),
                "code": policy.can(user, "books.code"),
                "rules": policy.can(user, "books.rules"),
                "balance": policy.can(user, "books.balance"),
                "note": policy.can(user, "books.difference"),
                "agree": policy.can(user, "books.difference_agree"),
                "waive": policy.can(user, "books.waive_late_fee"),
                "late_fee": policy.can(user, "late_fee.post"),
                "close": policy.can(user, "books.close"),
                "reopen": policy.can(user, "books.reopen_request"),
                "decide": policy.can(user, "books.reopen_approve"),
                "package": policy.can(user, "books.package"),
                "journal": policy.can(user, "books.journal_enter"),
            },
        },
    )


@login_required
@require_POST
def books_action(request):
    policy.require(request.user, "books.view")
    action = request.POST.get("action", "")
    period = (request.POST.get("period") or "").strip()[:8]
    back = reverse("books_close") + (f"?period={period}" if period else "")
    user = request.user
    try:
        if action == "code":
            from ledger.bankfeeds.services import live_lines

            line = get_object_or_404(live_lines(), pk=request.POST.get("line") or 0)
            category = _category_chosen(request)
            coding.code_line(
                line,
                category,
                actor=user,
                memo=request.POST.get("memo", ""),
                refund_of=request.POST.get("refund_of", ""),
                request=request,
            )
            if (
                request.POST.get("make_rule")
                and policy.can(user, "books.rules")
                and category.key != coding.REFUND_CATEGORY
            ):
                text = coding.rule_text(line.description)
                if text and not coding.names_somebody(text):
                    messages.success(
                        request,
                        f'Coded. No rule was made: "{text}" says how the money moved, not '
                        "who it went to or came from, so a rule would take every such line.",
                    )
                elif text:
                    coding.save_rule(
                        name=text.title(),
                        contains=text,
                        category=category,
                        sign=LineSign.IN if line.amount_cents > 0 else LineSign.OUT,
                        actor=user,
                        request=request,
                    )
                    messages.success(request, f'Coded, and a rule now codes "{text}" lines.')
                else:
                    messages.success(request, "Coded. The description has no words for a rule.")
            else:
                messages.success(request, "Coded.")
        elif action == "allowance":
            # Finance review F13: the year-end allowance as an adjusting
            # entry (a proposal a different board member approves).
            from ledger.books import allowance

            fy = request.POST.get("fiscal_year", "")
            if not fy.isdigit() or not 1900 <= int(fy) <= 9000:
                raise Http404
            try:
                entry = allowance.propose(int(fy), actor=user, request=request)
            except allowance.AllowanceError as exc:
                raise BooksError(str(exc)) from exc
            messages.success(
                request,
                f"Adjusting entry #{entry.pk} proposed: another board member approves it "
                "on Adjusting entries.",
            )
        elif action == "uncode":
            entry = get_object_or_404(GLEntry, pk=request.POST.get("entry") or 0)
            coding.uncode(entry, reason=request.POST.get("reason", ""), actor=user, request=request)
            messages.success(request, "Coding undone; the line is waiting again.")
        elif action == "balance":
            from ledger.models import BankConnection

            conn = get_object_or_404(BankConnection, pk=request.POST.get("connection") or 0)
            as_of = datetime.date.fromisoformat(request.POST.get("as_of", ""))
            bclose.enter_balance(
                conn,
                as_of=as_of,
                balance_cents=_money(request.POST.get("balance")),
                actor=user,
                request=request,
            )
            messages.success(request, "Statement balance recorded.")
        elif action == "note":
            raw = (request.POST.get("amount_cents") or "").strip()
            amount = int(raw) if raw else _money(request.POST.get("amount"), allow_blank=True) or 0
            note = bclose.record_note(
                period=period,
                check_key=request.POST.get("check", ""),
                item=request.POST.get("item", ""),
                reason=request.POST.get("reason", ""),
                amount_cents=amount,
                actor=user,
                request=request,
            )
            messages.success(
                request,
                "Noted. A second board member must agree before it counts."
                if note.needs_agreement
                else "Noted.",
            )
        elif action == "waive":
            bclose.record_note(
                period=period,
                check_key="late_fees",
                item=request.POST.get("item", ""),
                reason=request.POST.get("reason", ""),
                actor=user,
                request=request,
            )
            messages.success(request, "Late fee waived for that month.")
        elif action == "agree":
            note = get_object_or_404(ExceptionNote, pk=request.POST.get("note") or 0)
            bclose.agree(note, actor=user, request=request)
            messages.success(request, "Agreed.")
        elif action == "post_late_fees":
            from ledger.services import post_late_fees

            start, _end = periods.month_bounds(period)
            # A home whose fee was waived on this page keeps its waiver.
            n = post_late_fees(
                year=start.year,
                month=start.month,
                actor=user,
                request=request,
                skip_lots=bclose.waived_late_fee_lots(period),
                only_lots={r["lot"].pk for r in bclose.late_fee_rows(period)[0]},
            )
            if n:
                messages.success(request, f"{n} late fee{'' if n == 1 else 's'} posted.")
            else:
                messages.info(
                    request,
                    f"No late fee was posted: no home owes one for {start:%B %Y} now (paid "
                    "since, waived, on a payment plan, or posted already).",
                )
        elif action == "close":
            if period.startswith("FY"):
                bclose.close_year(int(period[2:]), actor=user, request=request)
            else:
                bclose.close_month(period, actor=user, request=request)
            messages.success(request, "Closed.")
        elif action == "reopen_request":
            close = get_object_or_404(PeriodClose, pk=request.POST.get("close") or 0)
            periods.request_reopen(
                close, reason=request.POST.get("reason", ""), actor=user, request=request
            )
            from core import approval_rules

            own = approval_rules.could_fall_back(periods.RULE, user) or (
                policy.can(user, "books.reopen_approve")
                and approval_rules.starter_may_approve(periods.RULE)
                and not approval_rules.wait_hours(periods.RULE)
            )
            messages.success(
                request,
                "Reopening asked for. Finish it below, or another board member does."
                if own
                else "Reopen requested; another board member decides.",
            )
        elif action in ("reopen_approve", "reopen_decline"):
            req = get_object_or_404(PeriodReopenRequest, pk=request.POST.get("request_id") or 0)
            periods.decide_reopen(
                req,
                approve=action == "reopen_approve",
                note=request.POST.get("note", ""),
                actor=user,
                request=request,
            )
            messages.success(request, "Reopened." if action == "reopen_approve" else "Declined.")
        elif action == "run":
            policy.require(user, "books.close")
            result = bclose.run()
            messages.success(
                request,
                f"Checked: {result['coded']} line(s) coded by rules, {result['matched']} "
                f"matched, {len(result['closed'])} period(s) closed.",
            )
        else:
            raise Http404
    except PermissionDenied:
        raise
    except ERRORS as exc:
        messages.error(request, str(exc) or "Check the values.")
    except Exception as exc:  # the ledger's and late fees' own refusals
        from ledger.services import LedgerError

        if isinstance(exc, LedgerError):
            messages.error(request, str(exc))
        else:
            raise
    if action in ("code", "uncode") and request.POST.get("next") == "coding":
        return redirect("books_coding")
    return redirect(back)


@login_required
def books_accounts(request):
    from ledger.bankfeeds import services as bank_services
    from ledger.books import opening
    from ledger.books.models import OpeningCorrection
    from ledger.models import AccountingSetup, BankConnection

    policy.require(request.user, "books.view")
    can_setup = policy.can(request.user, "books.setup")
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "agree":
            policy.require(request.user, "books.difference_agree")
        else:
            policy.require(request.user, "books.setup")
        try:
            if action == "add":
                policy.require(request.user, "bank_feed.import")
                conn = bank_services.add_file_account(
                    display_name=request.POST.get("display_name", ""),
                    institution_name=request.POST.get("institution_name", ""),
                    last_four_digits=request.POST.get("last_four", ""),
                    actor=request.user,
                    request=request,
                )
                funds.save_account(
                    conn,
                    fund=request.POST.get("fund", Fund.OPERATING),
                    is_primary=not funds.accounts(),
                    opening_balance_cents=None,
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Account added to the books.")
                cents = _money(request.POST.get("opening"), allow_blank=True)
                if cents is not None:
                    opening.record(
                        conn,
                        as_of=_date_or_none(request.POST.get("opening_on")),
                        balance_cents=cents,
                        evidence=request.FILES.get("evidence"),
                        actor=request.user,
                        request=request,
                    )
                    messages.success(request, "Opening balance recorded with its evidence.")
            elif action == "opening":
                conn = get_object_or_404(BankConnection, pk=request.POST.get("connection") or 0)
                opening.record(
                    conn,
                    as_of=_date_or_none(request.POST.get("opening_on")),
                    balance_cents=_money(request.POST.get("opening")),
                    evidence=request.FILES.get("evidence"),
                    note=request.POST.get("note", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Opening balance recorded with its evidence.")
            elif action == "correct":
                conn = get_object_or_404(BankConnection, pk=request.POST.get("connection") or 0)
                opening.propose_correction(
                    conn,
                    amount_cents=_money(request.POST.get("amount")),
                    reason=request.POST.get("reason", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(
                    request,
                    "Correction recorded. It is in the books once another board member agrees.",
                )
            elif action in ("agree", "reverse"):
                correction = get_object_or_404(
                    OpeningCorrection, pk=request.POST.get("correction") or 0
                )
                if action == "agree":
                    opening.agree(correction, actor=request.user, request=request)
                    messages.success(request, "Agreed: the correction is in the books.")
                else:
                    opening.reverse(
                        correction,
                        reason=request.POST.get("reason", ""),
                        actor=request.user,
                        request=request,
                    )
                    messages.success(request, "Reversing correction recorded (needs agreement).")
            else:
                conn = get_object_or_404(BankConnection, pk=request.POST.get("connection") or 0)
                current = funds.setup_for(conn.pk)
                funds.save_account(
                    conn,
                    fund=request.POST.get("fund", ""),
                    gl_account=request.POST.get("gl_account", ""),
                    is_primary=bool(request.POST.get("is_primary")),
                    opening_balance_cents=current.opening_balance_cents if current else None,
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Saved.")
        except (BooksError, ValueError) as exc:
            messages.error(request, str(exc) or "Check the amount (dollars, e.g. 1250.00).")
        except Exception as exc:
            from ledger.bankfeeds.base import BankFeedError

            if isinstance(exc, BankFeedError | periods.PeriodError):
                messages.error(request, str(exc))
            else:
                raise
        return redirect("books_accounts")
    setups = {s.connection_id: s for s in funds.accounts()}
    rows = []
    for c in BankConnection.objects.order_by("display_name", "id"):
        in_force = opening.in_force(c)
        rows.append(
            {
                "conn": c,
                "setup": setups.get(c.pk),
                "lock": opening.lock_reason(c),
                "opening": in_force,
                "evidence": opening.evidence_of(in_force) if in_force else None,
                "corrections": opening.corrections(c),
            }
        )
    return render(
        request,
        "ledger/books/accounts.html",
        {
            "rows": rows,
            "funds": Fund.choices,
            "can_setup": can_setup,
            "can_agree": policy.can(request.user, "books.difference_agree"),
            "start": funds.books_start(),
            "locked": funds.books_start() is not None
            and periods.any_closed_after(funds.books_start()),
            "positions": bclose.fund_positions(timezone.localdate()) if funds.books_start() else {},
            "cash_default": AccountingSetup.get().accounts()["cash"],
            "evidence_types": ", ".join(sorted(opening.EVIDENCE_TYPES)),
            "start_from_history": policy.can(request.user, "books.start_from_history")
            and _history_offered(),
        },
    )


def _history_offered() -> bool:
    from ledger.books import start_history

    return start_history.offered()


def _date_or_none(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


@login_required
def books_opening_evidence(request, pk):
    """The statement kept with an opening balance (books readers only)."""
    from documents.attachments import serve
    from ledger.books import opening
    from ledger.books.models import OpeningBalance

    policy.require(request.user, "books.view")
    record = get_object_or_404(OpeningBalance, pk=pk)
    att = opening.evidence_of(record)
    if att is None:
        raise Http404
    return serve(request, record, att.pk)


@login_required
def books_coding(request):
    policy.require(request.user, "books.view")
    user = request.user
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "category":
                pk = request.POST.get("category")
                funds.save_category(
                    name=request.POST.get("name", ""),
                    account=request.POST.get("account", ""),
                    kind=request.POST.get("kind", ""),
                    fund=request.POST.get("fund", ""),
                    exempt_function=bool(request.POST.get("exempt_function")),
                    active=bool(request.POST.get("active")) if pk else True,
                    category=get_object_or_404(GLCategory, pk=pk) if pk else None,
                    actor=user,
                    request=request,
                )
                messages.success(request, "Category saved.")
            elif action == "rule":
                from ledger.models import BankConnection

                conn_id = request.POST.get("connection")
                coding.save_rule(
                    name=request.POST.get("name", ""),
                    contains=request.POST.get("contains", ""),
                    category=_category_chosen(request),
                    sign=request.POST.get("sign", LineSign.ANY),
                    connection=get_object_or_404(BankConnection, pk=conn_id) if conn_id else None,
                    min_cents=_money(request.POST.get("min"), allow_blank=True),
                    max_cents=_money(request.POST.get("max"), allow_blank=True),
                    actor=user,
                    request=request,
                )
                messages.success(request, "Rule saved and applied to waiting lines.")
            elif action == "end_rule":
                coding.end_rule(
                    get_object_or_404(CodingRule, pk=request.POST.get("rule") or 0),
                    actor=user,
                    request=request,
                )
                messages.success(request, "Rule ended.")
            else:
                raise Http404
        except (BooksError, ValueError) as exc:
            messages.error(request, str(exc) or "Check the values.")
        return redirect("books_coding")
    from ledger.models import BankConnection

    waiting = coding.unhandled_lines()[:100]
    coding.mark_coded_before(waiting)
    return render(
        request,
        "ledger/books/coding.html",
        {
            "categories": GLCategory.objects.all(),
            "codable": funds.codable_categories(),
            "refund_accounts": coding.refund_accounts(),
            "kinds": CategoryKind.choices,
            "funds": Fund.choices,
            "signs": LineSign.choices,
            "rules": CodingRule.objects.select_related("category", "connection"),
            "waiting": waiting,
            "suggestions": coding.rule_suggestions(),
            "bare_rules": coding.bare_rules(),
            "recent": GLEntry.objects.select_related(
                "transaction__connection", "category", "rule"
            ).order_by("-id")[:30],
            "connections": BankConnection.objects.all(),
            "can_setup": policy.can(user, "books.setup"),
            "can_rules": policy.can(user, "books.rules"),
            "can_code": policy.can(user, "books.code"),
        },
    )


# --- Financial statements ------------------------------------------------------------------------


def _statement_period(request) -> dict:
    month = (request.GET.get("month") or "").strip()
    year = (request.GET.get("year") or "").strip()
    try:
        if month:
            periods.month_bounds(month)
            return statements.period_for(month=month)
        if year:
            return statements.period_for(year=int(year))
    except (periods.PeriodError, ValueError) as exc:
        raise Http404 from exc
    today = timezone.localdate()
    return statements.period_for(year=periods.fiscal_year_of(today))


def _statement_basis(request, period: dict) -> tuple[str, str]:
    """(basis shown, official basis): the page's Basis choice, defaulting to
    the fiscal year's official basis (D138)."""
    from ledger.books import basis

    official = basis.official_basis(period["fiscal_year"])
    return basis.clean(request.GET.get("basis")) or official, official


@login_required
def financial_statements(request):
    from ledger.books import basis as basis_mod

    policy.require(request.user, "statements.view")
    period = _statement_period(request)
    shown, official = _statement_basis(request, period)
    data = None if funds.books_start() is None else statements.statement_set(period, shown)
    fund = request.GET.get("fund", "")
    today = timezone.localdate()
    first = funds.first_month()
    return render(
        request,
        "ledger/books/statements.html",
        {
            "s": data,
            "period": period,
            "fund": fund if fund in dict(Fund.choices) else "",
            "funds": Fund.choices,
            "query": request.GET.urlencode(),
            "years": list(
                range(periods.fiscal_year_of(today), periods.fiscal_year_of(first or today) - 1, -1)
            ),
            "months": list(reversed(periods.months_between(first, today)))[:24] if first else [],
            "packages": YearEndPackage.objects.filter(fiscal_year=period["fiscal_year"])[:10],
            "can_package": policy.can(request.user, "books.package"),
            "package_run": background.shown(package.build_run(period["fiscal_year"]))
            if policy.can(request.user, "books.package")
            else None,
            "run_key": background.form_token(),
            "key_configured": package.key_is_configured(),
            "basis": shown,
            "official_basis": official,
            "bases": [(b, basis_mod.LABELS[b]) for b in basis_mod.BASES],
            "supplementary_words": basis_mod.SUPPLEMENTARY,
            "filed": _filed(period),
        },
    )


def _filed(period: dict):
    """The closed month's statements filed in Documents (owner 2026-12-12)."""
    from ledger.books import filing

    if period["kind"] != PeriodKind.MONTH or not period["closed"]:
        return None
    return filing.filed_document(period["key"])


def _statement_download(request, fmt: str):
    policy.require(request.user, "statements.view")
    if funds.books_start() is None:
        raise Http404
    period = _statement_period(request)
    shown, official = _statement_basis(request, period)
    s = statements.statement_set(period, shown)
    name = f"financial-statements-{period['key']}" + (
        f"-supplementary-{shown.replace('_', '-')}" if shown != official else ""
    )
    if fmt == "csv":
        data = statements.statements_csv(s, actor=request.user, request=request)
        response = HttpResponse(data, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}.csv"'
        return response
    from documents.attachments import pdf_response

    return pdf_response(
        statements.statements_pdf(s, actor=request.user, request=request), f"{name}.pdf"
    )


@login_required
def financial_statements_csv(request):
    return _statement_download(request, "csv")


@login_required
def financial_statements_pdf(request):
    return _statement_download(request, "pdf")


@login_required
def books_basis(request):
    """The official reporting basis by fiscal year (D138): who reads the
    statements sees it; board members propose a change for the next fiscal
    year and a different board member agrees (no fresh check, D168)."""
    from ledger.books import basis as basis_mod
    from ledger.books.models import ReportingBasisChange

    policy.require(request.user, "statements.view")
    user = request.user
    if request.method == "POST":
        policy.require(user, "books.basis_change")
        action = request.POST.get("action", "")
        try:
            if action == "propose":
                basis_mod.propose(
                    fiscal_year=int(request.POST.get("fiscal_year") or 0),
                    basis=request.POST.get("basis", ""),
                    citation=request.POST.get("citation", ""),
                    note=request.POST.get("note", ""),
                    actor=user,
                    request=request,
                )
                messages.success(request, "Change proposed: a second board member must agree.")
            elif action in ("agree", "decline"):
                change = get_object_or_404(ReportingBasisChange, pk=request.POST.get("change") or 0)
                basis_mod.decide(
                    change,
                    agree=action == "agree",
                    note=request.POST.get("note", ""),
                    actor=user,
                    request=request,
                )
                messages.success(request, "Recorded.")
            else:
                raise Http404
        except (basis_mod.BasisError, ValueError) as exc:
            messages.error(request, str(exc) or "Check the form.")
        return redirect("books_basis")
    now = periods.fiscal_year_of(timezone.localdate())
    pending = basis_mod.pending()
    return render(
        request,
        "ledger/books/basis.html",
        {
            "years": basis_mod.years(),
            "next_year": now + 1,
            "pending": pending,
            "history": basis_mod.history(),
            "labels": basis_mod.LABELS,
            "descriptions": basis_mod.DESCRIPTIONS,
            "bases": [(b, basis_mod.LABELS[b]) for b in basis_mod.BASES],
            "can_change": policy.can(user, "books.basis_change"),
            "can_agree": pending is not None
            and policy.can(user, "books.basis_change")
            and pending.proposed_by_id != user.pk,
        },
    )


@login_required
def books_start_from_history(request):
    """Start the books where the history ends (owner, 2026-11-29): per fund
    and account, the opening balance now, the new one from the last historic
    month's closing and the difference, the old and new start. One board
    member asks and a different one confirms (alone in initial setup mode;
    no fresh check otherwise, D168)."""
    from ledger.books import start_history
    from ledger.books.models import BooksStartRequest

    policy.require(request.user, start_history.ACTION)
    url = reverse("books_start_from_history")
    split = None
    if request.method == "POST":
        action = request.POST.get("action", "ask")
        try:
            if action == "ask":
                split = {}
                for key, value in request.POST.items():
                    if key.startswith("split_") and key[6:].isdigit():
                        split[int(key[6:])] = _money(value)
                req = start_history.ask(
                    expect=request.POST.get("expect", ""),
                    split=split,
                    actor=request.user,
                    request=request,
                )
                if start_history.completed(req):
                    messages.success(
                        request,
                        "Done alone in initial setup mode: the books start at the last "
                        "historic month's closing balances. The board has been told.",
                    )
                else:
                    messages.success(
                        request,
                        "Asked: another board member confirms it. The board has been told.",
                    )
                return redirect(url)
            req = get_object_or_404(BooksStartRequest, pk=request.POST.get("request") or 0)
            if action == "confirm":
                record = start_history.confirm(req, actor=request.user, request=request)
                first = record.new_start + datetime.timedelta(days=1)
                messages.success(
                    request,
                    f"Confirmed: the books now start on {first:%B %-d, %Y}, at the last "
                    "historic month's closing balances. The board has been told.",
                )
            elif action == "decline":
                start_history.decline(
                    req, note=request.POST.get("note", ""), actor=request.user, request=request
                )
                messages.success(request, "Declined. Nothing changed.")
            else:
                raise Http404
            return redirect(url)
        except (BooksError, ValueError) as exc:
            messages.error(request, str(exc) or "Check the amounts (dollars, e.g. 1250.00).")
            if action != "ask":
                return redirect(url)
    waiting = start_history.pending()
    if waiting is not None:
        split = waiting.split()
    try:
        plan = start_history.plan(split)
    except (BooksError, ValueError):
        plan = start_history.plan()
    return render(
        request,
        "ledger/books/start_from_history.html",
        {
            "plan": plan,
            "waiting": waiting,
            "mine": waiting is not None and waiting.requested_by_id == request.user.pk,
            "history": start_history.history()[:10],
        },
    )


@login_required
def books_close_history(request):
    """Close the history in one go (D-HISTORY-CLOSE, owner 2026-12-15): the
    three steps (import, start the books where it ends, close it), the months
    and years that close, and
    the two-board-member ask and confirm."""
    from ledger.books import close_history, start_history
    from ledger.books.models import HistoryCloseRequest

    policy.require(request.user, "books.view")
    url = reverse("books_close_history")
    can_close = policy.can(request.user, close_history.ACTION)
    through = None
    raw = (request.GET.get("through") or request.POST.get("through") or "").strip()
    if raw:
        try:
            through = datetime.date.fromisoformat(raw[:7] + "-01")
        except ValueError as exc:
            raise Http404 from exc
    if request.method == "POST":
        if not can_close:
            raise PermissionDenied
        action = request.POST.get("action", "ask")
        try:
            if action == "ask":
                req = close_history.ask(
                    through=through or timezone.localdate(),
                    expect=request.POST.get("expect", ""),
                    actor=request.user,
                    request=request,
                )
                if hasattr(req, "decision"):
                    messages.success(
                        request,
                        "Done alone in initial setup mode: the history is closed. The board has "
                        "been told.",
                    )
                else:
                    messages.success(
                        request, "Asked: another board member confirms it. The board has been told."
                    )
                return redirect(url)
            req = get_object_or_404(HistoryCloseRequest, pk=request.POST.get("request") or 0)
            if action == "confirm":
                close_history.confirm(req, actor=request.user, request=request)
                messages.success(
                    request,
                    "Confirmed: the history is closed. Its months and years are reference only "
                    "now. The board has been told.",
                )
            elif action == "decline":
                close_history.decline(
                    req, note=request.POST.get("note", ""), actor=request.user, request=request
                )
                messages.success(request, "Declined. Nothing changed.")
            else:
                raise Http404
        except BooksError as exc:
            messages.error(request, str(exc))
        return redirect(url + (f"?through={through:%Y-%m}" if through and action == "ask" else ""))
    waiting = close_history.pending()
    try:
        plan = close_history.plan(waiting.through if waiting else through, confirming=bool(waiting))
    except BooksError as exc:
        messages.error(request, str(exc))
        plan = close_history.plan(confirming=bool(waiting))
    try:
        start = start_history.plan()
    except (BooksError, ValueError):
        start = None
    return render(
        request,
        "ledger/books/close_history.html",
        {
            "plan": plan,
            "start": start,
            "waiting": waiting,
            "mine": waiting is not None and waiting.requested_by_id == request.user.pk,
            "can_close": can_close,
            "can_start": policy.can(request.user, start_history.ACTION),
            "closed": close_history.closed_range(),
            "history": close_history.history(),
        },
    )


@login_required
def year_end_package(request):
    """POST builds a package for ?year (board, auditor); GET ?id streams one."""
    policy.require(request.user, "books.package")
    if request.method == "POST":
        # Built on the worker (owner 2026-12-04: every file of the year is
        # read and zipped); the statements page shows the progress.
        try:
            year = int(request.POST.get("year") or 0)
            page = reverse("financial_statements") + f"?year={year}"
            _, created = package.queue_build(
                year, actor=request.user, press=background.token_from(request), page=page
            )
            if created:
                messages.success(request, "The package is being built: see its progress below.")
        except (package.PackageError, ValueError) as exc:
            messages.error(request, str(exc) or "Choose a fiscal year.")
            year = periods.fiscal_year_of(timezone.localdate())
        return redirect(reverse("financial_statements") + f"?year={year}#package-run")
    pkg = get_object_or_404(YearEndPackage, pk=request.GET.get("id") or 0)
    try:
        fh = package.open_for_download(pkg, actor=request.user, request=request)
    except package.PackageError as exc:
        messages.error(request, str(exc))
        return redirect(reverse("financial_statements") + f"?year={pkg.fiscal_year}")
    name = f"year-end-package-FY{pkg.fiscal_year}-{pkg.pk}.zip"
    return FileResponse(fh, as_attachment=True, filename=name, content_type="application/zip")


@login_required
def accounting_quickbooks(request):
    """Optional: the journal in QuickBooks Online's import layout."""
    from ledger import accounting as acc
    from ledger.books import quickbooks

    policy.require(request.user, "finance.view")
    try:
        start = datetime.date.fromisoformat(request.GET.get("start", ""))
        end = datetime.date.fromisoformat(request.GET.get("end", ""))
        data = quickbooks.export(start, end, actor=request.user, request=request)
    except (ValueError, acc.AccountingError):
        messages.error(request, "Choose a start and an end date.")
        return redirect("accounting")
    response = HttpResponse(data, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="quickbooks-journal-{start}-{end}.csv"'
    return response


def rule_rows(prefix: str = "books.") -> list[dict]:
    out = []
    for key, spec in REGISTRY.items():
        if key.startswith(prefix):
            value, citation = rule_with_citation(key)
            out.append({"spec": spec, "value": value, "citation": citation})
    return out


# --- Tax worksheet (D71-tax) ---------------------------------------------------------------------


def _tax_year(request) -> int:
    try:
        return int(request.GET.get("year") or request.POST.get("year") or 0) or (
            periods.fiscal_year_of(timezone.localdate()) - 1
        )
    except ValueError as exc:
        raise Http404 from exc


@login_required
def tax_worksheet(request):
    from ledger.books import tax
    from operations.services import OperationsError

    policy.require(request.user, "tax.view")
    year = _tax_year(request)
    if request.method == "POST":
        try:
            n = tax.ensure_deadlines(actor=request.user, fiscal_year=year, request=request)
            messages.success(request, f"{n} filing deadline(s) added to Recurring deadlines.")
        except OperationsError as exc:
            messages.error(request, str(exc))
        return redirect(reverse("tax_worksheet") + f"?year={year}")
    _start, end = periods.year_bounds(year)
    ready = funds.books_start() is not None
    return render(
        request,
        "ledger/books/tax.html",
        {
            "year": year,
            "calendar_year": end.year,
            "w": tax.form_1120h(year) if ready else None,
            "vendors": tax.vendor_1099s(end.year),
            "missing_1099": tax.missing_months(
                datetime.date(end.year, 1, 1), datetime.date(end.year, 12, 31)
            ),
            "checklist": tax.checklist_1099(end.year),
            "due": datetime.date(end.year + 1, 1, 31),
            "show_last4": policy.can(request.user, "vendor.w9_view"),
            "can_request": policy.can(request.user, "vendor.onboarding_invite")
            and features.enabled("vendor_onboarding", request),
            "threshold": rule_with_citation("accounting.1099_threshold_cents"),
            "deadlines": [[*row, tax.filing_links(row[0])] for row in tax.deadline_rows()],
            "years": list(range(periods.fiscal_year_of(timezone.localdate()), year - 5, -1)),
            "can_deadlines": policy.can(request.user, "compliance.manage"),
        },
    )


@login_required
def tax_download(request):
    from documents.attachments import pdf_response
    from ledger.books import tax

    policy.require(request.user, "tax.view")
    year = _tax_year(request)
    fmt = request.GET.get("format", "")
    if fmt == "worksheet_pdf":
        data = tax.worksheet_pdf(year, actor=request.user, request=request)
        return pdf_response(data, f"form-1120-h-worksheet-{year}.pdf")
    if fmt == "1099_pdf":
        data = tax.recipient_pdf(year, actor=request.user, request=request)
        return pdf_response(data, f"1099-recipient-copies-{year}.pdf")
    if fmt == "worksheet_csv":
        data = tax.worksheet_csv(year, actor=request.user, request=request)
        name = f"form-1120-h-worksheet-{year}.csv"
    elif fmt == "1099_csv":
        data = tax.filing_csv(year, actor=request.user, request=request)
        name = f"1099-list-{year}.csv"
    elif fmt == "iris":
        data = tax.iris_csv(year, actor=request.user, request=request)
        name = f"1099-iris-upload-{year}.csv"
    else:
        raise Http404
    response = HttpResponse(data, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


@login_required
def books_workbench(request, pk):
    """Find the difference (D123): one account's bank lines and book items
    for a month, side by side; the board matches and unmatches here."""
    from ledger.bankfeeds import matching
    from ledger.bankfeeds.base import BankFeedError
    from ledger.bankfeeds.services import live_lines
    from ledger.books import workbench

    policy.require(request.user, "books.view")
    setup = funds.setup_for(pk)
    if setup is None:
        raise Http404
    try:
        kind, key = _period_choice(request)
    except ValueError:
        raise Http404 from None
    if kind != PeriodKind.MONTH:
        raise Http404
    back = reverse("books_workbench", args=[pk]) + f"?period={key}"
    if request.method == "POST":
        policy.require(request.user, "books.reconcile_match")
        try:
            if request.POST.get("action") == "match":
                line = get_object_or_404(
                    live_lines(), pk=request.POST.get("line") or 0, connection_id=pk
                )
                matching.confirm(
                    line,
                    kind=request.POST.get("kind", ""),
                    object_id=int(request.POST.get("object_id") or 0),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Matched.")
            elif request.POST.get("action") == "owner":
                from ledger.bankfeeds import owner_hints
                from ledger.models import BankTransaction

                line = get_object_or_404(
                    BankTransaction, pk=request.POST.get("line") or 0, connection_id=pk
                )
                owner_hints.confirm(
                    line,
                    lot_id=int(request.POST.get("lot") or 0),
                    account_id=int(request.POST.get("account") or 0),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Matched to the owner's account.")
            elif request.POST.get("action") == "unmatch":
                match = get_object_or_404(
                    matching.active_matches().filter(transaction__connection_id=pk),
                    pk=request.POST.get("match") or 0,
                )
                matching.undo(match, actor=request.user, request=request)
                messages.success(request, "Match undone.")
            else:
                raise Http404
        except (BankFeedError, ValueError) as exc:
            messages.error(request, str(exc) or "Check the values.")
        return redirect(back + _keep_filters(request.POST))
    filters = workbench.Filters(
        unmatched_only=request.GET.get("unmatched") == "1",
        min_cents=_money(request.GET.get("min"), allow_blank=True)
        if request.GET.get("min")
        else None,
        max_cents=_money(request.GET.get("max"), allow_blank=True)
        if request.GET.get("max")
        else None,
        since=_date_or_none(request.GET.get("since")),
        until=_date_or_none(request.GET.get("until")),
        source=(request.GET.get("source") or "")[:12],
    )
    bench = workbench.build(setup, key, filters)
    from ledger.bankfeeds.views import statement_upload_context

    return render(
        request,
        "ledger/books/workbench.html",
        {
            "bench": bench,
            "filters": filters,
            "can_match": policy.can(request.user, "books.reconcile_match"),
            "close_url": reverse("books_close") + f"?period={key}",
            # D169: possible double payments in the first 60 days.
            "double_payments": _double_payments(request),
            # Owner 2026-12-15: upload this account's statement here.
            **statement_upload_context(request.user, [setup], bench.end, bench=(pk, key)),
        },
    )


def _double_payments(request) -> int:
    from ledger import double_payments

    return double_payments.count_for(request.user)


def _keep_filters(post) -> str:
    from urllib.parse import urlencode

    kept = {k: post.get(k) for k in ("unmatched", "min", "max", "since", "until", "source")}
    kept = {k: v for k, v in kept.items() if v}
    return "&" + urlencode(kept) if kept else ""


# --- The itemized accounting, 9 months actual + 3 estimated (G-03) ---------------------------


def _itemized_year(request) -> int:
    raw = (request.GET.get("year") or request.POST.get("year") or "").strip()
    try:
        year = int(raw) if raw else periods.fiscal_year_of(timezone.localdate())
        periods.year_bounds(year)
    except (periods.PeriodError, ValueError) as exc:
        raise Http404 from exc
    if not 2000 <= year <= 2200:
        raise Http404
    return year


@login_required
def itemized_accounting(request):
    """The itemized accounting for a fiscal year; the board publishes it."""
    from ledger.books import itemized

    policy.require(request.user, itemized.VIEW)
    year = _itemized_year(request)
    if request.method == "POST":
        policy.require(request.user, itemized.PUBLISH)
        try:
            document = itemized.publish(year, actor=request.user, request=request)
        except itemized.ItemizedError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Published to every owner in Documents: {document.title}.")
        return redirect(f"{reverse('itemized_accounting')}?year={year}")
    data = None if funds.books_start() is None else itemized.accounting(year, actor=request.user)
    today = timezone.localdate()
    first = funds.first_month()
    return render(
        request,
        "ledger/books/itemized_accounting.html",
        {
            "a": data,
            "year": year,
            "title": itemized.title_for(year),
            "published": itemized.published(year),
            "can_publish": policy.can(request.user, itemized.PUBLISH),
            "years": list(
                range(periods.fiscal_year_of(today), periods.fiscal_year_of(first or today) - 1, -1)
            ),
        },
    )


@login_required
def itemized_accounting_pdf(request):
    from ledger.books import itemized

    policy.require(request.user, itemized.VIEW)
    year = _itemized_year(request)
    if funds.books_start() is None:
        raise Http404
    data = itemized.pdf_bytes(itemized.accounting(year, actor=request.user))
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="itemized-accounting-fy{year}.pdf"'
    response["Cache-Control"] = "no-store"
    return response
