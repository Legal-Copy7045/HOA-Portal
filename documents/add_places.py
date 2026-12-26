"""Where an added document can go, and what each form opens filled in with
(D-ADD-DOC). One row per place: the portal's own form, the permission that
form asks for, the file types it takes, and the kinds of document it is
suggested for. The person picks; this module never saves a record, except
the three places whose form starts from its own reading of the file (bills,
the association's insurance policies, bank statements), where ``open_place``
hands the file to that reader exactly as if it had been uploaded there."""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from django.http import Http404
from django.urls import reverse
from django.utils.dateparse import parse_date as _iso

from core import features
from core.policy import can
from documents.add_document import (
    ALLOWED,
    BANK_FILES,
    PICTURES_AND_PDF,
    TABLES,
    AddError,
    _own,
    for_user,
    hand_over,
)
from documents.models import AddedDocument, Category, Visibility
from documents.services import scan_allows_download

LIBRARY = ALLOWED - BANK_FILES
FROM_FILE = "From your file: check this."


@dataclass(frozen=True)
class Place:
    key: str
    label: str  # "A vendor's bill"
    opens: str  # what agreeing does, in one sentence
    button: str
    page: str  # URL name of the form (its optional feature must be on)
    permissions: tuple[str, ...]
    kinds: tuple[str, ...]  # core.ai.SORT_KINDS this place is suggested for
    types: frozenset[str] = LIBRARY
    asks: str = ""  # a choice made before the form opens
    asks_label: str = ""


PLACES = (
    Place(
        "bill",
        "A vendor's bill",
        "Reads the bill and opens a draft invoice, filled in and checked for changed payment "
        "details and duplicates. From then on everyone who enters invoices sees the bill. The "
        "board approves it as usual.",
        "Fill in the invoice",
        "invoice_bill_upload",
        ("invoice.enter",),
        ("bill",),
        PICTURES_AND_PDF,
    ),
    Place(
        "contract",
        "A contract with a vendor",
        "Opens Enter a contract, filled in, and keeps the signed file. With Renewals on, its "
        "renewal date and notice period too. Another board member approves it as usual.",
        "Fill in the contract",
        "contracts",
        ("contract.manage", "renewals.record"),
        ("contract",),
    ),
    Place(
        "quote",
        "A vendor's quote",
        "Opens the work order's estimate, filled in with the amount and the quote attached, for "
        "a board member to approve.",
        "Fill in the estimate",
        "work_orders",
        ("workorder.manage",),
        ("quote",),
        PICTURES_AND_PDF,
        "work_order",
        "Which work order is it for?",
    ),
    Place(
        "policy",
        "The association's insurance policy",
        "Reads the declarations page and opens Record a policy, filled in. Renewals then "
        "reminds the board before it ends.",
        "Fill in the policy",
        "renewal_policy_new",
        ("renewals.record",),
        ("insurance_policy",),
        PICTURES_AND_PDF,
        "renews",
        "Is it a new policy, or the next term of one you have?",
    ),
    Place(
        "certificate",
        "A vendor's insurance certificate",
        "Opens that vendor's insurance page, filled in with the date it expires. Renewals then "
        "reminds the board before that date.",
        "Fill in the certificate",
        "renewal_vendor",
        ("renewals.record",),
        ("insurance_certificate",),
        LIBRARY,
        "vendor",
        "Which vendor is insured?",
    ),
    Place(
        "statement",
        "A bank statement",
        "Starts a statement import. You check every line before anything is added to the books.",
        "Start the import",
        "bank_import_review",
        ("bank_feed.import",),
        ("bank_statement",),
        frozenset({"pdf"}) | TABLES | BANK_FILES,
        "account",
        "Which bank account is it for?",
    ),
    Place(
        "letter",
        "A letter from an owner or resident",
        "Opens a request for that home in the Inbox, filled in, with the letter attached. The "
        "person who wrote can follow it on the portal.",
        "Fill in the request",
        "added_letter",
        ("request.manage", "inbox.act"),
        ("owner_letter",),
        PICTURES_AND_PDF | {"docx", "txt"},
    ),
    Place(
        "arc",
        "A request to change a home (ARC)",
        "Opens an architectural (ARC) request for that home, filled in, with the paper attached. "
        "The review clock starts only when a board member or ARC reviewer marks it received "
        "complete.",
        "Fill in the ARC request",
        "added_arc",
        ("arc.intake", "inbox.act"),
        ("arc_request",),
        PICTURES_AND_PDF | {"docx", "txt"},
    ),
    Place(
        "task",
        "An official or legal notice",
        "Opens a board task, filled in with the deadline and the notice attached. You choose "
        "whether to email the board about it.",
        "Fill in the task",
        "tasks",
        ("task.manage",),
        ("official_notice",),
    ),
    Place(
        "library",
        "A document to keep",
        "Opens the document library's upload form, filled in. Only the board and manager see "
        "it, unless you choose otherwise.",
        "Fill in the details",
        "documents",
        ("document.manage",),
        ("governing_document", "minutes", "other"),
    ),
)
BY_KEY = {p.key: p for p in PLACES}
# For an email these are made by the Inbox's "Make it a new item", which keeps
# the sender's own words, their confirmed identity and every file: the place,
# and the kind of item there (comms.inbox_ui.NEW_KINDS).
FROM_THE_EMAIL = {"letter": "request", "arc": "arc"}


