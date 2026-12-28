"""Bank feed pages (Finance -> Accounting -> Bank feed). Board, manager and
auditor only; owners never see them. The optional feature "bank_feeds" gates
every URL here (core/features.py).

* Bank feed: the accounts, each bank connection's status, statement import,
  matching.
* Bank connections (``bank_connect``, board; no re-check, D168): which
  account of which connection (SimpleFIN or a Stripe financial account,
  D148) feeds which association account, by name and last four. An
  association account has one source: one connection's account, or
  statement files only.
* Statement import (``bank_import`` -> ``bank_import_review``): upload,
  columns, preview with duplicates flagged, confirm (D123).
"""

from __future__ import annotations

import datetime
import re
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import background, policy
from ledger.bankfeeds import connections, feed, imports, jobs, matching, services, settle
from ledger.bankfeeds.base import BankFeedError
from ledger.bankfeeds.models import ImportKind, ImportStatus, SimpleFINAccount, StatementImport
from ledger.models import FEED_PROVIDERS


def _requires(action):
    """Check the policy before anything else (re-authentication included), so
    people without the right get a plain 403 rather than a password prompt."""

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            policy.require(request.user, action)
            return view(request, *args, **kwargs)

        return wrapped

    return decorator


def _can_view(request):
    policy.require(request.user, "bank_feed.view")


def _int(value):
    value = (value or "").strip()
    return int(value) if value.isdigit() else None


@login_required
def bank_feed(request):
    _can_view(request)
    user = request.user
    accounts = list(services.connections())
    lines = matching.unmatched_lines()
    rows = matching.suggestions(lines)
    return render(
        request,
        "ledger/bank_feed.html",
        {
            "accounts": accounts,
            "suggested": [r for r in rows if r["candidates"]],
            "unmatched": [r["line"] for r in rows if not r["candidates"]],
            "matches": matching.recent_matches(),
            "can_connect": policy.can(user, "bank_feed.connect"),
            "can_sync": policy.can(user, "bank_feed.sync"),
            "can_import": policy.can(user, "bank_feed.import"),
            "can_match": policy.can(user, "bank_feed.match"),
            "simplefin_ready": feed.configured(),
            "fed": [a for a in accounts if a.provider in FEED_PROVIDERS],
            "feeds": _feed_rows(),
            "requests_per_day": feed.REQUESTS_PER_DAY,
            "imports": imports.recent(),
            "ai_ready": imports.ai_ready(),
        },
    )


def _feed_rows() -> list[dict]:
    """Each bank connection with its last sync, for the Bank feed page."""
    connections.ensure_first_simplefin()
    rows = []
    for source in connections.live().order_by("name", "id"):
        rows.append(
            {
                "conn": source,
                "ready": feed.configured(source),
                "fed": feed.mapped(source).count(),
                "last_sync": feed.last_sync(source),
                "requests_left": feed.requests_left(source),
                "simplefin": source.provider == "simplefin",
                "job": jobs.shown(source),
            }
        )
    return rows


def _queued_words(source, action: str) -> str:
    """D-KEYS (2026-12-02): only the background worker opens the connection's
    key, so the request is queued; the page shows its result."""
    what = "Reading the account list from" if action == jobs.REFRESH else "Syncing"
    return f"{what} {source.name} in the background. Refresh this page in a minute for the result."


