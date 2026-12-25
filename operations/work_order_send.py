"""Send Work Order to Vendor (owner 2026-11-30).

The work order as a PDF on the association's letterhead, emailed to the
vendor's address on record with the PDF attached. Each send is an
append-only ``WorkOrderSend`` (sending again after a change is a new row) and
an internal note on the work order's thread.

Two documents, decided by the data (0.60, owner 2026-12-02): while no
estimate is approved it is a **request for quote** (what, where, files, "do
not start work until you receive an authorized work order"); once a board
member approved one it is the **authorized work order** (the amount, not to
exceed, per the vendor's quote, approved by the board on its date; D150), sent
with the approved quote's file. A later authorization for a revised quote says
which send it replaces. Both carry the vendor and association blocks, the
vendor's contract, certificate of insurance and W-9 status (never a tax id),
invoicing and completion terms. The send records its mode and estimate.

Privacy: the PDF never carries the homeowner's name, email or phone unless
the sender ticks "Include the homeowner's name and phone for access"; the
audit then says they were included, never what they were. Audit events carry
ids only.

Who: whoever may set the vendor (``workorder.manage``: board and manager;
sending is administration, not a decision). Nobody sends a work order made
from their own request (D65).
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field

from django.core.mail import EmailMessage, get_connection
from django.core.mail.message import make_msgid
from django.core.mail.utils import DNS_NAME
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import conflicts, pdf, policy
from core.email import KIND_HEADER, mail_about
from core.money import format_cents
from core.policy import require
from core.scoping import system_access
from operations.models import OwnerRequest, WorkOrder, WorkOrderSend

KIND = "work_order"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


class SendError(ValueError):
    """A refusal with a message safe to show."""


def _requests(wo: WorkOrder) -> list[OwnerRequest]:
    with system_access("work order's requests"):
        return list(OwnerRequest.objects.filter(work_order=wo).select_related("lot"))


def _profile():
    from community.models import CommunityProfile

    return CommunityProfile.get()


def association_contact(profile=None) -> str:
    """How the vendor reaches the association: the letters contact the board
    set (an association address, never a person's)."""
    profile = profile or _profile()
    return (profile.letter_contact or profile.signin_help_contact or "").strip()


def reply_to(profile=None) -> list[str]:
    found = _EMAIL.search(association_contact(profile))
    return [found.group(0)] if found else []


def _where(wo: WorkOrder, reqs: list[OwnerRequest]) -> str:
    if wo.common_area_id:
        return str(wo.common_area)
    homes = sorted({r.lot.label for r in reqs if r.lot_id})
    return "; ".join(homes) or "To be confirmed with the association"


def _owner_lines(reqs: list[OwnerRequest]) -> list[str]:
    """Current owners of the homes this work order is about: name and phone
    (only when the sender asked for them)."""
    from community.models import ContactMethod, Ownership

    lot_ids = {r.lot_id for r in reqs if r.lot_id}
    if not lot_ids:
        return []
    lines = []
    with system_access("work order access contact"):
        owners = (
            Ownership.objects.active().filter(lot_id__in=lot_ids).select_related("person", "lot")
        )
        for o in owners:
            phones = [
                c.value
                for c in ContactMethod.objects.filter(person=o.person, kind="phone").order_by("pk")
            ]
            line = f"{o.person.display_name} ({o.lot.label})"
            if phones:
                line += f": {phones[0]}"
            lines.append(line)
    return lines


# --- What a send would be (0.60) ----------------------------------------------------------

RFQ = "rfq"
AUTHORIZED = "authorized"
MODE_LABELS = {RFQ: "request for quote", AUTHORIZED: "authorized work order"}
# Files sent with the email beyond this total are named in the PDF and the
# vendor asks the association for them (mail relays refuse large messages).
EMAIL_FILES_MAX_BYTES = 10 * 1024 * 1024
# The vendor's contract on the PDF (owner 2026-12-02: not printed). Work
# orders are not linked to contracts yet, so a contract of the vendor's may be
# unrelated to this work; switch on once a work order names its contract.
PRINT_CONTRACT_LINE = False


@dataclass
class Plan:
    """What "Send" would send now, decided by the data (never chosen by the
    sender): the work order with its approved estimate is the spending
    authorization (D150); without one it is a request for quote."""

    mode: str
    estimate: object = None  # the approved WorkOrderEstimate (authorized)
    approved_on: datetime.date | None = None
    pending: object = None  # a newer estimate waiting for approval
    quote: object = None  # the approved estimate's quote file (an Attachment)
    replaces: object = None  # the earlier authorized send this one revises
    files: list = field(default_factory=list)  # other files on the work order

    @property
    def authorized(self) -> bool:
        return self.mode == AUTHORIZED


def _clean(attachment) -> bool:
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    return scan_allows_download(current_scan(attachment))


def _quote_file(estimate):
    """The quote file recorded with ``estimate``: the newest file labelled
    "Quote" on the work order uploaded at or before it (record_estimate
    stores the file, then the estimate)."""
    from documents.attachments import attachments_for
    from operations.spending import QUOTE_LABEL

    with system_access("work order quote"):
        return (
            attachments_for(estimate.work_order)
            .filter(label=QUOTE_LABEL, uploaded_at__lte=estimate.created_at)
            .order_by("-uploaded_at", "-id")
            .first()
        )


def _quote_for(estimate):
    """``_quote_file`` when it passed the scan."""
    found = _quote_file(estimate)
    with system_access("work order quote"):
        return found if found is not None and _clean(found) else None


def quote_refused(estimate) -> bool:
    """The estimate's quote will never pass: malware was found, or there is no file."""
    from documents.attachments import current_scan
    from documents.models import ScanResult

    found = _quote_file(estimate)
    with system_access("work order quote"):
        return found is None or current_scan(found) == ScanResult.INFECTED


def _other_files(wo: WorkOrder) -> list:
    """Files on the work order other than quotes (a quote is the vendor's own
    and goes only with the authorization it belongs to), checked clean."""
    from documents.attachments import attachments_for
    from operations.spending import QUOTE_LABEL

    with system_access("work order files"):
        return [a for a in attachments_for(wo).exclude(label=QUOTE_LABEL) if _clean(a)]


def send_plan(wo: WorkOrder) -> Plan:
    from comms import mailhold
    from operations import spending

    approved = spending.approved_estimate(wo)
    latest = spending.latest_estimate(wo)
    pending = latest if latest is not None and latest != approved else None
    files = _other_files(wo)
    if approved is None:
        return Plan(RFQ, pending=pending, files=files)
    first = approved.approvals.order_by("created_at", "id").first()
    # One the vendor never got (held, then not sent) is not what this one replaces.
    sends = list(
        WorkOrderSend.objects.filter(work_order=wo, mode=AUTHORIZED).order_by("-sent_at", "-pk")
    )
    fates = mailhold.held_fate(s.held_message for s in sends if s.held_message)
    last_authorized = next((s for s in sends if fates.get(s.held_message) != "lost"), None)
    replaces = (
        last_authorized
        if last_authorized is not None and last_authorized.estimate_id != approved.pk
        else None
    )
    return Plan(
        AUTHORIZED,
        estimate=approved,
        approved_on=timezone.localdate(first.created_at) if first else None,
        pending=pending,
        quote=_quote_for(approved),
        replaces=replaces,
        files=files,
    )


def _coi_expiry(vendor):
    from documents.renewals import vendor_coi_expiry

    return vendor_coi_expiry(vendor)


def _w9_on_file(vendor) -> bool:
    from operations.vendor_onboarding import w9_on_file

    return w9_on_file(vendor)


def _not_asked(vendor) -> set[str]:
    """What this vendor's kind of work does not ask for, as for an online service."""
    from operations.vendor_onboarding import not_asked

    return not_asked(vendor)


def _contracts(vendor, today) -> list:
    """The vendor's approved contracts that cover today."""
    from operations.models import Contract

    rows = Contract.objects.filter(vendor=vendor, state="active").order_by("starts_on", "pk")
    return [c for c in rows if c.covers(today)]


def _day(value) -> str:
    return pdf.long_date(value)


def send_checks(wo: WorkOrder, plan: Plan | None = None) -> list[dict]:
    """What the sender should know before sending (shown on the send form;
    only an inactive vendor blocks, in ``send_to_vendor``). Vendor facts
    only: never a tax id, never an address."""
    vendor = wo.vendor
    if vendor is None:
        return []
    plan = plan or send_plan(wo)
    today = timezone.localdate()
    out = []
    if not vendor.active:
        out.append(
            {
                "key": "vendor_inactive",
                "tone": "danger",
                "text": f"{vendor.name} is not an active vendor: sending is blocked.",
            }
        )
    expires = _coi_expiry(vendor)
    spared = _not_asked(vendor)
    if "coi_gl" in spared:
        pass
    elif expires is None:
        out.append(
            {
                "key": "insurance_missing",
                "tone": "warning",
                "text": f"No certificate of insurance on file for {vendor.name}. The PDF asks "
                "for a current one before work starts.",
            }
        )
    elif expires < today:
        out.append(
            {
                "key": "insurance_expired",
                "tone": "warning",
                "text": f"{vendor.name}'s certificate of insurance expired on {_day(expires)}. "
                "The PDF asks for a current one before work starts.",
            }
        )
    elif wo.due_on and expires < wo.due_on:
        out.append(
            {
                "key": "insurance_ends_before_due",
                "tone": "warning",
                "text": f"{vendor.name}'s certificate of insurance ends on {_day(expires)}, "
                f"before the work is needed ({_day(wo.due_on)}).",
            }
        )
    if "w9" not in spared and not _w9_on_file(vendor):
        out.append(
            {
                "key": "w9_missing",
                "tone": "warning",
                "text": f"No W-9 on file for {vendor.name}. The PDF asks for one with the "
                "first invoice.",
            }
        )
    if plan.pending is not None and not plan.authorized:
        out.append(
            {
                "key": "estimate_pending",
                "tone": "warning",
                "text": f"The quote of {format_cents(plan.pending.amount_cents)} is waiting for "
                "a board member's approval, so this sends a request for quote: no amount is "
                "authorized. Once it is approved, send the authorized work order.",
            }
        )
    elif plan.pending is not None:
        out.append(
            {
                "key": "estimate_pending",
                "tone": "warning",
                "text": f"A revised quote of {format_cents(plan.pending.amount_cents)} is waiting "
                "for approval. This sends the authorization for the approved "
                f"{format_cents(plan.estimate.amount_cents)}; wait for the approval to "
                "authorize the new amount.",
            }
        )
    if plan.authorized and plan.quote is None:
        out.append(
            {
                "key": "quote_file_missing",
                "tone": "info",
                "text": "The approved quote's file is not attached (none has passed the scan).",
            }
        )
    return out


# --- The PDF -----------------------------------------------------------------------------


def _vendor_lines(vendor) -> list[str]:
    lines = []
    if (vendor.contact_name or "").strip():
        lines.append(f"Attn: {vendor.contact_name.strip()}")
    lines += [x.strip() for x in (vendor.address or "").splitlines() if x.strip()][:4]
    if (vendor.phone or "").strip():
        from core import phones

        lines.append(phones.display(vendor.phone.strip()))
    if (vendor.email or "").strip():
        lines.append(vendor.email.strip())
    return lines


def _file_name(attachment) -> str:
    return attachment.original_filename or f"File {attachment.pk}"


def _email_files(plan: Plan) -> tuple[list, list]:
    """(files sent with the email, files only named): the approved quote
    first, then the work order's other files, within the size limit."""
    sent, named, total = [], [], 0
    for attachment in ([plan.quote] if plan.quote is not None else []) + plan.files:
        if total + (attachment.size or 0) <= EMAIL_FILES_MAX_BYTES:
            sent.append(attachment)
            total += attachment.size or 0
        else:
            named.append(attachment)
    return sent, named


def work_order_pdf(
    wo: WorkOrder,
    *,
    include_owner_contact: bool = False,
    plan: Plan | None = None,
    attached: list | None = None,
) -> bytes:
    """The work order as the vendor gets it (0.60): a request for quote while
    no estimate is approved, the authorized work order once one is (D150).
    ``attached``: the files the email really carries (owner 2026-12-04,
    "Enclosures by letter"): only those are "attached to the email", a file
    that could not be read is "ask us for a copy"; None (the download) says
    which files go with the emailed copy, since this PDF carries none."""
    profile = _profile()
    reqs = _requests(wo)
    plan = plan or send_plan(wo)
    today = timezone.localdate()
    contact = pdf.plain(association_contact(profile))
    reach = contact or "the association"
    name, _lines = pdf.house_lines()
    vendor = wo.vendor
    heading = "Work order \u2014 authorized" if plan.authorized else "Request for quote"
    # House style (0.58.0): the letterhead, its other lines in the footer.
    paras: list = [*pdf.letterhead(), ("gap", ""), ("title", heading)]
    if plan.replaces is not None:
        when = _day(timezone.localdate(plan.replaces.sent_at))
        paras.append(("normal", f"**Revised \u2014 replaces WO-{wo.pk} dated {when}.**"))
    paras.append(
        (
            "normal",
            f"Work order **WO-{wo.pk}**   \u00b7   Issued **{_day(today)}**   \u00b7   "
            f"Priority **{wo.get_priority_display()}**",
        )
    )
    dates = []
    if wo.due_on:
        dates.append(f"Needed by **{_day(wo.due_on)}**")
    if wo.follow_up_on:
        dates.append(f"We will follow up on **{_day(wo.follow_up_on)}**")
    if dates:
        paras.append(("normal", "   \u00b7   ".join(dates)))
    paras.append(("gap", ""))
    if vendor is not None:
        paras.append(("normal", f"To: **{pdf.plain(vendor.name)}**"))
        paras += [("small", pdf.plain(line)) for line in _vendor_lines(vendor)]
    paras.append(("normal", f"From: **{pdf.plain(name)}**"))
    if contact:
        paras.append(("small", f"Questions and scheduling: {contact}"))
    paras += [("gap", ""), ("subheading", "Where"), ("normal", pdf.plain(_where(wo, reqs)))]
    owners = _owner_lines(reqs) if include_owner_contact else []
    if owners:
        paras.append(("normal", "For access, contact the homeowner:"))
        paras += [("normal", pdf.plain(line)) for line in owners]
    else:
        paras.append(("normal", "Contact the association to arrange access."))
    paras += [
        ("subheading", "What to do" if plan.authorized else "What we would like quoted"),
        ("normal", f"**{pdf.plain(wo.title)}**"),
    ]
    paras += pdf.paragraphs(pdf.plain((wo.description or "").strip()))
    if plan.authorized:
        estimate = plan.estimate
        amount = format_cents(estimate.amount_cents)
        quoted = f"per your quote received {_day(timezone.localdate(estimate.created_at))}"
        if estimate.note:
            quoted += f" (your reference: {pdf.plain(estimate.note)})"
        paras += [
            ("subheading", "Authorization"),
            ("para", f"Authorized amount: **{amount} (not to exceed)**, {quoted}."),
        ]
        if plan.approved_on:
            paras.append(("para", f"Approved by the board on {_day(plan.approved_on)}."))
        paras.append(
            (
                "para",
                f"Please contact us before doing any work that would cost more than {amount}. "
                "Work beyond the authorized amount without our written approval may not be "
                "paid.",
            )
        )
    else:
        paras.append(("subheading", "Your quote"))
        if plan.pending is not None:
            received = _day(timezone.localdate(plan.pending.created_at))
            paras.append(
                ("para", f"We have your quote received {received}; the board is reviewing it.")
            )
        else:
            paras.append(
                (
                    "para",
                    f"Please send a written quote to {reach}, with **WO-{wo.pk}** on it: the "
                    "price, what it includes, and when you could do the work.",
                )
            )
        paras.append(("para", "**Do not start work until you receive an authorized work order.**"))
    sent, named = _email_files(plan)
    if attached is not None:
        ids = {a.pk for a in attached}
        named = [a for a in sent if a.pk not in ids] + named
        sent = [a for a in sent if a.pk in ids]
    where = "attached to the email" if attached is not None else "sent with the emailed copy"
    if sent or named:
        paras.append(("subheading", "Files"))
        for attachment in sent:
            label = "Your quote: " if attachment is plan.quote else ""
            paras.append(("normal", f"{label}{pdf.plain(_file_name(attachment))} ({where})"))
        for attachment in named:
            paras.append(("normal", f"{pdf.plain(_file_name(attachment))} (ask us for a copy)"))
    spared = _not_asked(vendor) if vendor is not None else set()
    contracts = _contracts(vendor, today) if vendor is not None and PRINT_CONTRACT_LINE else []
    if vendor is not None and (contracts or not {"coi_gl", "w9"} <= spared):
        paras.append(("subheading", "Paperwork"))
        for contract in contracts:
            ends = f" to {_day(contract.ends_on)}" if contract.ends_on else ", no end date"
            paras.append(
                (
                    "normal",
                    f"Contract on file: {pdf.plain(contract.title)}, from "
                    f"{_day(contract.starts_on)}{ends}.",
                )
            )
        expires = _coi_expiry(vendor)
        if expires is not None and expires >= today:
            paras.append(
                ("normal", f"Certificate of insurance on file, valid through {_day(expires)}.")
            )
        elif "coi_gl" not in spared:
            paras.append(
                (
                    "normal",
                    "**Please send a current certificate of insurance before starting work.**",
                )
            )
        if _w9_on_file(vendor):
            paras.append(("normal", "W-9 on file."))
        elif "w9" not in spared:
            paras.append(("normal", "**Please send a W-9 with your first invoice.**"))
    if plan.authorized:
        paras += [
            ("subheading", "Invoicing"),
            (
                "para",
                f"Put **WO-{wo.pk}** on your invoice, itemize the labor and materials, and "
                f"send it to {reach}. One invoice per work order unless we agree otherwise.",
            ),
            ("subheading", "When the work is done"),
            (
                "para",
                "Let us know when the work is finished, with photos where they help. Tell us "
                "first if anything would change the price or the date.",
            ),
        ]
    paras += [
        ("subheading", "Questions"),
        ("para", f"Reply to the email this came with, or contact {reach}."),
    ]
    title = f"Work order WO-{wo.pk}" if plan.authorized else f"Request for quote WO-{wo.pk}"
    return pdf.render(paras, title=title)


def _role_label(actor) -> str:
    groups = policy.roles_for(actor).groups
    if policy.BOARD in groups:
        return "board member"
    if policy.MANAGER in groups:
        return "manager"
    return "staff"


def subject(wo: WorkOrder, plan: Plan) -> str:
    from core.site_name import short_name

    if not plan.authorized:
        what = f"Request for quote WO-{wo.pk}"
    elif plan.replaces is not None:
        what = f"Revised work order WO-{wo.pk}, authorized"
    else:
        what = f"Work order WO-{wo.pk}, authorized"
    return f"[{short_name()}] {what}: {wo.title}"[:200]


def button_label(plan: Plan, *, again: bool) -> str:
    """The send button follows the mode (0.60)."""
    if not plan.authorized:
        return "Send the request for quote again" if again else "Send request for quote"
    return "Send the authorized work order again" if again else "Send authorized work order"


def _body(wo: WorkOrder, profile, plan: Plan, files: list) -> str:
    from core.site_name import short_name

    contact = association_contact(profile)
    lines = ["Hello,", ""]
    if plan.authorized:
        amount = format_cents(plan.estimate.amount_cents)
        revised = "a revised " if plan.replaces is not None else ""
        lines += [
            f"Please find attached {revised}work order WO-{wo.pk}: {wo.title}, authorized up to "
            f"{amount} per your quote.",
            "",
            "The attached PDF says what to do, where, and by when. Please contact us before "
            f"doing any work beyond {amount}, and put WO-{wo.pk} on your invoice. Thank you.",
        ]
    else:
        lines += [
            f"Please find attached a request for quote, WO-{wo.pk}: {wo.title}.",
            "",
            "The attached PDF says what the work is and where. Please do not start until "
            "you receive an authorized work order from us. Thank you.",
        ]
    if files:
        lines += ["", "Also attached: " + ", ".join(_file_name(a) for a in files) + "."]
    if contact:
        lines += ["", f"Questions: {contact}"]
    lines += ["", f"-- \n{short_name()}"]
    return "\n".join(lines)


def _read(attachment) -> bytes | None:
    try:
        with attachment.file.open("rb") as handle:
            return handle.read()
    except (FileNotFoundError, OSError):
        return None


def clean_address(value: str) -> str:
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email

    value = (value or "").strip()
    try:
        validate_email(value)
    except ValidationError as exc:
        raise SendError("Enter a valid email address.") from exc
    return value[:254]


def may_save_email(actor, vendor) -> bool:
    """The "Save this email on the vendor's record" box: only when the vendor
    has no email and the sender may edit vendors (owner 2026-11-30)."""
    return (
        vendor is not None
        and not (vendor.email or "").strip()
        and policy.can(actor, "vendor.manage")
    )


def send_to_vendor(
    wo: WorkOrder,
    *,
    actor,
    include_owner_contact: bool = False,
    to_address: str = "",
    save_to_vendor: bool = False,
    request=None,
) -> WorkOrderSend:
    """Email the work order PDF to its vendor and record the send.

    ``to_address``: an address typed for this send (the vendor has none on
    record, or "Send to a different address"). ``save_to_vendor`` stores it
    as the vendor's email, only when the vendor has none and the sender may
    edit vendors; an email on record is never replaced from here."""
    require(actor, "workorder.manage")
    reqs = _requests(wo)
    conflicts.refuse_any(
        actor, reqs, area="request", action="work_order_send", request=request, error=SendError
    )
    vendor = wo.vendor
    if vendor is None:
        raise SendError("Choose a vendor first.")
    if not vendor.active:
        raise SendError(f"{vendor.name} is not an active vendor, so nothing was sent.")
    on_record = (vendor.email or "").strip()
    typed = clean_address(to_address) if (to_address or "").strip() else ""
    if save_to_vendor:
        if on_record:
            raise SendError(
                f"{vendor.name} already has an email on record; it is changed only on the "
                "vendor's page. Nothing was sent."
            )
        if not typed:
            raise SendError("Enter the email to save. Nothing was sent.")
        require(actor, "vendor.manage")
    address = typed or on_record
    if not address:
        raise SendError(f"No email on record for {vendor.name}. Enter an address to send it to.")
    if wo.state in ("completed", "cancelled"):
        raise SendError("This work order is closed; nothing was sent.")
    profile = _profile()
    plan = send_plan(wo)
    from documents.validation import download_filename

    files = []
    for attachment in _email_files(plan)[0]:
        content = _read(attachment)
        if content is not None:
            files.append((attachment, content))
    data = work_order_pdf(
        wo,
        include_owner_contact=include_owner_contact,
        plan=plan,
        attached=[a for a, _c in files],
    )
    message_id = make_msgid(idstring=f"wo{wo.pk}", domain=DNS_NAME)
    message = EmailMessage(
        subject(wo, plan),
        _body(wo, profile, plan, [a for a, _c in files]),
        None,
        [address],
        reply_to=reply_to(profile),
        connection=get_connection(fail_silently=False),
        headers={KIND_HEADER: "work_order", "Message-ID": message_id},
    )
    pdf_name = "work-order" if plan.authorized else "request-for-quote"
    message.attach(f"{pdf_name}-WO-{wo.pk}.pdf", data, "application/pdf")
    for attachment, content in files:
        message.attach(
            download_filename(attachment.original_filename, attachment.content_type),
            content,
            attachment.content_type,
        )
    from comms import mailhold

    last = mailhold.last_held()
    with mail_about(KIND, wo.pk):
        try:
            went = message.send()
        except Exception as exc:
            from core.email import send_failure_words

            raise SendError(
                f"The email could not be sent ({send_failure_words(exc)}); nothing was recorded."
            ) from exc
    # The vendor has it now: from here on nothing may keep the send from being recorded.
    refused = _save_address(vendor, typed, actor, request) if save_to_vendor else ""
    save_to_vendor = save_to_vendor and not refused
    from comms.bounces import address_hash

    held_id, held_kept = (None, False) if went else mailhold.held_about(f"{KIND}:{wo.pk}", last)
    typed_hash = address_hash(typed) if typed else ""
    with transaction.atomic():
        sent = WorkOrderSend.objects.create(
            work_order=wo,
            vendor=vendor,
            sent_by=actor,
            sent_by_role=_role_label(actor),
            included_owner_contact=include_owner_contact,
            typed_address=bool(typed),
            address_hash=typed_hash,
            saved_to_vendor=save_to_vendor,
            message_id=message_id[:200],
            mode=plan.mode,
            estimate=plan.estimate,
            held_message=held_id,
        )
        record_event(
            "work_order.sent_to_vendor",
            actor=actor,
            request=request,
            target=wo,
            metadata={
                "work_order_id": wo.pk,
                "vendor_id": vendor.pk,
                "send_id": sent.pk,
                "owner_contact_included": include_owner_contact,
                "typed_address": bool(typed),
                "address_hash": typed_hash,
                "saved_to_vendor": save_to_vendor,
                "mode": plan.mode,
                "estimate_id": plan.estimate.pk if plan.estimate is not None else None,
                "replaces_send_id": plan.replaces.pk if plan.replaces is not None else None,
                "quote_attached": any(a is plan.quote for a, _c in files),
                "files_attached": len(files),
            },
        )
    # Nothing handed over: the message hold before launch keeps it until a board member
    # lets it go. ``save_refused``: why the typed address was not saved on the vendor.
    # ``held_lost``: the hold could not keep it (too large, #619), so it has to be sent again.
    sent.held, sent.save_refused = not went, refused
    sent.held_lost = held_id is not None and not held_kept
    _thread_note(wo, vendor, plan, actor=actor, request=request, sent=sent)
    return sent


def _save_address(vendor, typed: str, actor, request) -> str:
    """Save the typed address on a vendor that still has none; else why not."""
    from operations import services
    from operations.models import Vendor

    try:
        with transaction.atomic():
            now = Vendor.objects.select_for_update().get(pk=vendor.pk)
            if (now.email or "").strip():
                return "someone added another one meanwhile."
            services.save_vendor(
                vendor=now, actor=actor, request=request, name=now.name, email=typed
            )
    except services.OperationsError as exc:
        return str(exc)
    vendor.email = typed
    return ""


def _thread_note(wo, vendor, plan: Plan, *, actor, request=None, sent=None) -> None:
    """An internal note on the work order's thread; never fails the send."""
    import contextlib

    from comms import threads

    what = "Authorized work order" if plan.authorized else "Request for quote"
    if not sent.held:
        note = f"{what} sent to vendor ({vendor.name})."
    elif sent.held_lost:
        note = f"{what} not sent to vendor ({vendor.name}): {HELD_LOST}"
    else:
        note = f"{what} for the vendor ({vendor.name}) waits in the message hold until launch."

    # The email went and the send is recorded; a note that cannot be posted
    # (thread access rules) never undoes that.
    with contextlib.suppress(threads.ThreadError):
        threads.post(
            "work_order",
            wo,
            body=note,
            internal=True,
            actor=actor,
            request=request,
        )


HELD_LOST = "the portal's message hold did not keep it. Send it again after launch."


def history(wo: WorkOrder):
    """The sends, newest first; ``fate`` says what became of one the hold before launch
    kept back ("waiting", "lost"), "" when it went out (#592)."""
    from comms import mailhold

    rows = list(WorkOrderSend.objects.filter(work_order=wo).select_related("vendor"))
    held = {s.held_message for s in rows if s.held_message}
    fates = mailhold.held_fate(held) if held else {}
    for s in rows:
        fate = fates.get(s.held_message, "")
        s.fate = "" if fate == "sent" else fate
    return rows
