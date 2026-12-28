"""Upload a bill, check what the portal read, save a draft invoice (D-BILL-READ).

Owner 2026-12-22: the portal reads a bill, a person checks it, and a coded
draft invoice goes to the board for approval, for any vendor's bill.

1. ``upload``: whoever may enter invoices (``invoice.enter``) uploads the
   bill. It goes through the normal upload checks and the malware scan and is
   kept privately as an ``Attachment`` of a ``BillReading``. Only when that
   scan is clean and AI is on is it read (``operations.bill_reader.read``).
   Otherwise the same page is filled in by hand, with the bill attached.
2. ``suggest``: the form's starting values. The vendor is matched by name to
   one already on the list and never created or changed here; the expense
   line and fund come from that vendor's own last invoices, else its contract.
3. ``warnings``: worked out again from what the person is about to save:
   payment details that differ from the vendor's record (a common fraud), and
   a bill that looks already entered. Each group needs its own confirmation.
4. ``confirm``: one transaction makes the draft invoice through
   ``operations.services.create_invoice`` and files the bill on it. Nothing is
   submitted, approved or paid here. The confirmed warnings are kept
   (``flags``) and shown to the board before it approves. From then on it
   is an invoice like one typed in: the same approvals, and a contract
   pre-approves it on the same terms (owner 2026-12-22): never one with a
   confirmed warning, uploaded or typed in (the ``bank_compare`` reminder,
   asked on every bill of a vendor paid by bank transfer, is not one).

Logs and audit carry ids, states, field names and warning keys, never a value
from the bill.
"""

from __future__ import annotations

import datetime
import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.text import single_line
from operations.bill_models import BillReading, BillState
from operations.bill_reader import BillRead, read
from operations.models import ApprovalDecision, Contract, Invoice, Vendor

log = logging.getLogger(__name__)

LABEL = "Bill"
ALLOWED = {"pdf", "png", "jpg", "jpeg"}
# Two same-amount invoices of one vendor this close together are one bill
# sent twice more often than two bills (a monthly bill is about 30 apart).
NEAR_DAYS = 10
CLAIM_DAYS = 45  # a member's own payment and the bill's date
MESSAGES = {
    BillState.AI_OFF: ("The bill is attached. AI reading is off, so enter the details by hand."),
    BillState.NOT_SCANNED: (
        "The bill is attached but has not passed its malware scan, so it was not read: enter "
        "the details by hand, or try again in a few minutes."
    ),
}
READ_FAILED = "The bill is attached but could not be read: enter the details by hand."

INFECTED = (
    "The bill's file did not pass its malware scan, so it can't be opened or entered: set it "
    "aside and ask the vendor for a new copy."
)

# Warning keys -> (group, the sentence the approver sees). Groups are what a
# person confirms: "payment" (who and where the money goes) and "duplicate".
PAYMENT, DUPLICATE = "payment", "duplicate"
APPROVER_WORDS = {
    "pay_to_address": "The bill asks for payment to an address that isn't on the vendor's record.",
    "pay_to_name": "The bill asks for payment to a different name than the vendor's.",
    "vendor_name": "The name on the bill doesn't match the vendor it was entered for.",
    "payment_change": "The bill says the vendor's payment details have changed.",
    "pay_to_unclear": "Who or where the bill asks to be paid could not be read clearly.",
    "address_unknown": "The vendor has no address on record to compare with the bill's.",
    "bank_details": "The bill prints bank or payment app details for the first time.",
    "vendor_changed": "The vendor's name, address or email on record was changed recently.",
    "unread": "The portal could not read this bill, so nothing on it was compared.",
    "email_phishing": "The email this bill came in had a warning.",
    "email_sender": "The bill was emailed from an address not known for the vendor.",
    "duplicate": "This bill looked like one already entered.",
    "service_posted": "The portal may already have entered this service's cost.",
}


class BillError(ValueError):
    """A refusal with a message safe to show."""


# --- Names and addresses ----------------------------------------------------------------------

_NOISE = frozenset(
    [
        "inc",
        "incorporated",
        "llc",
        "llp",
        "lp",
        "ltd",
        "co",
        "corp",
        "corporation",
        "company",
        "the",
    ]
)


def _words(name: str) -> tuple[str, ...]:
    name = unicodedata.normalize("NFKC", name or "").casefold()
    name = re.sub(r"[.'\u2019]", "", name)
    return tuple(w for w in re.findall(r"[^\W_]+", name) if w not in _NOISE)


def same_name(a: str, b: str) -> bool:
    return bool(_words(a)) and _words(a) == _words(b)


def similar_name(a: str, b: str) -> bool:
    """The same name, or one holding the whole of the other."""
    return same_name(a, b) or _close_name(a, b)


def _close_name(a: str, b: str) -> bool:
    """One name holds the whole of the other ("Green Lawns" and "Green Lawns
    of Lakeview"): offered as a guess, never taken as a match."""
    x, y = set(_words(a)), set(_words(b))
    small = min(x, y, key=len)
    return bool(small) and (x <= y or y <= x) and len("".join(small)) >= 5


def _vendor_names(vendor) -> list[str]:
    from operations.onboarding_models import VendorProfile

    names = [vendor.name]
    profile = VendorProfile.objects.filter(vendor=vendor).first()
    if profile:
        names += [profile.legal_name, profile.dba]
    return [n for n in names if n]


def match_vendor(name: str) -> tuple[Vendor | None, bool]:
    """(the vendor on the list, whether the name is the same). A close name
    counts only when it fits one vendor. Never creates one."""
    if not name:
        return None, False
    from operations.onboarding_models import VendorProfile

    also: dict[int, list[str]] = {}
    for vendor_id, legal, dba in VendorProfile.objects.values_list(
        "vendor_id", "legal_name", "dba"
    ):
        also[vendor_id] = [legal, dba]
    vendors = [(v, [v.name, *also.get(v.pk, [])]) for v in Vendor.objects.filter(active=True)]
    exact = [v for v, names in vendors if any(same_name(name, n) for n in names)]
    if exact:
        return (exact[0], True) if len(exact) == 1 else (None, False)
    close = [v for v, names in vendors if any(_close_name(name, n) for n in names)]
    return (close[0], False) if len(close) == 1 else (None, False)