def place_of(kind: str) -> Place | None:
    """The place a kind of document (core.ai.SORT_KINDS) is suggested for."""
    return next((p for p in PLACES if kind in p.kinds), None)


def sent_to_ai(place: Place, added) -> bool:
    """Opening this place has the file read by Gemini (again). Said to a
    person who chose to file it by hand, before they press the button."""
    from core import ai

    if place.key == "bill":
        return ai.private_ready()
    reads = place.key == "policy" or (place.key == "statement" and added.ext == "pdf")
    return reads and ai.papers_ready()


def cannot_read(place: Place, added) -> bool:
    """A PDF statement while papers aren't sent to Gemini: its import would refuse the file."""
    from core import ai

    return place.key == "statement" and added.ext == "pdf" and not ai.papers_ready()


def allowed(place: Place, user, request=None) -> bool:
    """The form behind this place is one this person may use now."""
    return all(can(user, p) for p in place.permissions) and features.url_name_enabled(
        place.page, request
    )


def places_for(added, user, request=None) -> list[Place]:
    """The places this file can go, of those the person may use. An email
    from an owner becomes an item on its own page, in the sender's words."""
    return [
        p
        for p in PLACES
        if added.ext in p.types
        and allowed(p, user, request)
        and not (added.email_id is not None and p.key in FROM_THE_EMAIL)
    ]


def suggested(added, user, request=None) -> Place | None:
    """The place for what the reading said it is, when this person may use it."""
    return next((p for p in places_for(added, user, request) if added.suggested in p.kinds), None)


def current(added, user, request=None) -> Place | None:
    """The place the person picked, else the suggested one."""
    if added.place:
        place = BY_KEY.get(added.place)
        return place if place in places_for(added, user, request) else None
    return suggested(added, user, request)


def choose(added, key: str, *, actor, request=None) -> Place:
    """The person says where it goes; nothing is filed yet."""
    _own(added, actor)
    place = BY_KEY.get(key)
    if place is None or place not in places_for(added, actor, request):
        raise AddError("Choose one of the places in the list.")
    AddedDocument.objects.filter(pk=added.pk, state__in=AddedDocument.OPEN).update(
        place=place.key, state=AddedDocument.State.CHOOSE
    )
    added.place, added.state = place.key, AddedDocument.State.CHOOSE
    return place


# --- Matching what was read with the portal's own records ----------------------------------


