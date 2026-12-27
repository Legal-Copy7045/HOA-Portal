"""The packet sections of the record sources (0.91.0, D204): a violation,
a vendor invoice, a disbursement, an approval-rule notice and a resale
certificate, each from its own record (``governance/record_sources.py``).

Registered in ``packet_sections.DETAILS`` like every other source. Files are
listed (and bundled in the .zip) only after a clean malware scan. Private
items (violations, refunds, notices, resale certificates) only ever reach
the board copy: ``packet_sections.sections`` leaves them out of the owner
packet and the auditor's copy, and each function here also gives an owner
audience nothing but "open in the portal" (guard in depth). The recused
member's copy drops the details (``packet_sections.withheld``).
"""

from __future__ import annotations

from django.utils import timezone

from core import pdf
from core.money import format_cents
from core.scoping import system_access
from governance.packet_sections import (
    MAX_ROWS,
    OPEN_IN_PORTAL,
    _day,
    _more,
    _portal,
    _row,
    _source_obj,
    _url,
    details,
)


def _nothing():
    return OPEN_IN_PORTAL, [("normal", OPEN_IN_PORTAL + ".")]


def _clean_files(obj, exclude_ids=()) -> tuple[list, int]:
    """(files a scan found clean, how many others wait for a clean scan)."""
    from documents.attachments import attachments_for, current_scan
    from documents.models import ScanResult
    from documents.services import scan_allows_download

    files = [a for a in attachments_for(obj) if a.pk not in set(exclude_ids)]
    clean = [
        a
        for a in files
        if current_scan(a) == ScanResult.CLEAN and scan_allows_download(current_scan(a))
    ]
    return clean, len(files) - len(clean)


def _file_lines(clean, waiting: int) -> list:
    out = []
    for a in clean[:MAX_ROWS]:
        label = f" ({a.label})" if getattr(a, "label", "") else ""
        out.append(
            ("normal", pdf.plain(f"{a.original_filename}{label}, {max(1, a.size // 1024)} KB"))
        )
    if not clean:
        out.append(("normal", "No scanned files."))
    if waiting:
        out.append(("small", f"{waiting} file(s) not listed: waiting for a clean malware scan."))
    return out


def _line(label: str, value: str) -> tuple[str, str]:
    """A label and a value in words (a grid's value column fits amounts and
    dates only)."""
    return ("normal", pdf.plain(f"{label}: {value}"))


def _local(moment) -> str:
    return _day(timezone.localdate(moment)) if moment else "no date"


# --- Violation -------------------------------------------------------------------------------