_SHORT = {
    "street": "st", "avenue": "ave", "road": "rd", "drive": "dr", "lane": "ln", "court": "ct",
    "boulevard": "blvd", "place": "pl", "highway": "hwy", "parkway": "pkwy", "circle": "cir",
    "north": "n", "south": "s", "east": "e", "west": "w", "suite": "unit", "ste": "unit",
    "apartment": "unit", "apt": "unit", "pennsylvania": "pa",
}  # fmt: skip


def _address_key(text: str) -> list[str]:
    """Every word and number of an address, written one way. The country and
    the last four digits of a ZIP code are left out."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = re.sub(r"[.'\u2019]", "", text)
    text = re.sub(r"(?<=\d{5})-\d{4}(?!\d)", "", text)
    text = re.sub(r"\b(?:p\s?o|post office)\s*box\b|\bpob\b", "box", text)
    text = re.sub(r"\bunited states(?: of america)?\b|\busa\b", " ", text).replace("#", " unit ")
    return [_SHORT.get(w, w) for w in re.findall(r"[^\W_]+", text)]


def same_address(a: str, b: str) -> bool:
    """Whether two addresses are the same, word for word once usual short
    forms are written out. A bill's address is written by whoever sent it,
    so anything left over is a difference: a needless question costs a call,
    a missed one the payment. An address the board has approved once is known
    as that vendor writes it, so the question isn't asked again."""
    x = _address_key(a)
    return bool(x) and x == _address_key(b)


def _approved_bills(vendor) -> list[dict]:
    """What this vendor's bills said, for the invoices a board member
    approved (with any warning shown to them first)."""
    return [
        p or {}
        for p in BillReading.objects.filter(
            invoice__vendor=vendor,
            invoice__state__in=("approved", "paid"),
            invoice__approvals__decision=ApprovalDecision.APPROVE,
        )
        .distinct()
        .values_list("proposal", flat=True)[:50]
    ]


def known_addresses(vendor) -> list[str]:
    """Where this vendor is known to be paid: its record, its onboarding
    form, and earlier bills whose invoice the board approved."""
    from operations.onboarding_models import VendorProfile

    out = [vendor.address]
    out += VendorProfile.objects.filter(vendor=vendor).values_list("remit_address", flat=True)
    out += [p.get("pay_to_address") or "" for p in _approved_bills(vendor)]
    return [a for a in out if a and a.strip()]


# --- Duplicates (also used outside this page) ---------------------------------------------------


@dataclass(frozen=True)
class Duplicate:
    """Something already in the portal that looks like the same bill."""

    # "invoice", "claim", "topup", "booked" (a bank line) or "bill" (uploaded, not entered yet)
    kind: str
    pk: int
    text: str  # one plain sentence
    url: str
    certain: bool  # the same vendor and invoice number, or the very same file


def possible_duplicates(
    *,
    vendor=None,
    vendor_name: str = "",
    number: str = "",
    amount_cents: int | None = None,
    invoice_date: datetime.date | None = None,
    sha256: str = "",
    user=None,
    exclude_invoice_id: int | None = None,
    exclude_reading_id: int | None = None,
) -> list[Duplicate]:
    """What already looks like this bill: an invoice of the same vendor with
    the same number, or the same amount dated within ``NEAR_DAYS``; the same
    number and amount under another vendor; the same file; and a member's
    expense claim of the same amount for the same payee. Void and rejected
    invoices and declined or withdrawn claims never count. ``vendor`` may be
    None (then ``vendor_name`` finds claims). ``user``: claims are read as
    this person may see them (None: the portal's own check)."""
    out: list[Duplicate] = []
    seen: set[int] = set()
    invoices = Invoice.objects.exclude(state__in=("void", "rejected")).select_related("vendor")
    if exclude_invoice_id:
        invoices = invoices.exclude(pk=exclude_invoice_id)

    def add(inv, certain: bool, why: str) -> None:
        if inv.pk in seen:
            return
        seen.add(inv.pk)
        out.append(
            Duplicate(
                "invoice",
                inv.pk,
                f"Invoice {inv.number} from {inv.vendor.name}, "
                f"{format_cents(inv.amount_cents)}, dated {inv.invoice_date:%b} "
                f"{inv.invoice_date.day}, {inv.invoice_date.year}: {why}.",
                reverse("invoice_detail", args=[inv.pk]),
                certain,
            )
        )

    if sha256:
        _same_file(sha256, invoices, add, out, exclude_reading_id, user)
    from ledger.anomalies import normalized_number

    norm = normalized_number(number)
    if vendor is not None:
        # All of them, matched before any limit: an old duplicate counts too (#591).
        for inv in invoices.filter(vendor=vendor).order_by("-invoice_date", "-pk").iterator():
            if norm and normalized_number(inv.number) == norm:
                add(inv, True, "the same number")
            elif (
                amount_cents
                and invoice_date
                and inv.amount_cents == amount_cents
                and abs((inv.invoice_date - invoice_date).days) <= NEAR_DAYS
            ):
                add(inv, False, "the same amount, dated close to this one")
    if norm and amount_cents:
        for inv in invoices.filter(amount_cents=amount_cents).iterator():
            if normalized_number(inv.number) == norm:
                add(inv, False, "the same number and amount under another vendor")
    if vendor is not None:
        named = {d.pk for d in out if d.kind == "bill"} | {exclude_reading_id}
        out += _waiting_bills(vendor, norm, amount_cents, invoice_date, named, user)
    if amount_cents:
        names = _vendor_names(vendor) if vendor is not None else [vendor_name]
        out += _claims(names, amount_cents, invoice_date, user)
        from operations import service_topups

        out += service_topups.like_topups(names, amount_cents, invoice_date)
        out += _booked(names, amount_cents, invoice_date)
    return out


