"""Send Work Order to Vendor (owner 2026-11-30).

The work order as a PDF on the association's letterhead, emailed to the
vendor's address on record with the PDF attached. Each send is an
append-only ``WorkOrderSend`` (sending again after a change is a new row) and
an internal note on the work order's thread.

Privacy: the PDF never carries the homeowner's name, email or phone unless
the sender ticks "Include the homeowner's name and phone for access"; the
audit then says they were included, never what they were. Audit events carry
ids only.

Who: whoever may set the vendor (``workorder.manage``: board and manager;
sending is administration, not a decision). Nobody sends a work order made
from their own request (D65).
"""

from __future__ import annotations

import re

from django.core.mail import EmailMessage, get_connection
from django.core.mail.message import make_msgid
from django.core.mail.utils import DNS_NAME
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import conflicts, pdf, policy
from core.email import KIND_HEADER, mail_about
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


def _attachments(wo: WorkOrder) -> list[str]:
    try:
        from documents.attachments import attachments_for

        with system_access("work order files"):
            return [
                (a.label or getattr(a, "original_name", "") or f"File {a.pk}")
                for a in attachments_for(wo)
            ]
    except Exception:
        return []


def _estimate_lines(wo: WorkOrder) -> list[str]:
    """Budget line, estimate or not-to-exceed, where the work order has them
    (fields added by other releases are read only when present)."""
    lines = []
    for field, label in (
        ("category", "Budget line"),
        ("expense_category", "Budget line"),
        ("estimate_cents", "Estimate"),
        ("not_to_exceed_cents", "Not to exceed"),
    ):
        value = getattr(wo, field, None)
        if value in (None, ""):
            continue
        if field.endswith("_cents"):
            from core.money import format_cents

            value = format_cents(value)
        lines.append(f"{label}: **{pdf.plain(str(value))}**")
    return lines


def work_order_pdf(wo: WorkOrder, *, include_owner_contact: bool = False) -> bytes:
    profile = _profile()
    reqs = _requests(wo)
    head = [line for line in (profile.letterhead or "").splitlines() if line.strip()]
    paras: list = [*pdf.letterhead(head[0] if head else profile.legal_name)]
    paras += [("note", pdf.plain(line)) for line in head[1:]]
    paras += [
        ("gap", ""),
        ("title", f"Work order WO-{wo.pk}"),
        ("normal", f"Date: **{timezone.localdate():%B %-d, %Y}**"),
    ]
    if wo.vendor_id:
        paras.append(("normal", f"To: **{pdf.plain(wo.vendor.name)}**"))
    paras += [
        ("gap", ""),
        ("subheading", "What to do"),
        ("normal", f"**{pdf.plain(wo.title)}**"),
    ]
    for block in (wo.description or "").strip().split("\n\n"):
        if block.strip():
            paras.append(("normal", pdf.plain(block.strip())))
    paras.append(("normal", f"Priority: **{wo.get_priority_display()}**"))
    if wo.due_on:
        paras.append(("normal", f"Needed by: **{wo.due_on:%B %-d, %Y}**"))
    if wo.follow_up_on:
        paras.append(("normal", f"We will follow up on: **{wo.follow_up_on:%B %-d, %Y}**"))
    paras += [("gap", ""), ("subheading", "Where"), ("normal", pdf.plain(_where(wo, reqs)))]
    if include_owner_contact:
        owners = _owner_lines(reqs)
        if owners:
            paras.append(("normal", "For access, contact the homeowner:"))
            paras += [("normal", pdf.plain(line)) for line in owners]
    money = _estimate_lines(wo)
    if money:
        paras += [("gap", ""), ("subheading", "Spending"), *[("normal", m) for m in money]]
    files = _attachments(wo)
    if files:
        paras += [("gap", ""), ("subheading", "Files on record")]
        paras += [("normal", pdf.plain(name)) for name in files]
    paras += [
        ("gap", ""),
        ("subheading", "Questions and invoicing"),
        (
            "normal",
            f"Put **WO-{wo.pk}** on your invoice and send it to the association"
            + (
                f": {pdf.plain(association_contact(profile))}."
                if association_contact(profile)
                else "."
            ),
        ),
    ]
    return pdf.render(paras, title=f"Work order WO-{wo.pk}")


def _role_label(actor) -> str:
    groups = policy.roles_for(actor).groups
    if policy.BOARD in groups:
        return "board member"
    if policy.MANAGER in groups:
        return "manager"
    return "staff"


def _body(wo: WorkOrder, profile) -> str:
    from core.site_name import short_name

    contact = association_contact(profile)
    lines = [
        "Hello,",
        "",
        f"Please find attached work order WO-{wo.pk}: {wo.title}.",
        "",
        "The attached PDF says what to do, where, and by when. Please put "
        f"WO-{wo.pk} on your invoice.",
    ]
    if contact:
        lines += ["", f"Questions: {contact}"]
    lines += ["", f"-- \n{short_name()}"]
    return "\n".join(lines)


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
    data = work_order_pdf(wo, include_owner_contact=include_owner_contact)
    from core.site_name import short_name

    message_id = make_msgid(idstring=f"wo{wo.pk}", domain=DNS_NAME)
    message = EmailMessage(
        f"[{short_name()}] Work order WO-{wo.pk}: {wo.title}"[:200],
        _body(wo, profile),
        None,
        [address],
        reply_to=reply_to(profile),
        connection=get_connection(fail_silently=False),
        headers={KIND_HEADER: "work_order", "Message-ID": message_id},
    )
    message.attach(f"work-order-WO-{wo.pk}.pdf", data, "application/pdf")
    with mail_about(KIND, wo.pk):
        try:
            message.send()
        except Exception as exc:
            from core.email import send_failure_words

            raise SendError(
                f"The email could not be sent ({send_failure_words(exc)}); nothing was recorded."
            ) from exc
    if save_to_vendor:
        from operations import services

        services.save_vendor(
            vendor=vendor, actor=actor, request=request, name=vendor.name, email=typed
        )
    from comms.bounces import address_hash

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
            },
        )
    _thread_note(wo, vendor, actor=actor, request=request)
    return sent


def _thread_note(wo, vendor, *, actor, request=None) -> None:
    """An internal note on the work order's thread; never fails the send."""
    import contextlib

    from comms import threads

    # The email went and the send is recorded; a note that cannot be posted
    # (thread access rules) never undoes that.
    with contextlib.suppress(threads.ThreadError):
        threads.post(
            "work_order",
            wo,
            body=f"Work order sent to vendor ({vendor.name}).",
            internal=True,
            actor=actor,
            request=request,
        )


def history(wo: WorkOrder):
    return list(WorkOrderSend.objects.filter(work_order=wo).select_related("vendor"))