@details("violation")
def _violation(item, ctx):
    from community.rules import rule_with_citation
    from compliance import services as compliance
    from compliance.models import OwnerResponse

    v = _source_obj(item)
    if v is None or ctx.owner:
        return _nothing()
    out = [("normal", "**The violation**")]
    with system_access("packet: the violation's home"):
        home = (v.lot.street_address.splitlines() or [v.lot.label])[0]
    out.append(("normal", pdf.plain(f"Violation #{v.pk}, {home}: {v.get_category_display()}")))
    out.append(("normal", pdf.plain(v.description)))
    out.append(_row("Observed", _day(v.observed_on)))
    out.append(_line("State", v.get_state_display()))
    out += [("normal", ""), ("normal", "**Rule and citation**")]
    out.append(("normal", f"Category: {v.get_category_display()}"))
    kept_days, kept_cure, _hearing = compliance.notice_cites(v) if v.noticed_at else (None, "", "")
    for key, words in (
        ("violation.cure_days", "Days to cure"),
        ("violation.hearing_notice_days", "Hearing notice (days)"),
    ):
        value, citation = rule_with_citation(key)
        if v.noticed_at and key == "violation.cure_days":  # as the notice said
            value, citation = kept_days, kept_cure
        shown = str(value) if value is not None else "not set"
        cite = pdf.plain(citation) if citation else "no citation recorded"
        out.append(("normal", f"{words}: {shown} ({cite})"))
    out += [("normal", ""), ("normal", "**Notices**")]
    if v.noticed_at:
        out.append(_row("Notice recorded", _local(v.noticed_at)))
        out.append(_row("Letter sent", _day(v.sent_on) if v.sent_on else "no portal send recorded"))
        out.append(_row("Cure by", _day(v.cure_by) if v.cure_by else "no date set"))
        if v.hearing_at:
            out.append(_row("Hearing", pdf.plain(compliance.hearing_words(v))))
    else:
        out.append(("normal", "No notice sent yet."))
    out += [("normal", ""), ("normal", "**History**")]
    events = list(compliance.VIOLATION.history(v).order_by("created_at", "pk"))
    for e in events[:MAX_ROWS]:
        note = f": {e.note.strip()[:300]}" if e.note.strip() else ""
        out.append(
            (
                "small",
                pdf.plain(f"{_local(e.created_at)} \u2013 {e.action.replace('_', ' ')}{note}"),
            )
        )
    out += _more(events)
    if not events:
        out.append(("normal", "Reported; no step taken yet."))
    out += [("normal", ""), ("normal", "**The owner's response**")]
    with system_access("packet: the owner's responses"):
        responses = list(
            OwnerResponse.objects.unscoped("violation: owner responses")
            .filter(violation=v)
            .order_by("created_at", "pk")
        )
    for r in responses[:MAX_ROWS]:
        out.append(("normal", pdf.plain(f"{_local(r.created_at)}: {r.text.strip()[:1500]}")))
    if not responses:
        out.append(("normal", "No written response."))
    out += [
        ("normal", ""),
        ("normal", "**Photos** (files that passed the malware scan; in the .zip)"),
    ]
    clean, waiting = _clean_files(v)
    out += _file_lines(clean, waiting)
    out.append(("small", _portal(_url("violation_detail", v.pk))))
    return (
        "Rule and citation \u00b7 history \u00b7 notices \u00b7 photos \u00b7 the owner's response",
        out,
        clean,
    )


# --- Invoice ---------------------------------------------------------------------------------


@details("invoice")
def _invoice(item, ctx):
    from operations import services as ops
    from operations import spending
    from operations.models import InvoiceApproval

    inv = _source_obj(item)
    if inv is None:
        return _nothing()
    out = [_line("Vendor", inv.vendor.name)]
    out.append(_line("Invoice", inv.number))
    out.append(_row("Amount", format_cents(inv.amount_cents)))
    out.append(_row("Invoice date", _day(inv.invoice_date)))
    if inv.due_date:
        out.append(_row("Due", _day(inv.due_date)))
    out += [("normal", ""), ("normal", "**Budget line**")]
    out.append(("normal", pdf.plain(f"{inv.category.code} {inv.category.name}")))
    if ctx.owner:
        # The owner packet: what the owner pages show (no spending to date,
        # approvers or files).
        out.append(("small", OPEN_IN_PORTAL + "."))
        return "Vendor, amount and budget line", out
    budget = spending.budget_view(inv)
    if budget.get("found"):
        out.append(_row(f"FY{budget['fiscal_year']} budget", format_cents(budget["budget_cents"])))
        out.append(_row("Spent so far", format_cents(budget["spent_cents"])))
        out.append(_row("Left after this invoice", format_cents(budget["left_cents"])))
    elif budget.get("reserve"):
        out.append(("normal", "Paid by the reserve fund, not the operating budget."))
    else:
        out.append(("normal", "No budget line for this category and year."))
    if inv.description:
        out.append(("normal", pdf.plain(inv.description[:1500])))
    out += [("normal", ""), ("normal", "**Approvals so far**")]
    need = ops.approvals_required(inv)
    rows = list(
        InvoiceApproval.objects.filter(invoice=inv)
        .select_related("approver")
        .order_by("created_at", "pk")
    )
    from core.people import display_name

    for a in rows[:MAX_ROWS]:
        out.append(
            (
                "normal",
                pdf.plain(
                    f"{a.get_decision_display()} by {display_name(a.approver)} on "
                    f"{_local(a.created_at)}"
                ),
            )
        )
    have = len(ops.approvers(inv))
    out.append(_line("Approvals", f"{have} of {need}"))
    if inv.state == "pending_approval" and need - have > 1:
        out.append(
            (
                "small",
                "Two board members approve it on the invoice page (Approval rules): the "
                "meeting's vote does not complete it.",
            )
        )
    out += [
        ("normal", ""),
        ("normal", "**Documents** (files that passed the malware scan; in the .zip)"),
    ]
    clean, waiting = _clean_files(inv)
    out += _file_lines(clean, waiting)
    out.append(("small", _portal(_url("invoice_detail", inv.pk))))
    return (
        "Vendor, amount, budget line \u00b7 approvals so far \u00b7 documents",
        out,
        clean,
    )