def _booked(names, cents: int, day) -> list[Duplicate]:
    """Payments the books have as an expense already, without a bill: a vendor that
    takes its money from the bank is paid before its bill arrives."""
    from ledger.bankfeeds import settle

    if day is None:
        return []
    return [
        Duplicate(
            "booked",
            line.pk,
            f"The bank paid {format_cents(cents)} on {line.posted_on:%b} {line.posted_on.day}, "
            f"{line.posted_on.year}, on a line with this vendor's name, and it is already an "
            "expense in the books: this bill may be paid.",
            reverse("books_coding"),
            False,
        )
        for line in settle.booked_lines(names, cents, day, days=CLAIM_DAYS)
    ]


def _own_url(reading, user) -> str:
    """The bill's page, or "" for someone it is closed to (#616). No ``user``: the
    portal's own check, shown to nobody by itself."""
    return "" if user is not None and _private_paper(reading, user) else check_url(reading)


def _same_file(sha256: str, invoices, add, out: list, exclude_reading_id, user) -> None:
    from documents.models import Attachment

    rows = Attachment.objects.filter(
        sha256=sha256,
        owner_type__in=(Invoice._meta.label_lower, BillReading._meta.label_lower),
    ).values_list("owner_type", "owner_id")
    ids: dict[str, set[str]] = {}
    for owner_type, owner_id in rows:
        ids.setdefault(owner_type, set()).add(owner_id)
    for inv in invoices.filter(pk__in=ids.get(Invoice._meta.label_lower, ())):
        add(inv, True, "the very same file is attached to it")
    waiting = open_bills().filter(pk__in=ids.get(BillReading._meta.label_lower, ()))
    for reading in waiting.exclude(pk=exclude_reading_id):
        out.append(
            Duplicate(
                "bill",
                reading.pk,
                "The very same file was uploaded before and is still waiting to be checked.",
                _own_url(reading, user),
                True,
            )
        )


def _waiting_bills(vendor, norm: str, amount_cents, day, skip: set, user) -> list[Duplicate]:
    """Uploaded bills of this vendor, read but not entered yet, with the same
    number, or the same amount and no date far from this one:
    entered from the upload, their own warnings count too."""
    from ledger.anomalies import normalized_number

    out = []
    names = _vendor_names(vendor)
    for reading in open_bills().exclude(pk__in=[pk for pk in skip if pk]):
        bill = bill_of(reading)
        number = bool(norm) and normalized_number(bill.invoice_number) == norm
        far = day and bill.invoice_date and abs((bill.invoice_date - day).days) > NEAR_DAYS
        if not number and (far or not amount_cents or bill.total_cents != amount_cents):
            continue
        if any(same_name(bill.vendor_name, n) for n in names):
            url = _own_url(reading, user)
            out.append(
                Duplicate(
                    "bill",
                    reading.pk,
                    f"An uploaded bill from {vendor.name} with the same "
                    f"{'number' if number else 'amount'} is still waiting to be checked"
                    + (": enter it from there." if url else ", by someone else on the board."),
                    url,
                    number,
                )
            )
    return out


def _claims(names: list[str], amount_cents: int, day, user) -> list[Duplicate]:
    from core.scoping import system_access
    from operations import reimbursements
    from operations.models import ReimbursementClaim

    def found(rows) -> list[Duplicate]:
        rows = rows.filter(amount_cents=amount_cents)
        if day:
            near = datetime.timedelta(days=CLAIM_DAYS)
            try:
                rows = rows.filter(spent_on__range=(day - near, day + near))
            except OverflowError:  # a mistyped year, such as 0001: nothing is near it
                return []
        rows = [
            c
            for c in rows
            if any(same_name(c.payee, n) or _close_name(c.payee, n) for n in names if n)
        ]
        states = reimbursements.states(rows) if rows else {}
        return [
            Duplicate(
                "claim",
                c.pk,
                f"Expense claim #{c.pk} for {format_cents(c.amount_cents)} paid to {c.payee}: a "
                "member may have paid this bill already.",
                reverse("reimbursement_detail", args=[c.pk]),
                False,
            )
            for c in rows
            if states[c.pk]["status"] not in ("declined", "withdrawn")
        ]

    if user is not None:
        return found(ReimbursementClaim.objects.for_user(user))
    with system_access("bill duplicate check"):
        return found(ReimbursementClaim.objects.all())


# --- Upload and reading -------------------------------------------------------------------------


def ai_unconfirmed() -> bool:
    """A key is saved, but nobody said it is a paid one (D-AI-PAID-KEY)."""
    from core import ai

    return bool(ai.api_key()) and not ai.paid_key()


def ai_ready() -> bool:
    from core import ai, ai_usage

    return ai.private_ready() and ai_usage.available()


def can_open(att) -> bool:
    """Whether the file may be shown (the same rule as every stored file)."""
    from documents.attachments import current_scan
    from documents.services import scan_allows_download

    return att is not None and scan_allows_download(current_scan(att))


def attachment(reading: BillReading):
    from documents.attachments import attachments_for

    return attachments_for(reading).filter(label=LABEL).order_by("id").first()


def open_bills():
    """Uploaded bills no one has entered or set aside yet, newest first."""
    return BillReading.objects.filter(invoice__isnull=True, set_aside_at__isnull=True)


def open_for(user):
    """The open bills this person may open (``for_user``)."""
    from comms.models import closed_paper_ids, own_noted_emails

    rows = open_bills()
    # Nearly always: nothing more to look up.
    if not closed_paper_ids(user) and not own_noted_emails(user):
        return rows
    return rows.exclude(pk__in=[r.pk for r in rows if _private_paper(r, user)])


def for_user(pk, user) -> BillReading | None:
    """The bill, for anyone who may enter invoices (the work is the
    association's, not the uploader's); None (a 404) for anyone else."""
    if not can(user, "invoice.enter"):
        return None
    rows = BillReading.objects.select_related("invoice", "created_by")
    reading = rows.filter(pk=pk).first()
    return None if reading is None or _private_paper(reading, user) else reading