@login_required
@_requires("bank_feed.connect")
def bank_connect(request):
    """Bank connections: refresh a connection's account list (one request)
    and choose which association account each of its accounts feeds. Board
    only; no re-check (D168: no key changes here, those are on Keys and
    connections). Never shows a key."""
    policy.require(request.user, "bank_feed.connect")
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "refresh":
                source = None
                if request.POST.get("feed"):
                    source = get_object_or_404(
                        connections.live(), pk=_int(request.POST.get("feed")) or 0
                    )
                source = jobs.ask(jobs.REFRESH, actor=request.user, source=source, request=request)
                messages.info(request, _queued_words(source, jobs.REFRESH))
            elif action == "map":
                sf = get_object_or_404(
                    SimpleFINAccount,
                    pk=_int(request.POST.get("sf")) or 0,
                    listed=True,
                    feed__removed_at__isnull=True,
                )
                target = request.POST.get("target", "")
                conn = None
                if target != "new":
                    conn = get_object_or_404(services.connections(), pk=_int(target) or 0)
                made = feed.map_account(
                    sf,
                    connection=conn,
                    display_name=request.POST.get("display_name", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(
                    request,
                    f"{made.label} is now fed by {sf.feed.name}. The daily sync reads it; put it "
                    "in the books on Bank accounts and funds (its fund) if it is new.",
                )
            else:
                raise Http404
        except BankFeedError as exc:
            messages.error(request, str(exc))
        return redirect("bank_connect")
    groups = []
    connections.ensure_first_simplefin()
    for source in connections.live().order_by("name", "id"):
        groups.append(
            {
                "conn": source,
                "ready": feed.configured(source),
                "rows": [
                    {"sf": sf, "mapped": feed.mapping_of(sf)}
                    for sf in feed.simplefin_accounts(source)
                ],
                "requests_left": feed.requests_left(source),
                "simplefin": source.provider == "simplefin",
                "last_fetch": feed.last_fetch(source),
                "job": jobs.shown(source),
            }
        )
    return render(
        request,
        "ledger/bank_connect.html",
        {
            "ready": feed.configured(),
            "groups": groups,
            "targets": [c for c in services.connections() if c.provider not in FEED_PROVIDERS],
        },
    )


@login_required
@require_POST
def bank_account_add(request):
    try:
        services.add_file_account(
            display_name=request.POST.get("display_name", ""),
            institution_name=request.POST.get("institution_name", ""),
            last_four_digits=request.POST.get("last_four", ""),
            actor=request.user,
            request=request,
        )
    except BankFeedError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Account added. Import a statement file into it below.")
    return redirect("bank_feed")


def _connection(request, pk):
    _can_view(request)
    return get_object_or_404(services.connections(), pk=pk)


@login_required
@require_POST
def bank_sync(request, pk):
    policy.require(request.user, "bank_feed.sync")
    conn = _connection(request, pk)
    try:
        # The account's own connection (D148): one request to its provider,
        # made by the background worker (D-KEYS, 2026-12-02).
        source = jobs.ask(jobs.SYNC, actor=request.user, conn=conn, request=request)
    except BankFeedError as exc:
        messages.error(request, str(exc))
    else:
        messages.info(request, _queued_words(source, jobs.SYNC))
    return redirect("bank_feed")


@login_required
@require_POST
@_requires("bank_feed.connect")
def bank_disconnect(request, pk):
    policy.require(request.user, "bank_feed.connect")
    conn = _connection(request, pk)
    try:
        services.disconnect(conn, actor=request.user, request=request)
    except BankFeedError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "The feed is stopped for this account; its lines and matches are kept and "
            "statement files can still be imported."
            if conn.provider in FEED_PROVIDERS
            else "Disconnected. Its imported lines and matches are kept.",
        )
    return redirect("bank_feed")


# --- Statement import (D123) -----------------------------------------------------------------


@login_required
@require_POST
def bank_import(request):
    policy.require(request.user, "bank_feed.import")
    conn = get_object_or_404(services.connections(), pk=_int(request.POST.get("account")) or 0)
    upload = request.FILES.get("file")
    if upload is None:
        messages.error(request, "Choose a statement file (CSV, Excel, OFX, QFX or PDF).")
        return _back_to_reconcile(request) or _feed_or_reconcile(request)
    try:
        imp = imports.start(
            conn,
            upload,
            actor=request.user,
            request=request,
            chosen_start=_date(request.POST.get("period_start")),
            chosen_end=_date(request.POST.get("period_end")),
        )
    except BankFeedError as exc:
        messages.error(request, str(exc))
        return _back_to_reconcile(request) or _feed_or_reconcile(request)
    back = _return_target(request.POST)
    if back:
        # Uploaded from Reconcile a bank statement or Find the difference (D123): go back
        # there on commit or discard.
        returns = request.session.get(RETURN_KEY, {})
        returns[str(imp.pk)] = back
        request.session[RETURN_KEY] = returns
    return redirect("bank_import_review", pk=imp.pk)


RETURN_KEY = "bank_import_return"


def statement_upload_context(user, accounts, reconcile_date, bench=None) -> dict:
    """The "Upload a statement" form on Reconcile a statement and Find the difference
    (owner 2026-12-15: "wouldn't I need to be able to upload a statement for it
    to be reconciled?"). The same import as the Bank feed page (D123), offered
    whether or not the Bank feed feature is on: statement files need no bank
    connection. ``accounts`` are the books' bank accounts (their connections)."""
    if not policy.can(user, "bank_feed.import"):
        return {"statement_upload": None}
    live = {c.pk for c in services.connections()}
    conns = [a.connection for a in accounts if a.connection_id in live]
    if not conns:
        return {"statement_upload": None}
    return {
        "statement_upload": {
            "accounts": conns,
            "reconcile_date": reconcile_date.isoformat() if reconcile_date else "",
            # From Find the difference: come back to it (0.114 review BUG-002).
            # ``bench`` is Find the difference's (account id, month).
            "bench": {"pk": bench[0], "period": bench[1]} if bench else None,
            "ai_ready": imports.ai_ready(),
        }
    }


def _return_target(post) -> dict:
    """Where an upload made beside a reconciliation goes back to: Find the difference for
    one account and month when it came from there (0.114 review BUG-002), otherwise
    Reconcile a statement for the date. Built from a checked id, month and date only, so
    it can never point off the portal."""
    date = _reconcile_date(post.get("reconcile_date"))
    if not date:
        return {}
    target = {"date": date}
    bench, period = _int(post.get("bench")), (post.get("bench_period") or "").strip()
    if bench and re.fullmatch(r"\d{4}-\d{2}", period):
        target.update(bench=bench, period=period)
    return target


def _return_url(target, imp=None) -> str:
    from urllib.parse import urlencode

    from django.urls import reverse

    if isinstance(target, str):  # an entry saved before 0.114.0
        target = {"date": target}
    if target.get("bench"):
        return (
            reverse("books_workbench", args=[target["bench"]])
            + "?"
            + urlencode({"period": target["period"]})
        )
    query = {"date": target["date"]}
    if imp is not None:
        query.update(feed=imp.connection_id, **{"import": imp.pk})
    return reverse("reconcile") + "?" + urlencode(query)


def _back_to_reconcile(request):
    """Where an upload from Reconcile a statement goes back to on an error."""
    back = _return_target(request.POST)
    return redirect(_return_url(back)) if back else None


def _reconcile_date(value) -> str:
    try:
        return datetime.date.fromisoformat((value or "").strip()).isoformat()
    except ValueError:
        return ""


def _after_commit(request, imp, *, done=True):
    back = request.session.get(RETURN_KEY, {}).pop(str(imp.pk), "")
    request.session.modified = True
    if not back:
        return _feed_or_reconcile(request)
    return redirect(_return_url(back, imp if done else None))


def _feed_or_reconcile(request):
    """The Bank feed page when the feature is on; otherwise Reconcile a
    statement, where statement files are uploaded without it."""
    from core import features

    return redirect("bank_feed" if features.enabled("bank_feeds", request) else "reconcile")


def _import(request, pk) -> StatementImport:
    _can_view(request)
    return get_object_or_404(StatementImport.objects.select_related("connection"), pk=pk)


def _date(value):
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _cents(value):
    from core.money import parse_cents

    text = (value or "").strip()
    if not text:
        return None
    return parse_cents(text)


@login_required
def bank_import_review(request, pk):
    imp = _import(request, pk)
    if request.method == "POST" and request.POST.get("action") in (
        "reverse",
        "request_reversal",
        "decide_reversal",
    ):
        return _reversal_action(request, imp)
    if request.method == "POST":
        policy.require(request.user, "bank_feed.import")
        action = request.POST.get("action", "")
        try:
            if action == "map":
                mapping = {k: request.POST.get(f"col_{k}", "") for k, _l, _r in imports.MAP_FIELDS}
                mapping["flip"] = request.POST.get("flip") == "1"
                mapping["date_format"] = request.POST.get("date_format", "")
                imports.set_mapping(imp, mapping, actor=request.user, request=request)
            elif action == "remap":
                if imp.kind not in (ImportKind.CSV, ImportKind.XLSX):
                    raise Http404
                StatementImport.objects.filter(pk=imp.pk, status=ImportStatus.PREVIEW).update(
                    status=ImportStatus.MAPPING
                )
            elif action == "include":
                imports.set_included(imp, request.POST.getlist("line"), actor=request.user)
                messages.success(request, "Saved which lines are imported.")
            elif action == "figures":
                imports.set_figures(
                    imp,
                    period_start=_date(request.POST.get("period_start")),
                    period_end=_date(request.POST.get("period_end")),
                    opening_cents=_cents(request.POST.get("opening")),
                    closing_cents=_cents(request.POST.get("closing")),
                    actor=request.user,
                )
                messages.success(request, "Statement figures saved; the lines were checked again.")
            elif action == "missing":
                imports.mark_missing(
                    imp, note=request.POST.get("note", ""), actor=request.user, request=request
                )
                messages.success(request, "Recorded. The statement can now be imported.")
            elif action == "commit":
                imports.set_included(imp, request.POST.getlist("line"), actor=request.user)
                result = imports.commit(
                    imp,
                    actor=request.user,
                    request=request,
                    confirm_warnings=request.POST.get("confirm_warnings") == "1",
                )
                messages.success(
                    request,
                    f"Imported {result['new']} new line(s); {result['seen']} were already here; "
                    f"{result['duplicates']} duplicate(s) left out. They are matched and "
                    "reconciled like the feed's lines.",
                )
                return _after_commit(request, imp)
            elif action == "discard":
                imports.discard(imp, actor=request.user, request=request)
                messages.success(request, "Discarded. The file is kept with the import record.")
                # Back where the upload started (0.114 review BUG-005).
                return _after_commit(request, imp, done=False)
            else:
                raise Http404
        except BankFeedError as exc:
            messages.error(request, str(exc))
        except ValueError:
            messages.error(request, "Check the amounts (dollars, e.g. 1250.00).")
        return redirect("bank_import_review", pk=imp.pk)
    if policy.can(request.user, "bank_feed.import"):
        try:
            imports.read_when_scanned(imp, actor=request.user)
        except BankFeedError as exc:
            messages.error(request, str(exc))
    imp.refresh_from_db()
    context = {
        "imp": imp,
        "can_import": policy.can(request.user, "bank_feed.import"),
        "evidence": imports.evidence(imp),
        "scan_waiting": imports.waiting_for_scan(imp),
    }
    run = imports.read_run(imp)
    if run is not None and imp.status != ImportStatus.COMMITTED:
        # A PDF read by Gemini on the worker (owner 2026-12-04): its panel.
        context["read_run"] = background.shown(run)
        context["read_busy"] = not run.finished
    if run is not None and imp.status == ImportStatus.MAPPING:
        pass  # the panel shows the read; a PDF has no columns to choose
    elif context["scan_waiting"]:
        pass  # nothing is read before the scan is clean (EXP-002)
    elif imp.status == ImportStatus.MAPPING:
        try:
            headers, sample = imports.headers_and_sample(imp)
        except BankFeedError as exc:
            messages.error(request, str(exc))
            headers, sample = [], []
        chosen = imp.mapping or _guess(headers)
        context.update(
            {
                "headers": list(enumerate(headers)),
                "sample": sample,
                "fields": [
                    {"key": k, "label": label, "required": req, "selected": chosen.get(k)}
                    for k, label, req in imports.MAP_FIELDS
                ],
                "flip": bool(chosen.get("flip")),
                "date_formats": imports.DATE_FORMATS,
                "date_format": chosen.get("date_format", ""),
            }
        )
    else:
        if imp.status == ImportStatus.PREVIEW and context["can_import"]:
            try:
                if imports.recheck_closed_months(imp):
                    messages.info(request, imports.REOPENED)
                if imports.recheck_repeats(imp):
                    messages.warning(request, imports.ARRIVED)
            except BankFeedError:  # imported or discarded while this page opened
                return redirect(request.path)
        lines = list(imp.lines.select_related("duplicate_of"))
        context.update(
            {
                "lines": lines,
                "check": imports.balance_check(imp),
                "problems": imports.problems(imp),
                "included_total": sum(x.amount_cents for x in lines if x.include),
                "included_count": sum(1 for x in lines if x.include),
                # Nothing keeps them out but that they are not checked (#592).
                "left_out": sum(
                    1 for x in lines if not (x.include or x.problem or x.duplicate_of_id)
                ),
                "months": imports.month_summary(imp),
                "later_balance": imports.later_balance_note(imp),
                "skipped_rows": (imp.mapping or {}).get("skipped_rows") or [],
                "warnings": imports.warnings(imp) if imp.status == ImportStatus.PREVIEW else [],
            }
        )
    batch = getattr(imp, "batch", None) if imp.status == ImportStatus.COMMITTED else None
    if batch is not None:
        from ledger.bankfeeds import reversal

        context.update(
            {
                "batch": batch,
                "reversal": getattr(batch, "reversal", None),
                "reversal_requests": _reversal_requests(request.user, batch),
                "open_request": reversal.open_requests().filter(batch=batch).first(),
                "reverse_blockers": reversal.blockers(batch),
                "can_reverse": policy.can(request.user, "bank_feed.reverse_import"),
                "can_request_reversal": policy.can(request.user, "bank_feed.request_reversal"),
            }
        )
    from core import features

    context["feed_on"] = features.enabled("bank_feeds", request)
    return render(request, "ledger/bank_import_review.html", context)


def _reversal_requests(user, batch) -> list:
    """The batch's reversal requests, each with what ``user`` may do with it."""
    from ledger.bankfeeds import reversal

    rows = list(batch.requests.select_related("decision"))
    waiting = set(reversal.open_requests().filter(batch=batch).values_list("pk", flat=True))
    for r in rows:
        r.decided = getattr(r, "decision", None)
        r.can_withdraw = r.pk in waiting and reversal.may_withdraw(user, r)
        r.can_refuse = (
            r.pk in waiting and not r.can_withdraw and policy.can(user, "bank_feed.reverse_import")
        )
    return rows


def _reversal_action(request, imp):
    """Reverse a committed import (board), or ask for it (manager)."""
    from ledger.bankfeeds import reversal

    action = request.POST.get("action")
    if action != "decide_reversal":  # its own rule: the board, or the person who asked
        policy.require(
            request.user,
            "bank_feed.reverse_import" if action == "reverse" else "bank_feed.request_reversal",
        )
    batch = getattr(imp, "batch", None) if imp.status == ImportStatus.COMMITTED else None
    if batch is None:
        raise Http404
    try:
        if action == "reverse":
            # The request the page showed: refused or taken back since, nothing is reversed.
            shown = _int(request.POST.get("request"))
            pending = (
                get_object_or_404(batch.requests, pk=shown)
                if shown
                else reversal.open_requests().filter(batch=batch).first()
            )
            done = reversal.reverse(
                batch,
                reason=request.POST.get("reason", ""),
                actor=request.user,
                request=request,
                from_request=pending,
            )
            messages.success(
                request,
                f"Reversed: {done.lines_voided} line(s) voided, {done.matches_undone} match(es) "
                f"undone, {done.entries_reversed} coding entr(ies) reversed. The file is kept "
                "as evidence; import the right statement now.",
            )
        elif action == "decide_reversal":
            req = get_object_or_404(batch.requests, pk=_int(request.POST.get("request")) or 0)
            decision = reversal.decide(
                req, reason=request.POST.get("reason", ""), actor=request.user, request=request
            )
            messages.success(
                request, f"Request {decision.get_outcome_display().lower()}: the import stays."
            )
        else:
            reversal.request_reversal(
                batch, reason=request.POST.get("reason", ""), actor=request.user, request=request
            )
            messages.success(request, "Asked the board to reverse this import.")
    except BankFeedError as exc:
        messages.error(request, str(exc))
    return redirect("bank_import_review", pk=imp.pk)


def _guess(headers):
    from ledger.bankfeeds import csvfile

    guess = csvfile.guess(headers)
    lowered = [h.casefold() for h in headers]
    for key, words in (("balance", ("balance",)), ("check", ("check", "cheque"))):
        guess[key] = next(
            (i for i, h in enumerate(lowered) for w in words if w in h and i not in guess.values()),
            None,
        )
    return guess


@login_required
def bank_import_file(request, pk):
    """The statement file kept as the import's evidence (streamed after the
    authorization check, never a signed URL)."""
    from documents.attachments import serve

    imp = _import(request, pk)
    att = imports.evidence(imp)
    if att is None:
        raise Http404
    return serve(request, imp, att.pk)


MOST_BILLS = 500  # one bank line pays


def _pay_bills(request):
    """A bank line on Invoices is the payment of the chosen invoices (D-BILL-SETTLE)."""
    from operations.models import Invoice

    policy.require(request.user, "invoice.record_payment")
    line = settle.line_for(_int(request.POST.get("line")))
    ids = {_int(x) for x in request.POST.getlist("invoice")} - {None}
    if len(ids) > MOST_BILLS:
        messages.error(request, "Too many invoices for one bank line. Record them by hand.")
        return redirect(reverse("invoices") + "#bank-payments")
    invoices = list(Invoice.objects.filter(pk__in=ids).select_related("vendor"))
    if line is None or not ids or len(invoices) != len(ids):
        raise Http404
    try:
        settle.settle(
            line,
            invoices,
            actor=request.user,
            note=request.POST.get("note", ""),
            part=bool(request.POST.get("part")),
            request=request,
        )
        done = "Payment recorded and matched to the bank line."
        if request.POST.get("part"):
            done += " If the rest won't be paid, close it on the invoice."
        messages.success(request, done)
    except settle.SettleError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("invoices") + "#bank-payments")


@login_required
@require_POST
def bank_match(request):
    policy.require(request.user, "bank_feed.match")
    if request.POST.get("action") == "pay":
        return _pay_bills(request)
    try:
        if request.POST.get("action") == "undo":
            match = get_object_or_404(
                matching.active_matches(), pk=_int(request.POST.get("match")) or 0
            )
            matching.undo(match, actor=request.user, request=request)
            messages.success(
                request,
                "Undone. The invoice waits for its payment again."
                if match.kind == "payment"
                and settle.BankSettlementItem.objects.filter(match=match).exists()
                else "Match undone.",
            )
        elif request.POST.get("action") == "confirm":
            line = get_object_or_404(services.live_lines(), pk=_int(request.POST.get("line")) or 0)
            matching.confirm(
                line,
                kind=request.POST.get("kind", ""),
                object_id=_int(request.POST.get("object_id")) or 0,
                actor=request.user,
                request=request,
            )
            messages.success(
                request, "Matched. It is checked for you on the next bank reconciliation."
            )
        else:
            raise Http404
    except BankFeedError as exc:
        messages.error(request, str(exc))
    return redirect("bank_feed")