# --- Disbursement ----------------------------------------------------------------------------


@details("disbursement")
def _disbursement(item, ctx):
    from core.people import display_name
    from ledger import disbursements
    from ledger.models import DisbursementLine

    batch = _source_obj(item)
    if batch is None:
        return _nothing()
    out = [_line("What", batch.get_kind_display())]
    out.append(_row("Amount", format_cents(batch.total_cents)))
    with system_access("packet: the disbursement's lines"):
        lines = list(DisbursementLine.objects.filter(batch=batch).select_related("lot"))
    out.append(_row("Homes paid", str(len(lines))))
    out.append(("normal", ""))
    out.append(("normal", "**Budget line**"))
    out.append(
        (
            "normal",
            "Owner refunds and surplus distributions are paid from owners' credits and the "
            "operating fund's surplus, not a budget expense line.",
        )
    )
    if ctx.owner:
        out.append(("small", OPEN_IN_PORTAL + "."))
        return "What, amount and homes paid", out
    if batch.kind == "refund":
        for line in lines[:1]:
            payee = line.payee_name or "the account's owners"
            out.append(_line("Payee", payee))
            out.append(_line("Paid by", line.get_method_display()))
    if batch.resolution_ref or batch.resolution_id:
        ref = batch.resolution.number if batch.resolution_id else batch.resolution_ref
        out.append(("small", pdf.plain(f"Resolution: {ref}")))
    if batch.note:
        out.append(("normal", pdf.plain(batch.note[:1500])))
    out += [("normal", ""), ("normal", "**Approvals so far**")]
    st = disbursements.batch_state(batch)
    out.append(
        (
            "normal",
            pdf.plain(
                f"Proposed by {display_name(batch.proposed_by)} on {_local(batch.created_at)}"
            ),
        )
    )
    for d in [*st.approvals, *st.declines][:MAX_ROWS]:
        out.append(
            (
                "normal",
                pdf.plain(
                    f"{d.get_decision_display()} by {display_name(d.approver)} on "
                    f"{_local(d.created_at)}"
                ),
            )
        )
    out.append(_line("Approvals", f"{st.have} of {st.needed}"))
    if st.status == "awaiting" and st.needed - st.have > 1:
        out.append(
            (
                "small",
                "Two board members approve it on the disbursement page (Approval rules): the "
                "meeting's vote does not complete it.",
            )
        )
    out += [("normal", ""), ("normal", "**Documents**")]
    clean, waiting = _clean_files(batch)
    out += _file_lines(clean, waiting)
    out.append(("small", _portal(_url("disbursement_detail", batch.pk))))
    return "What, payee, amount \u00b7 approvals so far \u00b7 documents", out, clean


# --- Approval-rule notice --------------------------------------------------------------------