def _private_paper(reading: BillReading, user) -> bool:
    """The very file is a paper of an executive session that the library keeps from this
    person (their own private matter, or they read none), so the bill is closed too.
    So is a bill from another file of the email that brought such a paper: the email
    is closed to them, and the bill's page shows its sender and links to it (#616).
    And one from an email that became an internal note about their own home (#703)."""
    from comms.models import InboundEmail, closed_paper_ids, own_noted_emails, own_paper_email
    from core.scoping import system_access
    from documents.models import DocumentVersion

    if reading.email_id is not None and reading.email_id in own_noted_emails(user):
        return True
    closed = closed_paper_ids(user)
    if not closed:
        return False
    file = attachment(reading)
    if (
        file is not None
        and DocumentVersion.objects.filter(document_id__in=closed, sha256=file.sha256).exists()
    ):
        return True
    if reading.email_id is None:
        return False
    with system_access("a bill's email that brought a private paper"):
        email = InboundEmail.objects.filter(pk=reading.email_id)
        return email.filter(own_paper_email(user, reading.email_id)).exists()


def bill_of(reading: BillReading) -> BillRead:
    return BillRead.from_json(reading.proposal if reading.state == BillState.READ else {})


def upload(
    uploaded,
    *,
    actor,
    request=None,
    reader=None,
    allowed=None,
    email_id=None,
    sender=None,
    made=None,
) -> BillReading:
    """Keep the bill and, when its scan is clean and AI is on, read it.
    Raises ``documents.services.DocumentError`` when the file is refused
    (nothing is kept then). ``reader``: tests pass a fake for
    ``operations.bill_reader.read``. ``allowed``: fewer kinds of file than
    ``ALLOWED``. ``made``: told of the reading in the transaction that keeps it.
    ``sender``: the member who sent it on, when the portal (SYSTEM)
    takes it from an email. With "Enter and submit clear bills" on (D-BILL-AUTO), a clear
    one is an invoice waiting for approval when this returns."""
    require(actor, "invoice.enter")
    from comms import inbox_documents
    from documents.attachments import attach

    said = inbox_documents.notice(email_id)
    if sender is None and said is not None and said.forwarded_by:
        # Opened from the Inbox by another: whoever sent it on still never approves it.
        sender = inbox_documents.sent_on_by(email_id)
    with transaction.atomic():
        reading = BillReading.objects.create(
            state=BillState.NOT_SCANNED,
            created_by=sender or _person(actor),
            email_id=email_id,
            email_sent_on=said is not None and said.forwarded_by is not None,
        )
        attach(
            reading,
            uploaded,
            actor=_person(actor),
            label=LABEL,
            allowed=allowed or ALLOWED,
            request=request,
        )
        if made is not None:
            made(reading)
    return _enter_if_clear(_read(reading, actor=actor, request=request, reader=reader))


def _person(actor):
    """Who to name on a record: nobody for the portal itself."""
    return None if actor is SYSTEM else actor


def _enter_if_clear(reading: BillReading) -> BillReading:
    from operations import bill_auto

    return bill_auto.enter_if_clear(reading)


def start(data: bytes, name: str, *, actor, request=None, reader=None) -> BillReading:
    """``upload`` for a file the portal already holds as bytes (another page
    found out it is a bill): the same permission, checks, scan and reading.
    The person goes on at ``check_url``."""
    return upload(SimpleUploadedFile(name, data), actor=actor, request=request, reader=reader)


def check_url(reading: BillReading) -> str:
    return reverse("invoice_bill", args=[reading.pk])


def read_again(reading: BillReading, *, actor, request=None, reader=None) -> BillReading:
    """Try once more after a scan that was late, a failure or AI being off."""
    require(actor, "invoice.enter")
    if reading.invoice_id or reading.set_aside_at:
        raise BillError("This bill is already dealt with.")
    if reading.state == BillState.READ:
        raise BillError("This bill has been read.")
    return _enter_if_clear(_read(reading, actor=actor, request=request, reader=reader))


def _read(reading: BillReading, *, actor, request, reader) -> BillReading:
    from core import ai
    from documents.attachments import current_scan
    from documents.models import ScanResult

    att = attachment(reading)
    proposal: dict = {}
    model = ""
    # Strictly clean: an unscanned file or a scanner error is never sent.
    if att is not None and current_scan(att) == ScanResult.INFECTED:
        state, message = BillState.NOT_SCANNED, INFECTED
    elif att is None or current_scan(att) != ScanResult.CLEAN:
        state, message = BillState.NOT_SCANNED, MESSAGES[BillState.NOT_SCANNED]
    elif not ai.private_ready():
        state, message = BillState.AI_OFF, MESSAGES[BillState.AI_OFF]
    else:
        try:
            with att.file.open("rb") as handle:
                data = handle.read(ai.MAX_BYTES + 1)
            bill = (reader or read)(data, att.original_filename)
        except ai.AIError as exc:
            state = BillState.FAILED
            message = f"{READ_FAILED} ({single_line(str(exc))[:100]})"[:200]
        except (OSError, ValueError):  # ValueError: an answer or a file nobody foresaw
            state, message = BillState.FAILED, READ_FAILED
        else:
            proposal, model = bill.as_json(), bill.model_name[:64]
            state, message = BillState.READ, ""
    names = ",".join(found_fields(proposal))
    # Only a bill still open and not read yet: another person may have entered
    # it meanwhile, and a slower try that failed never replaces a good reading
    # (its warnings would go with it).
    kept = (
        open_bills()
        .filter(pk=reading.pk)
        .exclude(state=BillState.READ)
        .update(
            state=state,
            proposal=proposal,
            fields_found=names[:300],
            model_name=model,
            message=message,
        )
    )
    reading.refresh_from_db()
    if not kept:
        return reading
    record_event(
        "invoice.bill_read",
        actor=_person(actor),
        request=request,
        target=reading,
        metadata={"state": state, "fields": names[:200], "model": model},
    )
    log.info("bill read", extra={"reading": reading.pk, "state": state, "fields": names})
    return reading


