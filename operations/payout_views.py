"""Pages for expense reimbursements and vendor checks (D77). The services
check each step's permission and the own-matter and D66 rules; claims are
fetched only through their scoped manager."""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.rules import rule_with_citation
from core import conflicts, policy
from core.money import MoneyField
from core.scoping import own_records, wants_mine
from documents import attachments
from documents.attachments import pdf_response
from ledger import check_numbers
from operations import claim_credit, claim_requests, expense_lines, service_topups
from operations import reimbursements as rb
from operations import vendor_checks as vc
from operations.models import (
    ExpenseCategory,
    ReimbursementClaim,
    ReimbursementRequest,
    VendorCheck,
)


def _date(**kw):
    return forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), **kw)


class ClaimForm(forms.Form):
    amount_cents = MoneyField(label="Amount you paid ($)")
    spent_on = _date(label="Date of the expense")
    payee = forms.CharField(label="Paid to (shop or vendor)", max_length=120)
    category = forms.ModelChoiceField(
        label="Expense category", queryset=ExpenseCategory.objects.none()
    )
    description = forms.CharField(
        label="What it was for", max_length=2000, widget=forms.Textarea(attrs={"rows": 3})
    )
    startup = forms.BooleanField(
        label="Startup cost: paid before the association had its own bank account",
        required=False,
        help_text="Listed with the other startup costs so the board can pay everyone back "
        "once the account is open.",
    )
    covers_from = _date(
        label="Covers a period from (optional)",
        required=False,
        help_text="For a cost paid ahead for several months, such as an insurance premium "
        "or a year's web address: the first month it covers.",
    )
    covers_months = forms.IntegerField(
        label="Number of months it covers", required=False, min_value=1, max_value=60
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            from ledger.books import funds

            # No bank account in the books yet: a claim now is most likely
            # a startup cost (D-ADVANCES).
            self.fields["startup"].initial = funds.primary() is None
        self.fields["category"].queryset = ExpenseCategory.objects.filter(active=True).order_by(
            "code"
        )


class MoreItemForm(ClaimForm):
    """Another item on the same request: left out when nothing is filled in."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, empty_permitted=True, use_required_attribute=False, **kwargs)
        del self.fields["startup"]  # asked once, for the whole request


def _item_forms(request) -> list:
    """The forms of a claim's items 2 and on, each with its receipts' field name."""
    out = []
    for number in range(2, claim_requests.MAX_ITEMS + 1):
        form = MoreItemForm(request.POST or None, prefix=f"i{number}")
        form.number, form.receipts = number, f"i{number}-receipts"
        form.used = form.is_bound and (
            form.has_changed() or bool(request.FILES.getlist(form.receipts))
        )
        out.append(form)
    return out


def _item(form, files) -> dict:
    d = form.cleaned_data
    names = ("amount_cents", "spent_on", "payee", "category", "description")
    return {n: d[n] for n in (*names, "covers_from", "covers_months")} | {"files": files}


# --- Reimbursements -----------------------------------------------------------------------


def _staff(user) -> bool:
    return policy.can(user, "reimbursement.view_all")


@login_required
def reimbursements(request):
    user = request.user
    if not (_staff(user) or policy.can(user, "reimbursement.submit")):
        policy.require(user, "reimbursement.submit")
    claims = ReimbursementClaim.objects.for_user(user)
    mine = wants_mine(request) or not _staff(user)
    if mine:
        person_id = policy.roles_for(user).person_id
        claims = own_records(claims, user).filter(claimant_id=person_id)
    all_rows = rb.rows(claims)
    to_credit = claim_credit.waiting(
        [r["claim"] for r in all_rows if r["state"]["status"] == "approved"]
    )
    by_id = {r["claim"].pk: r for r in all_rows}
    units = rb.units([r["claim"] for r in all_rows], {pk: r["state"] for pk, r in by_id.items()})
    for u in units:
        u["label"] = rb.label(u["state"], any(c.pk in to_credit for c in u["claims"]))
        u["line"] = by_id[u["claim"].pk]["line"]
    startup_only = request.GET.get("startup") == "1"
    rows = [u for u in units if u["claim"].startup] if startup_only else units
    return render(
        request,
        "operations/reimbursements.html",
        {
            "rows": rows,
            "owed": rb.owed_to_people(all_rows),
            "startup_only": startup_only,
            "mine": mine,
            "can_submit": policy.can(user, "reimbursement.submit"),
        },
    )


@login_required
def reimbursement_new(request):
    policy.require(request.user, "reimbursement.submit")
    form = ClaimForm(request.POST or None)
    more = _item_forms(request)
    used = [f for f in more if f.used]
    # Every form is read, so each item shows what is wrong with it.
    if request.method == "POST" and all([form.is_valid(), *(f.is_valid() for f in used)]):
        try:
            for f in used:
                if not f.has_changed():
                    raise rb.ReimbursementError(f"Fill in item {f.number}, or take its file out.")
            rows = [_item(form, request.FILES.getlist("receipts"))]
            rows += [
                _item(f, request.FILES.getlist(f.receipts)) | {"number": f.number} for f in used
            ]
            startup = form.cleaned_data["startup"]
            if used:
                req = claim_requests.submit(
                    rows, startup=startup, actor=request.user, request=request
                )
            else:
                claim = rb.submit(**rows[0], startup=startup, actor=request.user, request=request)
        except rb.ReimbursementError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Submitted. Board members other than you approve it.")
            if used:
                return redirect("reimbursement_request", pk=req.pk)
            return redirect("reimbursement_detail", pk=claim.pk)
    threshold, citation = rule_with_citation(rb.SECOND_APPROVAL_RULE)
    return render(
        request,
        "operations/reimbursement_new.html",
        {
            "form": form,
            "more": more,
            "open_to": max((f.number for f in used), default=0),
            "threshold": threshold,
            "citation": citation,
        },
        status=400 if request.method == "POST" else 200,
    )


def _steps(name: str, pk: int, actions) -> dict:
    """The address of each step of a claim's or a request's page."""
    return {a: reverse(name, args=[pk, a]) for a in actions}


CREDIT_STEPS = ("askcredit", "askpayout", "credit", "undocredit")


def _line_choice(claim, line, st, can_decide: bool, memo=None) -> dict:
    """The claim's expense line for whoever decides: its budget and, before
    anyone approved, the other lines it may go on."""
    if not can_decide:
        return {}
    return {
        "budget": rb.budget_of(claim, line, memo),
        "lines": [] if st["have"] else expense_lines.choices(),
    }


def _aside_words(user, own: bool, waits: bool) -> str:
    """Why this board member leaves the claim to another one ("" when they don't)."""
    if own:
        return rb.own_claim_words(user)
    return rb.CO_OWNER_WORDS if waits else ""


def _claim(request, pk) -> ReimbursementClaim:
    return get_object_or_404(
        ReimbursementClaim.objects.for_user(request.user).select_related("claimant", "category"),
        pk=pk,
    )


@login_required
def reimbursement_detail(request, pk):
    claim = _claim(request, pk)
    if claim.request_id:
        return redirect("reimbursement_request", pk=claim.request_id)
    user = request.user
    st = rb.state(claim)
    line = rb.line_of(claim)
    own = conflicts.page_context(user, claim, own=rb.own_claim(user, claim))
    files = [{"file": f, "scan": attachments.current_scan(f)} for f in rb.receipts(claim)]
    refusal = rb.payment_refusal(user, claim)
    credit = claim_credit.page(claim, st, user)
    deciding = (
        st["status"] == "awaiting"
        and policy.can(user, "reimbursement.approve")
        and not own["own_matter"]
        and user.pk not in st["approvers"]
    )
    waits = deciding and rb.co_owner_waits(user, claim)
    can_decide = deciding and not waits
    # Judged by itself, as the step is: only the approval may be another member's (#759).
    can_decline = can_decide or (deciding and rb.may_decline(user, claim))
    return render(
        request,
        "operations/reimbursement_detail.html",
        {
            "claim": claim,
            "line": line,
            "line_changes": expense_lines.changes(claim=claim),
            **_line_choice(claim, line, st, can_decide),
            "to": _steps("reimbursement_action", claim.pk, (*CREDIT_STEPS, "line")),
            "st": st,
            "label": rb.label(st, "asked" in credit),
            "credit": credit,
            "owed_cents": claim.amount_cents - st["paid_cents"],
            "files": files,
            **own,
            "can_decide": can_decide,
            "can_decline": can_decline,
            "topups_alike": service_topups.like_topups(
                [claim.payee], claim.amount_cents, claim.spent_on
            )
            if can_decide
            else [],
            "own_claim_words": _aside_words(user, own["own_matter"], waits),
            "clean_receipt": rb.has_clean_receipt(claim),
            "can_withdraw": st["status"] == "awaiting" and rb.may_withdraw(user, claim),
            "can_pay": st["status"] == "approved"
            and policy.can(user, "reimbursement.pay")
            and not refusal
            and "asked" not in credit,
            "pay_refusal": refusal if st["status"] == "approved" else "",
            "transfer_waits": rb.transfer_waits(st),
            "today": timezone.localdate(),
        },
    )


@login_required
@require_POST
def reimbursement_action(request, pk, action):
    claim = _claim(request, pk)
    note = request.POST.get("note", "")
    try:
        if action == "approve":
            rb.approve(
                claim,
                note=note,
                category_id=_number(request.POST.get("line_seen")),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Approval recorded.")
        elif action == "line":
            rb.change_line(
                claim,
                _number(request.POST.get("category")),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Expense line changed. Check its budget, then approve.")
        elif action == "decline":
            rb.decline(claim, note=note, actor=request.user, request=request)
            messages.success(request, "Declined. The claimant sees why.")
        elif action == "withdraw":
            rb.withdraw(claim, actor=request.user, request=request)
            messages.success(request, "Withdrawn.")
        elif action == "transfer":
            try:
                paid_on = datetime.date.fromisoformat(request.POST.get("paid_on", ""))
            except ValueError as exc:
                raise rb.ReimbursementError("Give the date of the transfer.") from exc
            rb.pay_by_transfer(
                claim,
                paid_on=paid_on,
                reference=request.POST.get("reference", ""),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Recorded as paid by bank transfer.")
        elif action == "askcredit":
            claim_credit.ask(
                claim,
                account_id=request.POST.get("account", ""),
                agreed=request.POST.get("agree", ""),
                actor=request.user,
                request=request,
            )
            messages.success(
                request, "Asked for. Another board member puts the credit on your account."
            )
        elif action == "askpayout":
            claim_credit.ask_payout(claim, actor=request.user, request=request)
            messages.success(request, "Changed. The claim will be paid back to you instead.")
        elif action == "credit":
            claim_credit.credit(
                claim,
                choice_id=request.POST.get("choice", ""),
                cents=request.POST.get("cents", ""),
                actor=request.user,
                request=request,
            )
            messages.success(request, "Credited to the homeowner account. No cash was paid.")
        elif action == "undocredit":
            claim_credit.undo(
                claim,
                credit_id=request.POST.get("credit", ""),
                reason=note,
                actor=request.user,
                request=request,
            )
            messages.success(request, "Undone. The claim is owed to the member again.")
        else:
            raise Http404
    except rb.ReimbursementError as exc:
        messages.error(request, str(exc))
    return redirect("reimbursement_detail", pk=claim.pk)


# --- A request with several items (D-CLAIM-ITEMS) -----------------------------------------------


def _number(text) -> int | None:
    return int(text) if (text or "").isdecimal() and len(text) < 19 else None


def _request(request, pk) -> ReimbursementRequest:
    return get_object_or_404(
        ReimbursementRequest.objects.for_user(request.user).select_related("claimant"), pk=pk
    )


@login_required
def reimbursement_request(request, pk):
    return _request_page(request, _request(request, pk))


def _request_page(request, req, sent: dict | None = None):
    """``sent``: a decision that was refused, shown again as it was filled in
    (claim id -> its choice), so no item goes back to "approve" by itself."""
    user = request.user
    claims = claim_requests.items(req)
    states = rb.states(claims)
    st = claim_requests.together(claims, states)
    first = claims[0]
    credit = claim_requests.credit_page(req, claims, states, st, user)
    own = conflicts.page_context(user, first, own=rb.own_claim(user, first))
    can_decide = (
        st["status"] == "awaiting"
        and policy.can(user, "reimbursement.approve")
        and not own["own_matter"]
        and user.pk not in st["approvers"]
    )
    waits = can_decide and rb.co_owner_waits(user, first)
    can_decide = can_decide and not waits
    lines = rb.lines_of(claims)
    waiting = [c for c in claims if states[c.pk]["status"] == "awaiting"] if can_decide else []
    budgets = claim_requests.budgets(waiting, lines)
    rows = [
        {
            "claim": c,
            "st": states[c.pk],
            "label": rb.label(states[c.pk], "asked" in credit),
            "line": lines[c.pk],
            "line_changes": expense_lines.changes(claim=c),
            "files": [{"file": f, "scan": attachments.current_scan(f)} for f in rb.receipts(c)],
            "clean_receipt": rb.has_clean_receipt(c),
            "topups_alike": service_topups.like_topups([c.payee], c.amount_cents, c.spent_on)
            if can_decide
            else [],
            "budget": budgets.get(c.pk, {}),
            "lines": expense_lines.choices() if c in waiting and not states[c.pk]["have"] else [],
            "sent": (sent or {}).get(c.pk) or {"approve": True, "reason": ""},
        }
        for c in claims
    ]
    refusal = rb.payment_refusal(user, first)
    return render(
        request,
        "operations/reimbursement_request.html",
        {
            "req": req,
            "claim": first,  # whose request it is, for the shared credit cards
            "rows": rows,
            "st": st,
            "label": rb.label(st, "asked" in credit),
            "credit": credit,
            "owed_cents": st["owed_cents"],
            "to": _steps(
                "reimbursement_request_action",
                req.pk,
                (*CREDIT_STEPS, "decide", "line", "withdraw", "transfer"),
            ),
            **own,
            "can_decide": can_decide,
            "waiting": [r for r in rows if r["st"]["status"] == "awaiting"],
            "receipts_ready": all(
                r["clean_receipt"] for r in rows if r["st"]["status"] == "awaiting"
            ),
            "own_claim_words": _aside_words(user, own["own_matter"], waits),
            "can_withdraw": st["status"] == "awaiting" and rb.may_withdraw(user, req),
            "can_pay": st["status"] == "approved"
            and policy.can(user, "reimbursement.pay")
            and not refusal
            and "asked" not in credit,
            "pay_refusal": refusal if st["status"] == "approved" else "",
            "transfer_waits": next(
                filter(None, (rb.transfer_waits(states[c.pk]) for c in claims)), ""
            ),
            "today": timezone.localdate(),
            "note": request.POST.get("note", "") if sent else "",
        },
        status=400 if sent else 200,
    )


@login_required
@require_POST
def reimbursement_request_action(request, pk, action):
    req = _request(request, pk)
    post, who = request.POST, {"actor": request.user, "request": request}
    choices: dict = {}
    try:
        if action == "decide":
            approved = set(post.getlist("approve"))
            choices = {
                _number(item): {
                    "approve": item in approved,
                    "reason": post.get(f"reason-{item}", ""),
                    "line": _number(post.get(f"line-{item}")),
                }
                for item in post.getlist("item")
            }
            claim_requests.decide(req, choices, note=post.get("note", ""), **who)
            messages.success(request, "Decision recorded.")
        elif action == "line":
            item = next(
                (c for c in claim_requests.items(req) if c.pk == _number(post.get("item"))), None
            )
            if item is None:
                raise Http404
            rb.change_line(item, _number(post.get("category")), **who)
            messages.success(request, "Expense line changed. Check its budget, then approve.")
        elif action == "withdraw":
            claim_requests.withdraw(req, **who)
            messages.success(request, "Withdrawn.")
        elif action == "transfer":
            try:
                paid_on = datetime.date.fromisoformat(post.get("paid_on", ""))
            except ValueError as exc:
                raise rb.ReimbursementError("Give the date of the transfer.") from exc
            claim_requests.pay_by_transfer(
                req,
                paid_on=paid_on,
                reference=post.get("reference", ""),
                cents=post.get("cents", ""),
                **who,
            )
            messages.success(request, "Recorded as paid by bank transfer.")
        elif action == "askcredit":
            claim_requests.ask_credit(
                req, account_id=post.get("account", ""), agreed=post.get("agree", ""), **who
            )
            messages.success(
                request, "Asked for. Another board member puts the credit on your account."
            )
        elif action == "askpayout":
            claim_requests.ask_payout(req, **who)
            messages.success(request, "Changed. The request will be paid back to you instead.")
        elif action == "credit":
            claim_requests.credit(
                req, choice_id=post.get("choice", ""), cents=post.get("cents", ""), **who
            )
            messages.success(request, "Credited to the homeowner account. No cash was paid.")
        elif action == "undocredit":
            claim_requests.undo_credit(
                req, credit_id=post.get("credit", ""), reason=post.get("note", ""), **who
            )
            messages.success(request, "Undone. The request is owed to the member again.")
        else:
            raise Http404
    except rb.ReimbursementError as exc:
        messages.error(request, str(exc))
        if choices:
            return _request_page(request, req, choices)
    return redirect("reimbursement_request", pk=req.pk)


@login_required
def reimbursement_file(request, pk, file_id):
    return attachments.serve(request, _claim(request, pk), file_id)


# --- Vendor checks ---------------------------------------------------------------------------


@login_required
def vendor_checks(request):
    user = request.user
    policy.require(user, "vendor_check.view")
    can_issue = policy.can(user, "vendor_check.issue")
    if request.method == "POST":
        policy.require(user, "vendor_check.issue")
        try:
            issued_on = datetime.date.fromisoformat(request.POST.get("issued_on", ""))
        except ValueError:
            messages.error(request, "Give the date on the checks.")
            return redirect("vendor_checks")
        try:
            checks = vc.issue(
                request.POST.getlist("invoice"),
                first_number=request.POST.get("first_number", ""),
                issued_on=issued_on,
                signers=request.POST.getlist("signer"),
                actor=user,
                request=request,
            )
        except vc.VendorCheckError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"{len(checks)} check(s) recorded; the invoices are paid.")
        return redirect("vendor_checks")
    register = vc.register()
    for row in register:
        claim = None
        from operations.reimbursements import claim_for_invoice

        claim = claim_for_invoice(row["check"].invoice)
        row["refusal"] = rb.payment_refusal(user, claim) if claim is not None else ""
    issued = [r["check"] for r in register if r["status"] == "issued"]
    suggestions = vc.clearing_suggestions(issued) if issued else {}
    for row in register:
        row["suggestion"] = suggestions.get(row["check"].pk)
    outstanding = vc.outstanding_checks(timezone.localdate())
    # 0.55.0: who signed each check, and checks needing two signatures.
    from ledger import signers as signer_rules

    signed = signer_rules.signed_by("vendor", [r["check"].pk for r in register])
    for row in register:
        row["signers"] = signed.get(row["check"].pk, [])
    threshold, citation = signer_rules.two_signatures_rule()
    payables = vc.payables(user) if can_issue else []
    for p in payables:
        p.two_signatures = signer_rules.needs_two(p.remaining_cents, threshold)
    return render(
        request,
        "operations/vendor_checks.html",
        {
            "payables": payables,
            "signer_choices": signer_rules.check_signer_choices() if can_issue else [],
            "two_threshold": threshold,
            "two_citation": citation,
            "register": register,
            "outstanding_cents": sum(c.amount_cents for c in outstanding if c.cleared_on is None),
            "can_issue": can_issue,
            "can_void": policy.can(user, "vendor_check.void"),
            "next_number": check_numbers.suggest_next(),
            "today": timezone.localdate(),
        },
    )


@login_required
def vendor_checks_pdf(request):
    policy.require(request.user, "vendor_check.issue")
    raw = request.GET.get("on") or request.GET.get("issued_on") or ""
    try:
        on = datetime.date.fromisoformat(raw) if raw else timezone.localdate()
    except ValueError as exc:
        raise Http404 from exc
    try:
        data = vc.checks_pdf(
            request.GET.getlist("invoice"), on=on, actor=request.user, request=request
        )
    except vc.VendorCheckError as exc:
        messages.error(request, str(exc))
        return redirect("vendor_checks")
    return pdf_response(data, "checks.pdf")


@login_required
@require_POST
def vendor_check_action(request, pk, action):
    policy.require(request.user, "vendor_check.view")
    check = get_object_or_404(VendorCheck.objects.select_related("invoice"), pk=pk)
    try:
        if action == "clear":
            bank_line = None
            if request.POST.get("bank_line"):
                from ledger.models import BankTransaction

                bank_line = get_object_or_404(BankTransaction, pk=request.POST["bank_line"])
            on = request.POST.get("on")
            vc.mark_cleared(
                check,
                on=datetime.date.fromisoformat(on) if on else None,
                bank_transaction=bank_line,
                actor=request.user,
                request=request,
            )
            messages.success(request, f"Check #{check.number} marked cleared.")
        elif action == "void":
            vc.void_check(
                check, reason=request.POST.get("reason", ""), actor=request.user, request=request
            )
            messages.success(request, f"Check #{check.number} voided; the invoice is open again.")
        else:
            raise Http404
    except (vc.VendorCheckError, ValueError) as exc:
        messages.error(request, str(exc))
    return redirect("vendor_checks")