@details("approval_notice")
def _notice(item, ctx):
    from core import approval_rules, delayed

    action = _source_obj(item)
    if action is None or ctx.owner:
        return _nothing()
    st = delayed.state(action)
    out = [("normal", "**What is waiting**")]
    out.append(("normal", pdf.plain(action.summary)))
    out.append(
        (
            "normal",
            pdf.plain(
                f"Proposed by {delayed.name(action.proposed_by)} on {_local(action.proposed_at)}"
            ),
        )
    )
    out.append(_line("Status", st.words))
    if st.effective_at and st.is_open:
        out.append(_row("Takes effect", _local(st.effective_at)))
    out += [("normal", ""), ("normal", "**Why it waits**")]
    try:
        key = delayed.handler(action.kind).rule_key
    except KeyError:
        key = ""
    if action.kind == approval_rules.LOOSEN_KIND:
        key = approval_rules.LOOSEN_KEY
    entry = approval_rules.REGISTRY.get(key or "")
    if entry is not None:
        words = f"Approval rule: {entry.name}. It guards against: {entry.guards}"
        out.append(("normal", pdf.plain(words)))
    if st.state == delayed.WAITING_AGREEMENT:
        out.append(
            (
                "normal",
                "A second board member must agree before its notice starts; any board member "
                "may cancel it.",
            )
        )
    else:
        out.append(("normal", "It takes effect after its notice unless a board member cancels it."))
    out.append(
        (
            "small",
            "The meeting's vote records the board's view; agreeing or canceling is done on its "
            "page.",
        )
    )
    out.append(("small", _portal(_url("security_level"))))
    return "What is waiting and why \u00b7 status", out


# --- Resale certificate ----------------------------------------------------------------------


@details("resale")
def _resale(item, ctx):
    from governance.record_sources import resale_missing

    req = _source_obj(item)
    if req is None or ctx.owner:
        return _nothing()
    with system_access("packet: the certificate's home"):
        home = req.lot.street_address.splitlines()[0]
    out = [("normal", "**The request**")]
    out.append(("normal", pdf.plain(f"Resale certificate {req.number_label}, {home}")))
    out.append(_row("Requested", _local(req.created_at)))
    out.append(_line("Asked by", req.requester_name))
    if req.expected_settlement:
        out.append(_row("Expected settlement", _day(req.expected_settlement)))
    out.append(_row("Due", _day(req.due_on) if req.due_on else "no date set"))
    out += [("normal", ""), ("normal", "**Status**")]
    out.append(("normal", req.state.replace("_", " ").capitalize()))
    out += [("normal", ""), ("normal", "**What is missing**")]
    missing = resale_missing(req) if req.state in ("submitted", "in_progress") else []
    for line in missing[:MAX_ROWS]:
        out.append(("normal", pdf.plain(f"\u2013 {line}")))
    out += _more(missing)
    if not missing:
        out.append(("normal", "Nothing: the certificate is ready to issue."))
    out.append(("small", _portal(_url("resale_detail", req.pk))))
    return "The request \u00b7 status \u00b7 what is missing", out


# --- Bad-debt write-off (owner report 2026-12-12) ----------------------------------------------


@details("writeoff")
def _writeoff(item, ctx):
    from core.people import display_name
    from ledger import writeoffs

    wo = _source_obj(item)
    if wo is None or ctx.owner:
        return _nothing()
    info = writeoffs.overview(wo)
    with system_access("packet: the write-off's home"):
        home = wo.lot.street_address.splitlines()[0]
    out = [("normal", "**The proposal**")]
    out.append(("normal", pdf.plain(f"Write-off #{wo.pk}, {home}")))
    out.append(_row("Amount", format_cents(wo.total_cents)))
    out.append(_line("Why", wo.get_reason_display()))
    out.append(_line("Citation", wo.citation))
    out.append(_line("Lien", wo.get_lien_display()))
    if wo.note:
        out.append(("normal", pdf.plain(wo.note[:1500])))
    out += [("normal", ""), ("normal", "**Charges**")]
    rows = info["rows"]
    for r in rows[:MAX_ROWS]:
        out.append(_row(pdf.plain(r["title"])[:60], format_cents(r["proposed_cents"])))
    out += _more(rows)
    out += [("normal", ""), ("normal", "**Status**")]
    out.append(
        (
            "normal",
            pdf.plain(
                f"Proposed by {display_name(wo.proposed_by)} on {_local(wo.created_at)}; "
                f"{info['status_label'].lower()}."
            ),
        )
    )
    if info["status"] == writeoffs.PROPOSED:
        out.append(
            (
                "small",
                "A board member other than the proposer approves it (Approval rules). Adopted "
                "at the meeting, the board member recording the outcome approves it, unless "
                "they proposed it or voted against it.",
            )
        )
    out.append(("small", _portal(_url("writeoff_detail", wo.pk))))
    return "The proposal · charges · status", out