SHOWN = (
    "vendor_name",
    "invoice_number",
    "invoice_date",
    "due_date",
    "total_cents",
    "period_start",
    "period_end",
    "summary",
    "pay_to_name",
    "pay_to_address",
)


def found_fields(proposal: dict) -> list[str]:
    """The names (never the values) of what was read."""
    return [k for k in SHOWN if proposal.get(k)]


# --- What the form starts with --------------------------------------------------------------------


def _usual(vendor):
    """(expense line, fund) this vendor's invoices usually go to: the most
    used of the last five the board approved, the newest winning a tie."""
    rows = [
        (i.category, i.fund)
        for i in Invoice.objects.filter(vendor=vendor, state__in=("approved", "paid"))
        .select_related("category")
        .order_by("-invoice_date", "-pk")[:5]
        if i.category.active
    ]
    return max(rows, key=rows.count) if rows else (None, "")


def _contracts(vendor, day):
    return [c for c in Contract.objects.filter(vendor=vendor, state="active") if c.covers(day)]


def suggest(reading: BillReading) -> dict:
    """``initial`` values for the invoice form, ``from_bill`` and ``unclear``
    (field names to mark), ``why`` (field -> why it was suggested) and
    ``exact`` (the vendor's name is the same as the bill's)."""
    bill = bill_of(reading)
    out: dict = {"initial": {}, "from_bill": set(), "unclear": set(), "why": {}, "exact": False}
    if reading.state != BillState.READ:
        return out
    initial, why = out["initial"], out["why"]
    for field, value in (
        ("number", bill.invoice_number),
        ("invoice_date", bill.invoice_date),
        ("due_date", bill.due_date),
        ("amount_cents", bill.total_cents),
        ("description", bill.summary),
    ):
        initial[field] = value or None
        if value:
            out["from_bill"].add(field)
    if not bill.invoice_number and "invoice_number" not in bill.unclear and bill.invoice_date:
        initial["number"] = f"Bill {bill.invoice_date.isoformat()}"
        why["number"] = "The bill prints no number, so its date is used."
    for name, field in (
        ("vendor_name", "vendor"),
        ("invoice_number", "number"),
        ("invoice_date", "invoice_date"),
        ("due_date", "due_date"),
        ("total_cents", "amount_cents"),
    ):
        if name in bill.unclear and not initial.get(field):
            out["unclear"].add(field)
    vendor, out["exact"] = match_vendor(bill.vendor_name)
    if vendor is not None:
        initial["vendor"] = vendor.pk
        if out["exact"]:
            out["from_bill"].add("vendor")
        else:
            why["vendor"] = (
                f"The closest name on your vendor list. The bill says {bill.vendor_name}."
            )
        _suggest_books(vendor, bill, initial, why)
    months = _months_ahead(bill)
    if months:
        initial["covers_from"] = f"{bill.period_start:%Y-%m}"
        initial["covers_months"] = months
        out["from_bill"] |= {"covers_from", "covers_months"}
    return out


def _suggest_books(vendor, bill: BillRead, initial: dict, why: dict) -> None:
    category, fund = _usual(vendor)
    contracts = _contracts(vendor, bill.invoice_date or timezone.localdate())
    if len(contracts) == 1:
        initial["contract"] = contracts[0].pk
        why["contract"] = (
            "This vendor's only active contract: within its cap and the first for its period, the "
            "invoice is pre-approved, unless a warning sends it to the board. Clear it if the "
            "bill is for "
            "other work."
        )
    if category is not None:
        initial["category"], initial["fund"] = category.pk, fund
        why["category"] = (
            f"Where {vendor.name}'s last invoices went. Change it if this one differs."
        )
    elif len(contracts) == 1 and contracts[0].category.active:
        initial["category"] = contracts[0].category_id
        why["category"] = "The expense line of this vendor's contract."


def _months_ahead(bill: BillRead) -> int:
    """Months a cost paid ahead covers (a year's insurance): only a period of
    two months or more that runs past the bill's date; else 0."""
    start, end, day = bill.period_start, bill.period_end, bill.invoice_date
    if not (start and end and day) or end <= day:
        return 0
    # A policy from the 15th to the 15th a year later is 12 months, not 13.
    months = (end.year - start.year) * 12 + end.month - start.month
    if end.day >= start.day and (end + datetime.timedelta(days=1)).day == start.day:
        months += 1
    return months if 2 <= months <= 60 else 0


# --- Warnings -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Caution:
    key: str
    group: str
    text: str
    url: str = ""
    link: str = ""


PAY_TO = ("vendor_name", "pay_to_name", "pay_to_address", "payment_change", "bank_details")