def _name_key(name: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", (name or "").casefold()).split())


def vendors_named(name: str) -> list:
    """Every vendor on file with this name ("Acme, Inc." is "Acme"), active
    or not; a legal or trade name counts too. Never a close guess."""
    from operations import bills
    from operations.models import Vendor
    from operations.onboarding_models import VendorProfile

    if not name:
        return []
    also: dict[int, list[str]] = {
        vendor_id: names
        for vendor_id, *names in VendorProfile.objects.values_list("vendor_id", "legal_name", "dba")
    }
    return [
        v
        for v in Vendor.objects.all()
        if any(bills.same_name(name, n) for n in (v.name, *also.get(v.pk, ())) if n)
    ]


def match_vendor(name: str):
    """The one vendor on file with this name, or None."""
    found = vendors_named(name)
    return found[0] if len(found) == 1 else None


def match_project_type(words: str) -> str:
    """The board's own type of project that was meant ("fence", "Fences and
    walls"), or ""."""
    from arc.services import active_project_types

    def stems(text: str) -> set[str]:  # "Fence" is meant by "Fences and walls"
        return {re.sub(r"(?<=\w{3})s$", "", w) for w in _name_key(text).split()}

    said = stems(words)
    names = [t.name for t in active_project_types()]
    same = [n for n in names if _name_key(n) == _name_key(words)]
    near = [n for n in names if said and said <= stems(n)]
    found = same or near
    return found[0] if len(found) == 1 else ""


def match_owner(name: str, lot):
    """The one owner of ``lot`` with this name; a login isn't needed."""
    from community.models import Ownership
    from core.scoping import system_access

    key = _name_key(name)
    if not key or lot is None:
        return None
    with system_access("owner named on an ARC request"):
        found = {
            o.person_id: o.person
            for o in Ownership.objects.active().filter(lot=lot).select_related("person")
            if _name_key(o.person.display_name) == key
        }
    return next(iter(found.values())) if len(found) == 1 else None


def match_home(added, user):
    from community.home_picker import HomeNotFound, resolve
    from community.models import Lot

    try:
        return resolve(added.details.get("home_address", ""), Lot.objects.for_user(user))
    except HomeNotFound:
        return None


def match_person(added, user, lot):
    """Someone at that home whose name is the one on the letter."""
    from community.models import Person

    name = _name_key(added.details.get("person", ""))
    if not name or lot is None:
        return None
    from core.policy import roles_for

    found = [
        p
        for p in Person.objects.for_user(user).filter(merged_into__isnull=True, user__isnull=False)
        if _name_key(p.display_name) == name
    ]
    found = [p for p in found if lot.pk in _homes(roles_for(p.user))]
    return found[0] if len(found) == 1 else None


def _homes(roles) -> frozenset[int]:
    return roles.owned_lot_ids | roles.authorized_lot_ids | roles.tenant_lot_ids


def options(place: Place, added) -> tuple[list[tuple[str, str]], str]:
    """The choices of ``place.asks`` (value, words) and the one that fits
    what was read ("" when none does: the person picks)."""
    if place.asks == "vendor":
        from operations.models import Vendor

        match = match_vendor(added.details.get("company", ""))
        rows = [(str(v.pk), v.name) for v in Vendor.objects.filter(active=True)]
        chosen = str(match.pk) if match is not None and match.active else ""
        return [("", "Choose the vendor"), *rows], chosen
    if place.asks == "work_order":
        from operations.models import WorkOrder

        rows = [
            (str(w.pk), f"WO-{w.pk}: {w.title}")
            for w in WorkOrder.objects.exclude(state__in=["closed", "cancelled"]).order_by("-pk")
        ]
        match = match_vendor(added.details.get("company", ""))
        theirs = (
            list(
                WorkOrder.objects.exclude(state__in=["closed", "cancelled"])
                .filter(vendor=match)
                .values_list("pk", flat=True)[:2]
            )
            if match is not None
            else []
        )
        return [("new", "A new work order"), *rows], str(theirs[0]) if len(theirs) == 1 else ""
    if place.asks == "account":
        from ledger.bankfeeds.services import connections

        rows = [(str(c.pk), c.label) for c in connections()]
        if not rows:
            return [], ""
        return [("", "Choose the account"), *rows], rows[0][0] if len(rows) == 1 else ""
    if place.asks == "renews":
        from documents.models import InsurancePolicy

        rows = [
            (str(p.pk), f"Next term of {p.get_kind_display()} ({p.carrier}), ends {p.ends_on}")
            for p in InsurancePolicy.objects.filter(renewed_by__isnull=True)
        ]
        return [("new", "A new policy"), *rows], ""
    return [], ""


# --- Opening the form ----------------------------------------------------------------------


def with_added(url: str, added) -> str:
    return f"{url}?added={added.pk}"


def open_place(added, choice: str = "", *, actor, request=None) -> str:
    """The address of the form for the place the person agreed to, opened
    with this file. Raises AddError with what is missing."""
    _own(added, actor)
    place = current(added, actor, request)
    if place is None:
        raise AddError("Choose what it is first.")
    if not scan_allows_download(added.scan_result):
        raise AddError("The file has not passed its malware scan yet. Try the scan again first.")
    if place.asks:
        rows, _match = options(place, added)
        if choice not in {value for value, _words in rows if value}:
            raise AddError(place.asks_label)
    if added.place != place.key:
        choose(added, place.key, actor=actor, request=request)
    if place.key == "bill":
        return _start_bill(added, actor=actor, request=request)
    if place.key == "policy":
        return _start_policy(added, choice, actor=actor, request=request)
    if place.key == "statement":
        return _start_statement(added, int(choice), actor=actor, request=request)
    if place.key == "quote":
        if choice == "new":
            return with_added(reverse("work_orders"), added) + "#new"
        return with_added(reverse("work_order_detail", args=[int(choice)]), added) + "#estimate"
    if place.key == "certificate":
        return with_added(reverse("renewal_vendor", args=[int(choice)]), added)
    if place.key in ("letter", "arc"):
        return reverse(place.page, args=[added.pk])
    anchor = {"contract": "#new", "task": "#new", "library": "#new"}[place.key]
    return with_added(reverse(place.page), added) + anchor


def _start_bill(added, *, actor, request) -> str:
    from operations import bills

    try:
        reading = hand_over(
            added,
            lambda file, made: bills.upload(
                file, actor=actor, request=request, email_id=added.email_id, made=made
            ),
            actor=actor,
            request=request,
        )
    except bills.BillError as exc:
        raise AddError(str(exc)) from exc
    return bills.check_url(reading)


def _start_policy(added, choice: str, *, actor, request) -> str:
    from operations import declarations

    def start(file, made):
        def keep(reading):
            if choice != "new":  # kept, so going on with it later opens the same form
                reading.renews_id = int(choice)
                reading.save(update_fields=["renews_id"])
            made(reading)

        return declarations.upload(file, actor=actor, request=request, made=keep)

    reading = hand_over(added, start, actor=actor, request=request)
    return declarations.form_url(reading)


def _start_statement(added, account: int, *, actor, request) -> str:
    from ledger.bankfeeds import imports
    from ledger.bankfeeds.base import BankFeedError
    from ledger.bankfeeds.services import connections

    account = connections().get(pk=account)
    try:
        imp = hand_over(
            added,
            lambda file, made: imports.start(
                account, file, actor=actor, request=request, made=made
            ),
            actor=actor,
            request=request,
        )
    except BankFeedError as exc:
        raise AddError(str(exc)) from exc
    return reverse("bank_import_review", args=[imp.pk])


# --- What each form opens filled in with ---------------------------------------------------


def _dollars(cents) -> str | None:
    return None if cents is None else f"{cents / 100:.2f}"


def _day(added, name: str) -> datetime.date | None:
    return _iso(added.details.get(name, "") or "")


def initial(added, form: str) -> dict:
    """The values one form opens with; only what was read and checked. A
    file filed by hand gives just its safe defaults (board only)."""
    d = added.details
    if form == "contract":
        vendor = match_vendor(d.get("company", ""))
        renewal = {"automatic": "auto", "manual": "manual"}.get(d.get("renewal", ""))
        out = {
            "vendor": vendor.pk if vendor is not None and vendor.active else None,
            "title": d.get("title"),
            "schedule": d.get("billing_schedule"),
            "amount_cap_cents": _dollars(d.get("amount_cents")),
            "total_cap_cents": _dollars(d.get("total_cents")),
            "starts_on": _day(added, "starts_on"),
            "ends_on": _day(added, "ends_on"),
            "renewal": renewal,
            "notice_days": d.get("cancel_notice_days"),
            "renews_for_months": d.get("renews_for_months"),
        }
    elif form == "work_order":
        vendor = match_vendor(d.get("company", ""))
        out = {
            "title": d.get("title"),
            "description": d.get("about"),
            "vendor": vendor.pk if vendor is not None and vendor.active else None,
        }
    elif form == "estimate":
        out = {
            "amount_cents": _dollars(d.get("amount_cents")),
            "note": d.get("reference"),
        }
    elif form == "certificate":
        out = {
            "expires_on": _day(added, "ends_on"),
            "insurer": d.get("insurer"),
            "coverage_cents": _dollars(d.get("amount_cents")),
        }
    elif form == "task":
        lines = [d.get("about", "")]
        if d.get("company"):
            lines.append(f"From: {d['company']}")
        if d.get("reference"):
            lines.append(f"Their reference: {d['reference']}")
        out = {
            "title": d.get("title"),
            "description": "\n".join(x for x in lines if x),
            "due_date": _day(added, "deadline"),
        }
    elif form == "library":
        out = {
            "title": d.get("title"),
            "category": {
                "governing_document": Category.GOVERNING,
                "minutes": Category.MINUTES,
            }.get(added.suggested, Category.OTHER),
            "visibility": Visibility.BOARD,
            "description": d.get("about"),
            "dated_on": _day(added, "document_date"),
        }
    elif form == "vendor":
        out = {"name": d.get("company")}
    else:
        raise ValueError(form)
    return {k: v for k, v in out.items() if v not in (None, "")}


def fill(form, added, name: str) -> None:
    """Open an unbound form with what was read, each such field marked, and
    its file field not needed (the uploaded file is used unless another is
    chosen)."""
    for field in ("file", "quote"):
        if field in form.fields:
            form.fields[field].required = False
            form.fields[
                field
            ].help_text = (
                "Leave this empty to use the file you added; choose one only to use another."
            )
    values = initial(added, name)
    for field, value in values.items():
        if field not in form.fields:
            continue
        form.initial[field] = value
        read = field != "visibility" and (field != "category" or value != Category.OTHER)
        if added.details and read:
            form.fields[field].help_text = f"{FROM_FILE} {form.fields[field].help_text}".strip()
            form.fields[field].widget.attrs["data-from-file"] = "1"


def vendor_note(added) -> dict | None:
    """The company on the file when the form can't pick it: not a vendor
    yet, several with that name, or a vendor who is not active."""
    company = added.details.get("company", "")
    if not company:
        return None
    found = vendors_named(company)
    if len(found) == 1 and found[0].active:
        return None
    return {
        "company": company,
        "known": found[0] if len(found) == 1 else None,
        "several": len(found) > 1,
    }


def naming_vendor(request):
    """The upload whose company is being added on the Vendors page
    (``?added=``): one going to a form that asks for a vendor, whether the
    person picked that place or the page suggested it. Else a 404."""
    raw = request.POST.get("added") or request.GET.get("added") or ""
    if not raw:
        return None
    added = for_user(raw, request.user)
    place = current(added, request.user, request) if added is not None else None
    if place is None or place.key not in ("contract", "quote", "certificate"):
        raise Http404
    return added


def facts(added) -> list[tuple[str, str]]:
    """What was read, as short lines for the person to compare with the file."""
    from core.money import format_cents

    d = added.details
    words = (
        ("company", "Company"),
        ("insurer", "Insurance company"),
        ("person", "From"),
        ("home_address", "Home"),
        ("project_type", "Project"),
        ("reference", "Reference"),
        ("document_date", "Dated"),
        ("starts_on", "Starts"),
        ("ends_on", "Ends"),
        ("deadline", "Answer by"),
        ("amount_cents", "Amount"),
        ("total_cents", "Total, at most"),
    )
    out = []
    for key, label in words:
        value = d.get(key)
        if value in (None, ""):
            continue
        if key.endswith("_cents"):
            value = format_cents(value)
        elif key in ("document_date", "starts_on", "ends_on", "deadline"):
            day = _iso(value)
            value = f"{day:%B} {day.day}, {day.year}"
        out.append((label, value))
    return out