def _payment_warnings(bill: BillRead, vendor) -> list[Caution]:
    out = []
    names = _vendor_names(vendor)
    approved = _approved_bills(vendor)
    for earlier in approved:
        names += [earlier.get("vendor_name") or "", earlier.get("pay_to_name") or ""]
    if bill.vendor_name and not any(same_name(bill.vendor_name, n) for n in names):
        out.append(
            Caution(
                "vendor_name",
                PAYMENT,
                f"The bill is from {bill.vendor_name}, but you chose {vendor.name}.",
            )
        )
    if (
        bill.pay_to_name
        and not same_name(bill.pay_to_name, bill.vendor_name)
        and not any(same_name(bill.pay_to_name, n) for n in names)
    ):
        out.append(
            Caution(
                "pay_to_name",
                PAYMENT,
                f"The bill asks for payment to {bill.pay_to_name}, not {vendor.name}.",
            )
        )
    known = known_addresses(vendor)
    if bill.pay_to_address and not known:
        out.append(
            Caution(
                "address_unknown",
                PAYMENT,
                f"The bill says to pay at {bill.pay_to_address}. {vendor.name} has no address on "
                "file to compare it with.",
                reverse("vendor_detail", args=[vendor.pk]),
                "Vendor's record",
            )
        )
    if (
        bill.pay_to_address
        and known
        and not any(same_address(bill.pay_to_address, a) for a in known)
    ):
        out.append(
            Caution(
                "pay_to_address",
                PAYMENT,
                f"The bill says to pay at {bill.pay_to_address}, which isn't the address on "
                f"{vendor.name}'s record ({single_line(known[0])}).",
                reverse("vendor_detail", args=[vendor.pk]),
                "Vendor's record",
            )
        )
    if bill.payment_change:
        out.append(
            Caution(
                "payment_change", PAYMENT, "The bill says the vendor's payment details changed."
            )
        )
    if any(key in bill.unclear for key in PAY_TO):
        # Printed but not readable is never treated as "not printed".
        out.append(
            Caution(
                "pay_to_unclear",
                PAYMENT,
                "The portal could not read clearly who or where the bill asks to be paid. Compare "
                f"the bill with {vendor.name}'s record.",
                reverse("vendor_detail", args=[vendor.pk]),
                "Vendor's record",
            )
        )
    if bill.bank_details:
        # Asked every time: the portal keeps no account number, so it can't
        # see a swapped one. Only the first is also a warning to the board.
        known_before = any(p.get("bank_details") for p in approved)
        out.append(
            Caution(
                "bank_compare" if known_before else "bank_details",
                PAYMENT,
                "The bill prints bank or payment app details. The portal doesn't keep them: "
                f"compare them with {vendor.name}'s last bill."
                if known_before
                else "The bill prints bank or payment app details, and no bill the board approved "
                f"from {vendor.name} had any.",
            )
        )
    return out


STRIPE = ("Stripe", "Stripe Payments", "Stripe Payments Company")


def goes_on_postgrids_page(*names: str) -> bool:
    """One of ``names`` is PostGrid's, whose mailings the portal invoices as they are
    sent: its bill is entered on PostGrid's own page, never as a second invoice."""
    from comms.print_mail import POSTGRID, PROVIDER_NAMES, enters_invoice, feature_on

    return (
        any(same_name(n, PROVIDER_NAMES[POSTGRID]) for n in names if n)
        and feature_on()
        and enters_invoice(POSTGRID)
    )


def _service_warning(vendor, printed_name: str = "", user=None) -> list[Caution]:
    """Costs the portal books by itself: the print-and-mail services'
    mailings and the card processor's fees."""
    from comms.print_mail import POSTGRID, PROVIDER_NAMES, enters_invoice

    names = [printed_name, vendor.name]
    if any(same_name(n, PROVIDER_NAMES[POSTGRID]) for n in names):
        if not enters_invoice(POSTGRID):
            return [
                Caution(
                    "service_posted",
                    DUPLICATE,
                    "The board said PostGrid is topped up in advance or not on the association's "
                    "account yet, so its bills are not the association's to enter.",
                )
            ]
        return [
            Caution(
                "service_posted",
                DUPLICATE,
                "The portal already enters an invoice for each PostGrid mailing. Use Enter "
                "PostGrid's monthly bill instead: it adds only the difference.",
                reverse("postgrid_bill"),
                "Enter PostGrid's monthly bill",
            )
        ]
    if any(same_name(n, p) for n in names for p in PROVIDER_NAMES.values()):
        return [
            Caution(
                "service_posted",
                DUPLICATE,
                "The portal already enters an invoice for each mailing sent through this service.",
            )
        ]
    if any(same_name(n, p) for n in names for p in STRIPE):
        return [
            Caution(
                "service_posted",
                DUPLICATE,
                "Stripe's fees already post to the books by themselves.",
            )
        ]
    from operations import service_invoices

    if service_invoices.entered_by_portal(vendor):
        # The manager enters bills but can't open that page.
        sees = user is not None and can(user, "system.service_costs")
        link = (reverse("service_costs"), "Outside service costs") if sees else ()
        return [
            Caution(
                "service_posted",
                DUPLICATE,
                "The portal enters this vendor's monthly bill by itself, from the vendor's own "
                "figures.",
                *link,
            )
        ]
    return []


def warnings(
    reading: BillReading, *, vendor, number: str, amount_cents, invoice_date, user
) -> list[Caution]:
    """Everything the person must confirm before saving these values."""
    bill, att = bill_of(reading), attachment(reading)
    out: list[Caution] = []
    if vendor is not None:
        out = _payment_warnings(bill, vendor) + _vendor_changed(vendor)
        out += _service_warning(vendor, bill.vendor_name, user)
    out += email_warnings(reading, vendor)
    if reading.state in (BillState.FAILED, BillState.NOT_SCANNED):
        # Whoever wrote the file can make reading it fail. (AI switched off is
        # the association's own choice, the same as typing an invoice in.)
        out.append(
            Caution(
                "unread",
                PAYMENT,
                "The portal could not read this bill. Compare who and where it asks to be paid "
                "with the vendor's record yourself.",
            )
        )
    for dup in possible_duplicates(
        vendor=vendor,
        vendor_name=bill.vendor_name,
        number=number,
        amount_cents=amount_cents,
        invoice_date=invoice_date,
        sha256=att.sha256 if att else "",
        user=user,
        exclude_reading_id=reading.pk,
    ):
        out.append(Caution("duplicate", DUPLICATE, dup.text, dup.url, "Open it"))
    return out


def email_warnings(reading: BillReading, vendor) -> list[Caution]:
    """A bill that came by email: the Inbox's phishing reasons, and a sender
    not known for this vendor (nor the board or manager sending it on)."""
    from comms import inbox_documents

    said = inbox_documents.notice(reading.email_id)
    if said is None:
        return []
    out = []
    link = (reverse("inbox_email", args=[reading.email_id]), "Open the email")
    if said.reasons:
        out.append(
            Caution(
                "email_phishing",
                PAYMENT,
                "Check the email this bill came in. " + " ".join(said.reasons),
                *link,
            )
        )
    if vendor is not None and said.forwarded_by is None:
        known = {(vendor.email or "").strip().casefold()}
        known |= inbox_documents.senders(
            BillReading.objects.filter(
                invoice__vendor=vendor,
                invoice__state__in=("approved", "paid"),
                invoice__approvals__decision=ApprovalDecision.APPROVE,
                email_id__isnull=False,
                email_sent_on=False,
            ).values_list("email_id", flat=True)
        )
        known.discard("")
        if said.address.casefold() not in known:
            out.append(
                Caution(
                    "email_sender",
                    PAYMENT,
                    f"The bill was emailed from {said.address}, which isn't an address the portal "
                    f"knows for {vendor.name}."
                    if said.address
                    else "The email this bill came in has no sender address that can be checked.",
                    *link,
                )
            )
    return out


def notes(reading: BillReading) -> list[str]:
    """What is worth knowing but needs no confirmation."""
    from comms import inbox_documents

    bill = bill_of(reading)
    out = list(bill.warnings)
    if reading.invoice_id and reading.confirmed_by_id is None:
        out.append("The portal entered and submitted this bill. Compare it with the file.")
    said = inbox_documents.notice(reading.email_id)
    if said is not None and said.forwarded_by:
        out.append(
            f"{said.forwarded_by} forwarded this bill by email. The portal can't check who sent "
            "it to them."
        )
    if bill.bank_details:
        out.append(
            "The bill prints bank or payment app details. The portal doesn't keep them, so it "
            "can't tell whether they changed. Compare them with the vendor's last bill before "
            "paying that way."
        )
    return out


def _vendor_changed(vendor) -> list[Caution]:
    """The record the bill is compared with was itself changed lately: also
    how a warning about a new address could be made to go away."""
    from audit.models import AuditEvent
    from community.rules import rule

    since = timezone.now() - datetime.timedelta(days=rule("anomaly.payee_change_days"))
    last = (
        AuditEvent.objects.filter(
            action__in=("vendor.saved", "vendor.onboarding_activated"),
            target_type="operations.vendor",
            target_id=str(vendor.pk),
            metadata__payee_changed=True,
            occurred_at__gte=since,
        )
        .order_by("-occurred_at")
        .first()
    )
    if last is None:
        return []
    day = timezone.localtime(last.occurred_at)
    return [
        Caution(
            "vendor_changed",
            PAYMENT,
            f"{vendor.name}'s name, address or email on record was changed on {day:%b} {day.day}, "
            f"{day.year}. Check that the change came from the vendor.",
            reverse("vendor_detail", args=[vendor.pk]),
            "Vendor's record",
        )
    ]


def same_number(vendor, number: str) -> Invoice | None:
    """An invoice that already has this vendor's number, whatever became of
    it: the number can't be used again."""
    if vendor is None or not number:
        return None
    return Invoice.objects.filter(vendor=vendor, number=number.strip()).first()


def token(found: list[Caution], group: str) -> str:
    """What a confirmation box stands for: these warnings and no others, so
    a box ticked for one vendor never covers another's."""
    texts = [f"{w.key}|{w.text}" for w in found if w.group == group]
    return hashlib.sha256("\n".join(texts).encode()).hexdigest()[:24] if texts else ""


# --- Confirm or set aside -------------------------------------------------------------------------


def file_copy(reading: BillReading):
    from documents.attachments import current_scan
    from documents.models import ScanResult

    att = attachment(reading)
    if att is None or current_scan(att) == ScanResult.INFECTED:
        raise BillError("The bill's file is not available: upload the bill again.")
    try:
        with att.file.open("rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise BillError("The bill's file is not available: upload the bill again.") from exc
    return SimpleUploadedFile(att.original_filename, data, content_type=att.content_type)


def confirm(
    reading: BillReading, *, confirmed: dict, actor, request=None, sender=None, **fields
) -> Invoice:
    """The draft invoice a person checked, with the bill filed on it.
    The portal (SYSTEM) enters a clear one itself, for ``sender``, who
    uploaded or sent the bill on (``operations.bill_auto``).
    ``confirmed``: group -> the token of the box they ticked. Refused when a
    warning that applies now was not among those they confirmed."""
    from core.locks import lock
    from documents.add_document import record_saved
    from documents.attachments import attach
    from documents.services import DocumentError
    from operations import services

    require(actor, "invoice.enter")
    upload_copy = file_copy(reading)
    with transaction.atomic():
        # One bill at a time (key 0 is no bill's), so two people can't enter the
        # same one side by side, for one vendor or two, before the other's shows.
        lock(BillReading, 0)
        reading = BillReading.objects.select_for_update().get(pk=reading.pk)
        if reading.invoice_id or reading.set_aside_at:
            raise BillError("This bill is already dealt with.")
        if goes_on_postgrids_page(bill_of(reading).vendor_name, fields["vendor"].name):
            raise BillError(
                "The portal already entered an invoice for each PostGrid mailing. Enter this "
                "bill on Paper mail, PostGrid's monthly bill: it adds only the difference."
            )
        found = warnings(
            reading,
            vendor=fields["vendor"],
            number=fields["number"],
            amount_cents=fields["amount_cents"],
            invoice_date=fields["invoice_date"],
            user=_person(actor),
        )
        _must_be_confirmed(found, confirmed)
        invoice = services.create_invoice(actor=actor, sender=sender, request=request, **fields)
        try:
            attach(invoice, upload_copy, actor=_person(actor), label=LABEL, request=request)
        except DocumentError as exc:
            raise BillError(str(exc)) from exc
        reading.invoice = invoice
        reading.flags = ",".join(sorted({w.key for w in found}))
        reading.confirmed_by, reading.confirmed_at = _person(actor), timezone.now()
        reading.save(update_fields=["invoice", "flags", "confirmed_by", "confirmed_at"])
        record_event(
            "invoice.bill_confirmed",
            actor=_person(actor),
            request=request,
            target=invoice,
            metadata={"reading_id": reading.pk, "warnings": reading.flags},
        )
        record_saved(reading, actor=_person(actor), request=request)
    return invoice


def _must_be_confirmed(found: list[Caution], confirmed: dict) -> None:
    for group in (PAYMENT, DUPLICATE):
        need = token(found, group)
        if need and confirmed.get(group) != need:
            raise BillError("Read the warnings and check the box for each before saving.")


# --- Typed in by hand -----------------------------------------------------------------------------


def typed_warnings(*, vendor, number: str, amount_cents, invoice_date, user) -> list[Caution]:
    """What applies to an invoice typed in by hand too (owner 2026-12-22): it
    looks already entered, or the vendor's record was changed lately. Nobody
    types the address a bill prints, so that is only compared on an upload."""
    if vendor is None or same_number(vendor, number):
        return []  # a number used before is refused outright
    out = _vendor_changed(vendor) + _service_warning(vendor, user=user)
    for dup in possible_duplicates(
        vendor=vendor,
        number=number,
        amount_cents=amount_cents,
        invoice_date=invoice_date,
        user=user,
    ):
        out.append(Caution("duplicate", DUPLICATE, dup.text, dup.url, "Open it"))
    return out


def enter_by_hand(*, confirmed: dict, actor, request=None, **fields) -> Invoice:
    """A draft invoice typed in by a person. Refused when a warning that
    applies now was not among those they confirmed, as for a bill."""
    from core.locks import lock
    from operations import services

    require(actor, "invoice.enter")
    with transaction.atomic():
        lock(BillReading, 0)  # one entry at a time, uploaded or typed (see confirm)
        found = typed_warnings(
            vendor=fields["vendor"],
            number=fields["number"],
            amount_cents=fields["amount_cents"],
            invoice_date=fields["invoice_date"],
            user=actor,
        )
        _must_be_confirmed(found, confirmed)
        invoice = services.create_invoice(actor=actor, request=request, **fields)
        if found:
            note_warnings(invoice, {w.key for w in found}, actor=actor, request=request)
    return invoice


def note_warnings(invoice, keys, *, actor, request=None) -> None:
    """Keep the warnings (``APPROVER_WORDS``) a person went past when entering
    an invoice: whoever approves it is told."""
    invoice.entry_flags = ",".join(sorted(keys))
    invoice.save(update_fields=["entry_flags"])
    record_event(
        "invoice.warnings_confirmed",
        actor=actor,
        request=request,
        target=invoice,
        metadata={"warnings": invoice.entry_flags},
    )


def grouped(found: list[Caution], confirmed: dict) -> list[dict]:
    """The warnings as the page shows them: one box to check per group, still
    checked when the person confirmed these very warnings."""
    return [
        {
            "group": group,
            "rows": [w for w in found if w.group == group],
            "token": token(found, group),
            "checked": confirmed.get(group) == token(found, group),
        }
        for group in (PAYMENT, DUPLICATE)
        if any(w.group == group for w in found)
    ]


def set_aside(reading: BillReading, *, actor, request=None, filed=False) -> BillReading:
    """Not entered (a duplicate, not a bill): off the list, the file kept.
    ``filed``: PostGrid's, entered with its month instead."""
    require(actor, "invoice.enter")
    with transaction.atomic():
        reading = BillReading.objects.select_for_update().get(pk=reading.pk)
        if reading.invoice_id or reading.set_aside_at:
            raise BillError("This bill is already dealt with.")
        reading.set_aside_by, reading.set_aside_at = actor, timezone.now()
        reading.filed_with_month = filed
        reading.save(update_fields=["set_aside_by", "set_aside_at", "filed_with_month"])
        action = "invoice.bill_filed" if filed else "invoice.bill_set_aside"
        record_event(action, actor=actor, request=request, target=reading)
        if filed:  # the email it came in says so, and its file isn't filed twice (#616)
            from documents.add_document import record_saved

            record_saved(reading, actor=actor, request=request)
    return reading


# --- On the invoice -------------------------------------------------------------------------------


def reading_of(invoice) -> BillReading | None:
    return BillReading.objects.select_related("confirmed_by").filter(invoice=invoice).first()


def approver_warnings(invoice) -> list[tuple[str, str]]:
    """(key, sentence) for the board, on the invoice before it approves."""
    return warnings_from(invoice, reading_of(invoice))


def warnings_from(invoice, reading: BillReading | None) -> list[tuple[str, str]]:
    """``approver_warnings``, with what was read on the bill already in hand."""
    from core.people import display_name

    if reading is None:
        flags, by, what = invoice.entry_flags, invoice.entered_by, "invoice"
    else:
        flags, by, what = reading.flags, reading.confirmed_by, "bill"
    if not flags:
        return []
    who = display_name(by)
    return [
        (f"bill_{key}", f"{APPROVER_WORDS[key]} {who} confirmed it when entering the {what}.")
        for key in flags.split(",")
        if key in APPROVER_WORDS
    ]


UNREAD = (
    "The portal could not read this bill, so nothing on it was compared with the vendor's record. "
    "Open the file and check who it asks to pay, and where."
)


def bill_view(invoice) -> dict | None:
    """What the portal read on the bill beside what was entered, for the
    people who approve it."""
    reading = reading_of(invoice)
    if reading is None:
        return None
    if reading.state != BillState.READ:
        return {"bill": None, "amount_differs": False, "notes": [UNREAD]}
    bill = bill_of(reading)
    return {
        "bill": bill,
        "amount_differs": bill.total_cents is not None and bill.total_cents != invoice.amount_cents,
        "notes": notes(reading),
    }


def my_items(user) -> list:
    """Bills uploaded and not entered yet (whoever enters invoices)."""
    from core.my_items import Item

    if not open_bills().exists():
        return []
    waiting = open_for(user).count()
    if not waiting:
        return []
    one = waiting == 1
    return [
        Item(
            "Invoices",
            f"{waiting} uploaded bill{'' if one else 's'} to check",
            f"Check what the portal read and save {'it' if one else 'each'} as a draft invoice.",
            reverse("invoices") + "#bills",
            "warning",
            nav="invoices",
            icon="receipt",
        )
    ]
